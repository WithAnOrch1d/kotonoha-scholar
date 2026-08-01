import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session

from kotonoha_api.db.models import (
    Artifact,
    ContentBlock,
    Document,
    DocumentAnnotation,
    DocumentParse,
    DocumentVersion,
    ParseJob,
    ResearchProject,
    User,
)
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import (
    AnnotationKind,
    ArtifactRole,
    BlockKind,
    DocumentFormat,
    JobStatus,
    JobType,
    ProjectKind,
)
from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    JobStateConflictError,
    ResourceNotFoundError,
)
from kotonoha_api.storage.artifact_store import ArtifactStore, StoredArtifact

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _require_sha256(value: str) -> None:
    if not SHA256_PATTERN.fullmatch(value):
        raise ArtifactIntegrityError("expected a lowercase SHA-256 hex digest")


def _owned_project_query(owner_id: UUID, project_id: UUID) -> Select[tuple[ResearchProject]]:
    return select(ResearchProject).where(
        ResearchProject.id == project_id,
        ResearchProject.owner_id == owner_id,
    )


def _require_owned_project(session: Session, owner_id: UUID, project_id: UUID) -> ResearchProject:
    project = session.scalar(_owned_project_query(owner_id, project_id))
    if project is None:
        raise ResourceNotFoundError("project not found")
    return project


@dataclass(frozen=True, slots=True)
class NewContentBlock:
    ordinal: int
    kind: BlockKind
    content_sha256: str
    text: str | None = None
    page_number: int | None = None
    locator: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class NewDocumentParse:
    source_format: DocumentFormat
    source_sha256: str
    parser_version: str
    page_count: int | None
    ocr_pages: list[int]
    metadata: dict[str, Any]
    quality: dict[str, Any]


@dataclass(frozen=True, slots=True)
class NewDocumentAnnotation:
    ordinal: int
    external_id: str
    kind: AnnotationKind
    text: str
    anchor_text: str | None
    author: str | None
    source_created_at: str | None
    locator: dict[str, Any]
    metadata: dict[str, Any]


class UserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, display_name: str) -> User:
        user = User(display_name=display_name)
        self.session.add(user)
        self.session.flush()
        return user

    def ensure(self, *, user_id: UUID, display_name: str) -> tuple[User, bool]:
        existing = self.get(user_id)
        if existing is not None:
            return existing, False
        user = User(id=user_id, display_name=display_name)
        self.session.add(user)
        self.session.flush()
        return user, True

    def get(self, user_id: UUID) -> User | None:
        return self.session.get(User, user_id)


class ProjectRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        owner_id: UUID,
        name: str,
        kind: ProjectKind,
        description: str | None = None,
    ) -> ResearchProject:
        if self.session.get(User, owner_id) is None:
            raise ResourceNotFoundError("owner not found")
        project = ResearchProject(
            owner_id=owner_id,
            name=name,
            kind=kind,
            description=description,
        )
        self.session.add(project)
        self.session.flush()
        return project

    def get_owned(self, *, owner_id: UUID, project_id: UUID) -> ResearchProject | None:
        return self.session.scalar(_owned_project_query(owner_id, project_id))

    def list_owned(self, owner_id: UUID) -> list[ResearchProject]:
        query = (
            select(ResearchProject)
            .where(ResearchProject.owner_id == owner_id)
            .order_by(ResearchProject.created_at, ResearchProject.id)
        )
        return list(self.session.scalars(query))


class ArtifactRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def register(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        stored: StoredArtifact,
        original_name: str,
        media_type: str,
        role: ArtifactRole,
    ) -> tuple[Artifact, bool]:
        _require_owned_project(self.session, owner_id, project_id)
        _require_sha256(stored.sha256)
        if stored.byte_size < 0:
            raise ArtifactIntegrityError("artifact byte size cannot be negative")
        if stored.storage_key != ArtifactStore.storage_key_for(stored.sha256):
            raise ArtifactIntegrityError("artifact storage key does not match its SHA-256")
        existing = self.find_by_sha256(
            owner_id=owner_id,
            project_id=project_id,
            sha256=stored.sha256,
        )
        if existing is not None:
            return existing, False

        artifact = Artifact(
            project_id=project_id,
            original_name=original_name,
            media_type=media_type,
            role=role,
            byte_size=stored.byte_size,
            sha256=stored.sha256,
            storage_key=stored.storage_key,
        )
        self.session.add(artifact)
        self.session.flush()
        return artifact, True

    def get_owned(self, *, owner_id: UUID, project_id: UUID, artifact_id: UUID) -> Artifact | None:
        query = (
            select(Artifact)
            .join(ResearchProject, Artifact.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Artifact.project_id == project_id,
                Artifact.id == artifact_id,
            )
        )
        return self.session.scalar(query)

    def find_by_sha256(self, *, owner_id: UUID, project_id: UUID, sha256: str) -> Artifact | None:
        _require_sha256(sha256)
        query = (
            select(Artifact)
            .join(ResearchProject, Artifact.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Artifact.project_id == project_id,
                Artifact.sha256 == sha256,
            )
        )
        return self.session.scalar(query)

    def list_owned(self, *, owner_id: UUID, project_id: UUID) -> list[Artifact]:
        query = (
            select(Artifact)
            .join(ResearchProject, Artifact.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Artifact.project_id == project_id,
            )
            .order_by(Artifact.created_at, Artifact.id)
        )
        return list(self.session.scalars(query))


class DocumentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        title: str,
        format: DocumentFormat,
        language_code: str | None = None,
    ) -> Document:
        _require_owned_project(self.session, owner_id, project_id)
        document = Document(
            project_id=project_id,
            title=title,
            format=format,
            language_code=language_code,
        )
        self.session.add(document)
        self.session.flush()
        return document

    def get_owned(self, *, owner_id: UUID, project_id: UUID, document_id: UUID) -> Document | None:
        query = (
            select(Document)
            .join(ResearchProject, Document.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Document.project_id == project_id,
                Document.id == document_id,
            )
        )
        return self.session.scalar(query)

    def list_owned(self, *, owner_id: UUID, project_id: UUID) -> list[Document]:
        query = (
            select(Document)
            .join(ResearchProject, Document.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Document.project_id == project_id,
            )
            .order_by(Document.created_at, Document.id)
        )
        return list(self.session.scalars(query))

    def find_by_artifact(
        self, *, owner_id: UUID, project_id: UUID, artifact_id: UUID
    ) -> tuple[Document, DocumentVersion] | None:
        query = (
            select(Document, DocumentVersion)
            .join(
                DocumentVersion,
                (DocumentVersion.document_id == Document.id)
                & (DocumentVersion.project_id == Document.project_id),
            )
            .join(ResearchProject, Document.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                Document.project_id == project_id,
                DocumentVersion.artifact_id == artifact_id,
            )
            .order_by(DocumentVersion.version_number)
            .limit(1)
        )
        row = self.session.execute(query).one_or_none()
        if row is None:
            return None
        return row[0], row[1]

    def append_version(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        content_sha256: str,
        artifact_id: UUID | None = None,
        change_summary: str | None = None,
    ) -> DocumentVersion:
        _require_sha256(content_sha256)
        document = self.get_owned(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
        )
        if document is None:
            raise ResourceNotFoundError("document not found")

        if artifact_id is not None:
            artifact = ArtifactRepository(self.session).get_owned(
                owner_id=owner_id,
                project_id=project_id,
                artifact_id=artifact_id,
            )
            if artifact is None:
                raise ResourceNotFoundError("artifact not found")
            if artifact.sha256 != content_sha256:
                raise ArtifactIntegrityError("document version hash does not match its artifact")

        previous = self.latest_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
        )
        version = DocumentVersion(
            project_id=project_id,
            document_id=document_id,
            version_number=1 if previous is None else previous.version_number + 1,
            parent_version_id=None if previous is None else previous.id,
            artifact_id=artifact_id,
            content_sha256=content_sha256,
            change_summary=change_summary,
        )
        self.session.add(version)
        self.session.flush()
        return version

    def latest_version(
        self, *, owner_id: UUID, project_id: UUID, document_id: UUID
    ) -> DocumentVersion | None:
        query = (
            select(DocumentVersion)
            .join(ResearchProject, DocumentVersion.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                DocumentVersion.project_id == project_id,
                DocumentVersion.document_id == document_id,
            )
            .order_by(DocumentVersion.version_number.desc())
            .limit(1)
        )
        return self.session.scalar(query)

    def get_version(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> DocumentVersion | None:
        query = (
            select(DocumentVersion)
            .join(ResearchProject, DocumentVersion.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                DocumentVersion.project_id == project_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.id == version_id,
            )
        )
        return self.session.scalar(query)

    def list_versions(
        self, *, owner_id: UUID, project_id: UUID, document_id: UUID
    ) -> list[DocumentVersion]:
        query = (
            select(DocumentVersion)
            .join(ResearchProject, DocumentVersion.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                DocumentVersion.project_id == project_id,
                DocumentVersion.document_id == document_id,
            )
            .order_by(DocumentVersion.version_number)
        )
        return list(self.session.scalars(query))

    def add_blocks(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
        blocks: list[NewContentBlock],
    ) -> list[ContentBlock]:
        version = self.get_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if version is None:
            raise ResourceNotFoundError("document version not found")
        if len({block.ordinal for block in blocks}) != len(blocks):
            raise ValueError("content block ordinals must be unique within a version")

        records = []
        for block in blocks:
            _require_sha256(block.content_sha256)
            record = ContentBlock(
                project_id=project_id,
                document_version_id=version_id,
                ordinal=block.ordinal,
                kind=block.kind,
                text=block.text,
                page_number=block.page_number,
                locator={} if block.locator is None else block.locator,
                content_sha256=block.content_sha256,
            )
            self.session.add(record)
            records.append(record)
        self.session.flush()
        return records

    def list_blocks(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> list[ContentBlock]:
        if (
            self.get_version(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            is None
        ):
            return []
        query = (
            select(ContentBlock)
            .where(
                ContentBlock.project_id == project_id,
                ContentBlock.document_version_id == version_id,
            )
            .order_by(ContentBlock.ordinal)
        )
        return list(self.session.scalars(query))

    def count_versions(self, *, owner_id: UUID, project_id: UUID, document_id: UUID) -> int:
        if (
            self.get_owned(owner_id=owner_id, project_id=project_id, document_id=document_id)
            is None
        ):
            return 0
        query = (
            select(func.count())
            .select_from(DocumentVersion)
            .where(
                DocumentVersion.project_id == project_id,
                DocumentVersion.document_id == document_id,
            )
        )
        return self.session.scalar(query) or 0


class ParseResultRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def save(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
        parsed: NewDocumentParse,
        blocks: list[NewContentBlock],
        annotations: list[NewDocumentAnnotation],
    ) -> tuple[DocumentParse, list[ContentBlock], list[DocumentAnnotation], bool]:
        _require_sha256(parsed.source_sha256)
        documents = DocumentRepository(self.session)
        version = documents.get_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if version is None:
            raise ResourceNotFoundError("document version not found")
        if version.content_sha256 != parsed.source_sha256:
            raise ArtifactIntegrityError("parse result hash does not match its document version")

        existing = self.get_owned(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if existing is not None:
            return (
                existing,
                documents.list_blocks(
                    owner_id=owner_id,
                    project_id=project_id,
                    document_id=document_id,
                    version_id=version_id,
                ),
                self.list_annotations(
                    owner_id=owner_id,
                    project_id=project_id,
                    document_id=document_id,
                    version_id=version_id,
                ),
                False,
            )
        if documents.list_blocks(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        ):
            raise JobStateConflictError(
                "document version already has blocks without a parse record"
            )
        if len({annotation.ordinal for annotation in annotations}) != len(annotations):
            raise ValueError("annotation ordinals must be unique within a version")

        parse_record = DocumentParse(
            project_id=project_id,
            document_version_id=version_id,
            source_format=parsed.source_format,
            source_sha256=parsed.source_sha256,
            parser_version=parsed.parser_version,
            page_count=parsed.page_count,
            ocr_pages=parsed.ocr_pages,
            parse_metadata=parsed.metadata,
            quality=parsed.quality,
        )
        self.session.add(parse_record)
        block_records = documents.add_blocks(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
            blocks=blocks,
        )
        annotation_records = [
            DocumentAnnotation(
                project_id=project_id,
                document_version_id=version_id,
                ordinal=annotation.ordinal,
                external_id=annotation.external_id,
                kind=annotation.kind,
                text=annotation.text,
                anchor_text=annotation.anchor_text,
                author=annotation.author,
                source_created_at=annotation.source_created_at,
                locator=annotation.locator,
                annotation_metadata=annotation.metadata,
            )
            for annotation in annotations
        ]
        self.session.add_all(annotation_records)
        self.session.flush()
        return parse_record, block_records, annotation_records, True

    def get_owned(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> DocumentParse | None:
        query = (
            select(DocumentParse)
            .join(
                DocumentVersion,
                (DocumentParse.document_version_id == DocumentVersion.id)
                & (DocumentParse.project_id == DocumentVersion.project_id),
            )
            .join(ResearchProject, DocumentParse.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                DocumentParse.project_id == project_id,
                DocumentVersion.document_id == document_id,
                DocumentParse.document_version_id == version_id,
            )
        )
        return self.session.scalar(query)

    def list_annotations(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> list[DocumentAnnotation]:
        if (
            DocumentRepository(self.session).get_version(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            is None
        ):
            return []
        query = (
            select(DocumentAnnotation)
            .where(
                DocumentAnnotation.project_id == project_id,
                DocumentAnnotation.document_version_id == version_id,
            )
            .order_by(DocumentAnnotation.ordinal)
        )
        return list(self.session.scalars(query))


class ParseJobRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def enqueue(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
        max_attempts: int = 3,
    ) -> tuple[ParseJob, bool]:
        if max_attempts < 1:
            raise ValueError("maximum attempts must be positive")
        version = DocumentRepository(self.session).get_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if version is None:
            raise ResourceNotFoundError("document version not found")
        if version.artifact_id is None:
            raise JobStateConflictError("only versions backed by an artifact can be parsed")
        existing = self.find_by_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if existing is not None:
            return existing, False
        job = ParseJob(
            project_id=project_id,
            document_id=document_id,
            document_version_id=version_id,
            job_type=JobType.PARSE_DOCUMENT,
            idempotency_key=f"parse:{version_id}",
            max_attempts=max_attempts,
        )
        self.session.add(job)
        self.session.flush()
        return job, True

    def get_owned(self, *, owner_id: UUID, project_id: UUID, job_id: UUID) -> ParseJob | None:
        query = (
            select(ParseJob)
            .join(ResearchProject, ParseJob.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                ParseJob.project_id == project_id,
                ParseJob.id == job_id,
            )
        )
        return self.session.scalar(query)

    def find_by_version(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> ParseJob | None:
        query = (
            select(ParseJob)
            .join(ResearchProject, ParseJob.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                ParseJob.project_id == project_id,
                ParseJob.document_id == document_id,
                ParseJob.document_version_id == version_id,
                ParseJob.job_type == JobType.PARSE_DOCUMENT,
            )
        )
        return self.session.scalar(query)

    def list_owned(self, *, owner_id: UUID, project_id: UUID) -> list[ParseJob]:
        query = (
            select(ParseJob)
            .join(ResearchProject, ParseJob.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                ParseJob.project_id == project_id,
            )
            .order_by(ParseJob.created_at, ParseJob.id)
        )
        return list(self.session.scalars(query))

    def recover_expired(self, *, owner_id: UUID, now: datetime | None = None) -> int:
        current = utc_now() if now is None else now
        expired = list(
            self.session.scalars(
                select(ParseJob)
                .join(ResearchProject, ParseJob.project_id == ResearchProject.id)
                .where(
                    ResearchProject.owner_id == owner_id,
                    ParseJob.status == JobStatus.RUNNING,
                    ParseJob.lease_expires_at.is_not(None),
                    ParseJob.lease_expires_at <= current,
                )
            )
        )
        for job in expired:
            job.lease_owner = None
            job.lease_expires_at = None
            job.heartbeat_at = None
            if job.cancellation_requested_at is not None:
                job.status = JobStatus.CANCELLED
                job.finished_at = current
                job.error_code = "cancelled"
                job.error_message = "job was cancelled while its worker lease expired"
            elif job.attempt >= job.max_attempts:
                job.status = JobStatus.FAILED
                job.finished_at = current
                job.error_code = "lease_expired"
                job.error_message = "worker lease expired and maximum attempts were exhausted"
            else:
                job.status = JobStatus.QUEUED
                job.available_at = current
                job.progress = 0
                job.error_code = "lease_expired"
                job.error_message = "worker lease expired; job was recovered"
        self.session.flush()
        return len(expired)

    def claim_next(
        self,
        *,
        owner_id: UUID,
        worker_id: str,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> ParseJob | None:
        if not worker_id or len(worker_id) > 160:
            raise ValueError("worker ID must contain between 1 and 160 characters")
        if lease_seconds < 1:
            raise ValueError("lease duration must be positive")
        current = utc_now() if now is None else now
        self.recover_expired(owner_id=owner_id, now=current)
        candidate_id = self.session.scalar(
            select(ParseJob.id)
            .join(ResearchProject, ParseJob.project_id == ResearchProject.id)
            .where(
                ResearchProject.owner_id == owner_id,
                ParseJob.status == JobStatus.QUEUED,
                ParseJob.available_at <= current,
            )
            .order_by(ParseJob.created_at, ParseJob.id)
            .limit(1)
        )
        if candidate_id is None:
            return None
        statement = (
            update(ParseJob)
            .where(
                ParseJob.id == candidate_id,
                ParseJob.status == JobStatus.QUEUED,
                ParseJob.available_at <= current,
            )
            .values(
                status=JobStatus.RUNNING,
                attempt=ParseJob.attempt + 1,
                progress=5,
                lease_owner=worker_id,
                lease_expires_at=current + timedelta(seconds=lease_seconds),
                heartbeat_at=current,
                started_at=current,
                finished_at=None,
                error_code=None,
                error_message=None,
            )
            .returning(ParseJob)
        )
        claimed = self.session.scalars(statement).one_or_none()
        self.session.flush()
        return claimed

    def heartbeat(
        self,
        *,
        job_id: UUID,
        worker_id: str,
        lease_seconds: int,
        progress: int,
        now: datetime | None = None,
    ) -> bool:
        if not 0 <= progress <= 99:
            raise ValueError("running job progress must be between 0 and 99")
        current = utc_now() if now is None else now
        updated_job_id = self.session.scalar(
            update(ParseJob)
            .where(
                ParseJob.id == job_id,
                ParseJob.status == JobStatus.RUNNING,
                ParseJob.lease_owner == worker_id,
            )
            .values(
                progress=progress,
                heartbeat_at=current,
                lease_expires_at=current + timedelta(seconds=lease_seconds),
            )
            .returning(ParseJob.id)
        )
        self.session.flush()
        return updated_job_id is not None

    def release_for_shutdown(self, *, job_id: UUID, worker_id: str) -> ParseJob:
        job = self._require_running_lease(job_id=job_id, worker_id=worker_id)
        job.status = JobStatus.QUEUED
        job.attempt = max(0, job.attempt - 1)
        job.progress = 0
        job.available_at = utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.started_at = None
        job.error_code = "worker_stopped"
        job.error_message = "worker stopped cleanly; job was returned to the queue"
        self.session.flush()
        return job

    def cancellation_requested(self, *, job_id: UUID, worker_id: str) -> bool:
        query = select(ParseJob.cancellation_requested_at).where(
            ParseJob.id == job_id,
            ParseJob.status == JobStatus.RUNNING,
            ParseJob.lease_owner == worker_id,
        )
        return self.session.scalar(query) is not None

    def request_cancel(self, *, owner_id: UUID, project_id: UUID, job_id: UUID) -> ParseJob:
        job = self.get_owned(owner_id=owner_id, project_id=project_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError("job not found")
        now = utc_now()
        if job.status == JobStatus.QUEUED:
            job.status = JobStatus.CANCELLED
            job.cancellation_requested_at = now
            job.finished_at = now
            job.error_code = "cancelled"
            job.error_message = "job was cancelled before execution"
        elif job.status == JobStatus.RUNNING:
            job.cancellation_requested_at = now
        elif job.status != JobStatus.CANCELLED:
            raise JobStateConflictError(f"cannot cancel a {job.status.value} job")
        self.session.flush()
        return job

    def retry(self, *, owner_id: UUID, project_id: UUID, job_id: UUID) -> ParseJob:
        job = self.get_owned(owner_id=owner_id, project_id=project_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError("job not found")
        if job.status not in {JobStatus.FAILED, JobStatus.CANCELLED}:
            raise JobStateConflictError(f"cannot retry a {job.status.value} job")
        job.status = JobStatus.QUEUED
        job.attempt = 0
        job.progress = 0
        job.available_at = utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.cancellation_requested_at = None
        job.started_at = None
        job.finished_at = None
        job.error_code = None
        job.error_message = None
        job.result_summary = {}
        self.session.flush()
        return job

    def complete(
        self,
        *,
        job_id: UUID,
        worker_id: str,
        result_summary: dict[str, Any],
    ) -> ParseJob:
        job = self._require_running_lease(job_id=job_id, worker_id=worker_id)
        if job.cancellation_requested_at is not None:
            return self.cancel_running(job_id=job_id, worker_id=worker_id)
        job.status = JobStatus.SUCCEEDED
        job.progress = 100
        job.finished_at = utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.result_summary = result_summary
        self.session.flush()
        return job

    def cancel_running(self, *, job_id: UUID, worker_id: str) -> ParseJob:
        job = self._require_running_lease(job_id=job_id, worker_id=worker_id)
        job.status = JobStatus.CANCELLED
        job.finished_at = utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.error_code = "cancelled"
        job.error_message = "job was cancelled during execution"
        self.session.flush()
        return job

    def fail(
        self,
        *,
        job_id: UUID,
        worker_id: str,
        error_code: str,
        error_message: str,
        retryable: bool,
        retry_delay_seconds: int = 0,
    ) -> ParseJob:
        job = self._require_running_lease(job_id=job_id, worker_id=worker_id)
        now = utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.error_code = error_code[:120]
        job.error_message = error_message[:4000]
        if job.cancellation_requested_at is not None:
            job.status = JobStatus.CANCELLED
            job.finished_at = now
        elif retryable and job.attempt < job.max_attempts:
            job.status = JobStatus.QUEUED
            job.progress = 0
            job.available_at = now + timedelta(seconds=max(0, retry_delay_seconds))
        else:
            job.status = JobStatus.FAILED
            job.finished_at = now
        self.session.flush()
        return job

    def _require_running_lease(self, *, job_id: UUID, worker_id: str) -> ParseJob:
        job = self.session.scalar(
            select(ParseJob).where(
                ParseJob.id == job_id,
                ParseJob.status == JobStatus.RUNNING,
                ParseJob.lease_owner == worker_id,
            )
        )
        if job is None:
            raise JobStateConflictError("worker does not hold the running job lease")
        return job
