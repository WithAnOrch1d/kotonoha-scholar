import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from kotonoha_api.db.models import (
    Artifact,
    ContentBlock,
    Document,
    DocumentVersion,
    ResearchProject,
    User,
)
from kotonoha_api.domain.enums import ArtifactRole, BlockKind, DocumentFormat, ProjectKind
from kotonoha_api.domain.errors import ArtifactIntegrityError, ResourceNotFoundError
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


class UserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, display_name: str) -> User:
        user = User(display_name=display_name)
        self.session.add(user)
        self.session.flush()
        return user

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
