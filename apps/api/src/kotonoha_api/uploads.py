import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from sqlalchemy.orm import Session

from kotonoha_api.db.models import Artifact, Document, DocumentVersion, ParseJob
from kotonoha_api.db.repositories import (
    ArtifactRepository,
    DocumentRepository,
    ParseJobRepository,
)
from kotonoha_api.domain.enums import ArtifactRole, DocumentFormat
from kotonoha_api.domain.errors import UnsafeUploadError
from kotonoha_api.storage.artifact_store import ArtifactStore

FORMAT_BY_EXTENSION = {
    ".docx": DocumentFormat.DOCX,
    ".pdf": DocumentFormat.PDF,
    ".tex": DocumentFormat.LATEX,
    ".latex": DocumentFormat.LATEX,
    ".ltx": DocumentFormat.LATEX,
    ".txt": DocumentFormat.TEXT,
    ".md": DocumentFormat.TEXT,
}
MEDIA_TYPE_BY_FORMAT = {
    DocumentFormat.DOCX: (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    DocumentFormat.PDF: "application/pdf",
    DocumentFormat.LATEX: "application/x-tex",
    DocumentFormat.TEXT: "text/plain; charset=utf-8",
}
UPLOAD_ROLES = {
    ArtifactRole.MANUSCRIPT,
    ArtifactRole.FEEDBACK,
    ArtifactRole.REFERENCE,
    ArtifactRole.SOURCE_TEXT,
    ArtifactRole.OTHER,
}


@dataclass(frozen=True, slots=True)
class IngestedDocument:
    artifact: Artifact
    document: Document
    version: DocumentVersion
    job: ParseJob
    artifact_created: bool
    document_created: bool
    job_created: bool


class DocumentUploadService:
    def __init__(self, artifact_store: ArtifactStore, *, max_bytes: int) -> None:
        self.artifact_store = artifact_store
        self.max_bytes = max_bytes

    def ingest(
        self,
        *,
        session: Session,
        owner_id: UUID,
        project_id: UUID,
        stream: BinaryIO,
        filename: str,
        role: ArtifactRole,
        title: str | None = None,
        language_code: str | None = None,
    ) -> IngestedDocument:
        safe_name, document_format = self.validate_name(filename)
        if role not in UPLOAD_ROLES:
            raise UnsafeUploadError("artifact role is not valid for an uploaded source")
        self.validate_signature(stream, document_format)
        stored = self.artifact_store.put_stream(stream, max_bytes=self.max_bytes)
        if stored.byte_size == 0:
            raise UnsafeUploadError("empty files cannot be uploaded")

        artifact, artifact_created = ArtifactRepository(session).register(
            owner_id=owner_id,
            project_id=project_id,
            stored=stored,
            original_name=safe_name,
            media_type=MEDIA_TYPE_BY_FORMAT[document_format],
            role=role,
        )
        documents = DocumentRepository(session)
        existing = documents.find_by_artifact(
            owner_id=owner_id,
            project_id=project_id,
            artifact_id=artifact.id,
        )
        if existing is None:
            document = documents.create(
                owner_id=owner_id,
                project_id=project_id,
                title=self.normalized_title(title, safe_name),
                format=document_format,
                language_code=None if language_code is None else language_code.strip() or None,
            )
            version = documents.append_version(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document.id,
                artifact_id=artifact.id,
                content_sha256=artifact.sha256,
                change_summary="initial upload",
            )
            document_created = True
        else:
            document, version = existing
            document_created = False
        job, job_created = ParseJobRepository(session).enqueue(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document.id,
            version_id=version.id,
        )
        return IngestedDocument(
            artifact=artifact,
            document=document,
            version=version,
            job=job,
            artifact_created=artifact_created,
            document_created=document_created,
            job_created=job_created,
        )

    @staticmethod
    def validate_name(filename: str) -> tuple[str, DocumentFormat]:
        normalized = unicodedata.normalize("NFC", filename.strip())
        if (
            not normalized
            or len(normalized) > 512
            or normalized in {".", ".."}
            or "/" in normalized
            or "\\" in normalized
            or any(ord(character) < 32 or ord(character) == 127 for character in normalized)
        ):
            raise UnsafeUploadError("invalid upload filename")
        document_format = FORMAT_BY_EXTENSION.get(Path(normalized).suffix.casefold())
        if document_format is None:
            raise UnsafeUploadError("unsupported upload extension")
        return normalized, document_format

    @staticmethod
    def validate_signature(stream: BinaryIO, document_format: DocumentFormat) -> None:
        try:
            header = stream.read(1024)
            stream.seek(0)
        except (OSError, ValueError) as error:
            raise UnsafeUploadError("upload stream cannot be inspected") from error
        if not header:
            raise UnsafeUploadError("empty files cannot be uploaded")
        if document_format is DocumentFormat.DOCX and not header.startswith(b"PK\x03\x04"):
            raise UnsafeUploadError("DOCX file signature does not match its extension")
        if document_format is DocumentFormat.PDF and b"%PDF-" not in header:
            raise UnsafeUploadError("PDF file signature does not match its extension")
        if document_format in {DocumentFormat.LATEX, DocumentFormat.TEXT} and b"\x00" in header:
            raise UnsafeUploadError("text uploads cannot contain null bytes")

    @staticmethod
    def normalized_title(title: str | None, filename: str) -> str:
        candidate = Path(filename).stem if title is None else title
        normalized = unicodedata.normalize("NFC", candidate.strip())
        if not normalized or len(normalized) > 500:
            raise UnsafeUploadError("document title must contain between 1 and 500 characters")
        return normalized
