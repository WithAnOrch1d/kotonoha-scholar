from datetime import datetime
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
    ArtifactRole,
    BlockKind,
    DocumentFormat,
    ProjectKind,
    ProjectStatus,
)
from kotonoha_api.domain.errors import ImmutableRecordError


def enum_values(
    enum_type: type[ArtifactRole | BlockKind | DocumentFormat | ProjectKind | ProjectStatus],
) -> list[str]:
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
