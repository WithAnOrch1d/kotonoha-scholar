from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    inspect,
)
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Mapper, mapped_column

from kotonoha_api.db.base import Base
from kotonoha_api.db.types import UTCDateTime, utc_now
from kotonoha_api.domain.enums import (
    AnnotationKind,
    ArtifactRole,
    BlockKind,
    DocumentFormat,
    JobStatus,
    JobType,
    ProjectKind,
    ProjectStatus,
)
from kotonoha_api.domain.errors import ImmutableRecordError


def enum_values(enum_type: type[StrEnum]) -> list[str]:
    return [member.value for member in enum_type]


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ResearchProject(Base):
    __tablename__ = "research_projects"
    __table_args__ = (
        Index("ix_research_projects_owner_status", "owner_id", "status"),
        UniqueConstraint("id", "owner_id", name="uq_research_projects_id_owner"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    kind: Mapped[ProjectKind] = mapped_column(
        Enum(
            ProjectKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="project_kind",
        ),
        nullable=False,
    )
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(
            ProjectStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="project_status",
        ),
        default=ProjectStatus.ACTIVE,
        nullable=False,
    )
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint("byte_size >= 0", name="byte_size_nonnegative"),
        CheckConstraint("length(sha256) = 64", name="sha256_length"),
        UniqueConstraint("id", "project_id", name="uq_artifacts_id_project"),
        UniqueConstraint("project_id", "sha256", name="uq_artifacts_project_sha256"),
        Index("ix_artifacts_project_role", "project_id", "role"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False
    )
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    media_type: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[ArtifactRole] = mapped_column(
        Enum(
            ArtifactRole,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="artifact_role",
        ),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_documents_id_project"),
        Index("ix_documents_project_format", "project_id", "format"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    format: Mapped[DocumentFormat] = mapped_column(
        Enum(
            DocumentFormat,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="document_format",
        ),
        nullable=False,
    )
    language_code: Mapped[str | None] = mapped_column(String(35))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        CheckConstraint("version_number >= 1", name="version_number_positive"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["document_id", "project_id"],
            ["documents.id", "documents.project_id"],
            ondelete="CASCADE",
            name="fk_document_versions_document_project",
        ),
        ForeignKeyConstraint(
            ["artifact_id", "project_id"],
            ["artifacts.id", "artifacts.project_id"],
            ondelete="RESTRICT",
            name="fk_document_versions_artifact_project",
        ),
        ForeignKeyConstraint(
            ["parent_version_id", "document_id", "project_id"],
            [
                "document_versions.id",
                "document_versions.document_id",
                "document_versions.project_id",
            ],
            ondelete="RESTRICT",
            name="fk_document_versions_parent_document_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_document_versions_id_project"),
        UniqueConstraint(
            "id",
            "document_id",
            "project_id",
            name="uq_document_versions_id_document_project",
        ),
        UniqueConstraint(
            "document_id", "version_number", name="uq_document_versions_document_number"
        ),
        Index("ix_document_versions_project_document", "project_id", "document_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    artifact_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    change_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ContentBlock(Base):
    __tablename__ = "content_blocks"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
        CheckConstraint("page_number IS NULL OR page_number >= 1", name="page_number_positive"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["document_version_id", "project_id"],
            ["document_versions.id", "document_versions.project_id"],
            ondelete="CASCADE",
            name="fk_content_blocks_version_project",
        ),
        UniqueConstraint(
            "document_version_id", "ordinal", name="uq_content_blocks_version_ordinal"
        ),
        Index("ix_content_blocks_project_version", "project_id", "document_version_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[BlockKind] = mapped_column(
        Enum(
            BlockKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="block_kind",
        ),
        nullable=False,
    )
    text: Mapped[str | None] = mapped_column(Text)
    page_number: Mapped[int | None] = mapped_column(Integer)
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class DocumentParse(Base):
    __tablename__ = "document_parses"
    __table_args__ = (
        CheckConstraint("length(source_sha256) = 64", name="source_sha256_length"),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="page_count_positive"),
        ForeignKeyConstraint(
            ["document_version_id", "project_id"],
            ["document_versions.id", "document_versions.project_id"],
            ondelete="CASCADE",
            name="fk_document_parses_version_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_document_parses_id_project"),
        UniqueConstraint("document_version_id", name="uq_document_parses_version"),
        Index("ix_document_parses_project_version", "project_id", "document_version_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_format: Mapped[DocumentFormat] = mapped_column(
        Enum(
            DocumentFormat,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="document_format",
        ),
        nullable=False,
    )
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    ocr_pages: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    parse_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    quality: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class DocumentAnnotation(Base):
    __tablename__ = "document_annotations"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
        ForeignKeyConstraint(
            ["document_version_id", "project_id"],
            ["document_versions.id", "document_versions.project_id"],
            ondelete="CASCADE",
            name="fk_document_annotations_version_project",
        ),
        UniqueConstraint(
            "document_version_id", "ordinal", name="uq_document_annotations_version_ordinal"
        ),
        Index(
            "ix_document_annotations_project_version",
            "project_id",
            "document_version_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[AnnotationKind] = mapped_column(
        Enum(
            AnnotationKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="annotation_kind",
        ),
        nullable=False,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    anchor_text: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(String(300))
    source_created_at: Mapped[str | None] = mapped_column(String(64))
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    annotation_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ParseJob(Base):
    __tablename__ = "parse_jobs"
    __table_args__ = (
        CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint("progress >= 0 AND progress <= 100", name="progress_range"),
        ForeignKeyConstraint(
            ["document_version_id", "document_id", "project_id"],
            [
                "document_versions.id",
                "document_versions.document_id",
                "document_versions.project_id",
            ],
            ondelete="CASCADE",
            name="fk_parse_jobs_version_document_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_parse_jobs_id_project"),
        UniqueConstraint("document_version_id", "job_type", name="uq_parse_jobs_version_type"),
        UniqueConstraint("project_id", "idempotency_key", name="uq_parse_jobs_idempotency"),
        Index("ix_parse_jobs_status_available", "status", "available_at", "created_at"),
        Index("ix_parse_jobs_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    job_type: Mapped[JobType] = mapped_column(
        Enum(
            JobType,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="job_type",
        ),
        default=JobType.PARSE_DOCUMENT,
        nullable=False,
    )
    status: Mapped[JobStatus] = mapped_column(
        Enum(
            JobStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="job_status",
        ),
        default=JobStatus.QUEUED,
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(160))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(Text)
    result_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


@event.listens_for(Artifact, "before_update")
def prevent_artifact_content_update(
    _mapper: Mapper[Artifact], _connection: Connection, target: Artifact
) -> None:
    state = inspect(target)
    immutable_fields = ("byte_size", "sha256", "storage_key")
    if any(state.attrs[field].history.has_changes() for field in immutable_fields):
        raise ImmutableRecordError("artifact bytes and content identity are immutable")


@event.listens_for(DocumentVersion, "before_update")
def prevent_document_version_update(
    _mapper: Mapper[DocumentVersion], _connection: Connection, _target: DocumentVersion
) -> None:
    raise ImmutableRecordError("document versions are append-only")


@event.listens_for(ContentBlock, "before_update")
def prevent_content_block_update(
    _mapper: Mapper[ContentBlock], _connection: Connection, _target: ContentBlock
) -> None:
    raise ImmutableRecordError("content blocks are immutable within a document version")


@event.listens_for(DocumentParse, "before_update")
def prevent_document_parse_update(
    _mapper: Mapper[DocumentParse], _connection: Connection, _target: DocumentParse
) -> None:
    raise ImmutableRecordError("document parse records are immutable")


@event.listens_for(DocumentAnnotation, "before_update")
def prevent_document_annotation_update(
    _mapper: Mapper[DocumentAnnotation],
    _connection: Connection,
    _target: DocumentAnnotation,
) -> None:
    raise ImmutableRecordError("document annotations are immutable within a version")
