from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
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
    AgentIntent,
    AgentPlanStatus,
    AgentTaskStatus,
    AnnotationKind,
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    BlockKind,
    DocumentFormat,
    DownloadStatus,
    ExternalRunStatus,
    ExternalSearchKind,
    JobStatus,
    JobType,
    LiteratureProvider,
    LiteratureRecordKind,
    MessageRole,
    ModelAttemptStatus,
    ModelCallStatus,
    ModelProvider,
    ModelTaskStatus,
    NodeRunStatus,
    PlanAuthor,
    PlanRevisionStatus,
    ProjectKind,
    ProjectStatus,
    RetrievalMode,
    TaskResultStatus,
    TaskSideEffect,
    ToolInvocationStatus,
    VerificationStatus,
    WorkflowMemoryKind,
    WorkflowStatus,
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
        UniqueConstraint(
            "id",
            "document_version_id",
            "project_id",
            name="uq_content_blocks_id_version_project",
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


class EvidenceChunk(Base):
    __tablename__ = "evidence_chunks"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        CheckConstraint("page_start IS NULL OR page_start >= 1", name="page_start_positive"),
        CheckConstraint("page_end IS NULL OR page_end >= page_start", name="page_end_valid"),
        ForeignKeyConstraint(
            ["document_version_id", "document_id", "project_id"],
            [
                "document_versions.id",
                "document_versions.document_id",
                "document_versions.project_id",
            ],
            ondelete="CASCADE",
            name="fk_evidence_chunks_version_document_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_evidence_chunks_id_project"),
        UniqueConstraint(
            "id",
            "document_version_id",
            "project_id",
            name="uq_evidence_chunks_id_version_project",
        ),
        UniqueConstraint(
            "document_version_id",
            "index_version",
            "ordinal",
            name="uq_evidence_chunks_version_index_ordinal",
        ),
        Index(
            "ix_evidence_chunks_project_version",
            "project_id",
            "document_version_id",
            "index_version",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    index_version: Mapped[str] = mapped_column(String(64), nullable=False)
    section_path: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    section_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class EvidenceChunkBlock(Base):
    __tablename__ = "evidence_chunk_blocks"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_nonnegative"),
        ForeignKeyConstraint(
            ["evidence_chunk_id", "document_version_id", "project_id"],
            [
                "evidence_chunks.id",
                "evidence_chunks.document_version_id",
                "evidence_chunks.project_id",
            ],
            ondelete="CASCADE",
            name="fk_evidence_chunk_blocks_chunk_version_project",
        ),
        ForeignKeyConstraint(
            ["content_block_id", "document_version_id", "project_id"],
            [
                "content_blocks.id",
                "content_blocks.document_version_id",
                "content_blocks.project_id",
            ],
            ondelete="CASCADE",
            name="fk_evidence_chunk_blocks_block_version_project",
        ),
        UniqueConstraint(
            "evidence_chunk_id", "position", name="uq_evidence_chunk_blocks_chunk_position"
        ),
    )

    evidence_chunk_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, nullable=False
    )
    content_block_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, nullable=False
    )
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        CheckConstraint("dimensions > 0", name="dimensions_positive"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["evidence_chunk_id", "document_version_id", "project_id"],
            [
                "evidence_chunks.id",
                "evidence_chunks.document_version_id",
                "evidence_chunks.project_id",
            ],
            ondelete="CASCADE",
            name="fk_chunk_embeddings_chunk_version_project",
        ),
        UniqueConstraint("evidence_chunk_id", "model_id", name="uq_chunk_embeddings_chunk_model"),
        Index(
            "ix_chunk_embeddings_project_model",
            "project_id",
            "model_id",
            "document_version_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    evidence_chunk_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class RetrievalRun(Base):
    __tablename__ = "retrieval_runs"
    __table_args__ = (
        CheckConstraint("length(query_sha256) = 64", name="query_sha256_length"),
        CheckConstraint("top_k >= 1", name="top_k_positive"),
        CheckConstraint("latency_ms >= 0", name="latency_nonnegative"),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_retrieval_runs_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_retrieval_runs_id_project"),
        Index("ix_retrieval_runs_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    query_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[RetrievalMode] = mapped_column(
        Enum(
            RetrievalMode,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="retrieval_mode",
        ),
        nullable=False,
    )
    model_id: Mapped[str | None] = mapped_column(String(255))
    index_version: Mapped[str] = mapped_column(String(64), nullable=False)
    top_k: Mapped[int] = mapped_column(Integer, nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class RetrievalHit(Base):
    __tablename__ = "retrieval_hits"
    __table_args__ = (
        CheckConstraint("rank >= 1", name="rank_positive"),
        ForeignKeyConstraint(
            ["retrieval_run_id", "project_id"],
            ["retrieval_runs.id", "retrieval_runs.project_id"],
            ondelete="CASCADE",
            name="fk_retrieval_hits_run_project",
        ),
        ForeignKeyConstraint(
            ["evidence_chunk_id", "project_id"],
            ["evidence_chunks.id", "evidence_chunks.project_id"],
            ondelete="RESTRICT",
            name="fk_retrieval_hits_chunk_project",
        ),
        UniqueConstraint("retrieval_run_id", "rank", name="uq_retrieval_hits_run_rank"),
        UniqueConstraint(
            "retrieval_run_id", "evidence_chunk_id", name="uq_retrieval_hits_run_chunk"
        ),
        Index("ix_retrieval_hits_project_run", "project_id", "retrieval_run_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    retrieval_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    evidence_chunk_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    keyword_rank: Mapped[int | None] = mapped_column(Integer)
    keyword_score: Mapped[float | None] = mapped_column(Float)
    vector_rank: Mapped[int | None] = mapped_column(Integer)
    vector_score: Mapped[float | None] = mapped_column(Float)
    fusion_score: Mapped[float] = mapped_column(Float, nullable=False)


class PromptTemplate(Base):
    __tablename__ = "prompt_templates"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        UniqueConstraint("prompt_key", "version", name="uq_prompt_templates_key_version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    prompt_key: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    output_schema: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ModelTask(Base):
    __tablename__ = "model_tasks"
    __table_args__ = (
        CheckConstraint("length(payload_sha256) = 64", name="payload_sha256_length"),
        CheckConstraint("payload_bytes >= 1", name="payload_bytes_positive"),
        CheckConstraint("estimated_input_tokens >= 1", name="estimated_input_tokens_positive"),
        CheckConstraint("estimated_cost_microusd >= 0", name="estimated_cost_microusd_nonnegative"),
        CheckConstraint("max_output_tokens >= 1", name="max_output_tokens_positive"),
        CheckConstraint("max_total_tokens >= 1", name="max_total_tokens_positive"),
        CheckConstraint(
            "max_cost_microusd IS NULL OR max_cost_microusd >= 1",
            name="max_cost_microusd_positive",
        ),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_model_tasks_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_model_tasks_id_project"),
        Index("ix_model_tasks_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider: Mapped[ModelProvider] = mapped_column(
        Enum(
            ModelProvider,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_provider",
        ),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_template_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("prompt_templates.id", ondelete="RESTRICT"), nullable=False
    )
    material_manifest: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_cost_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    max_total_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    max_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[ModelTaskStatus] = mapped_column(
        Enum(
            ModelTaskStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_task_status",
        ),
        default=ModelTaskStatus.DRAFT,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class ConsentGrant(Base):
    __tablename__ = "consent_grants"
    __table_args__ = (
        CheckConstraint("length(payload_sha256) = 64", name="payload_sha256_length"),
        ForeignKeyConstraint(
            ["model_task_id", "project_id"],
            ["model_tasks.id", "model_tasks.project_id"],
            ondelete="CASCADE",
            name="fk_consent_grants_task_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_consent_grants_id_project"),
        UniqueConstraint("model_task_id", name="uq_consent_grants_task"),
        Index("ix_consent_grants_project_granted", "project_id", "granted_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    granted_by: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[ModelProvider] = mapped_column(
        Enum(
            ModelProvider,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_provider",
        ),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    material_manifest: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ModelCall(Base):
    __tablename__ = "model_calls"
    __table_args__ = (
        CheckConstraint(
            "length(request_payload_sha256) = 64", name="request_payload_sha256_length"
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_nonnegative"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_nonnegative"),
        CheckConstraint(
            "estimated_cost_microusd IS NULL OR estimated_cost_microusd >= 0",
            name="estimated_cost_microusd_nonnegative",
        ),
        ForeignKeyConstraint(
            ["model_task_id", "project_id"],
            ["model_tasks.id", "model_tasks.project_id"],
            ondelete="CASCADE",
            name="fk_model_calls_task_project",
        ),
        ForeignKeyConstraint(
            ["consent_grant_id", "project_id"],
            ["consent_grants.id", "consent_grants.project_id"],
            ondelete="RESTRICT",
            name="fk_model_calls_consent_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_model_calls_id_project"),
        UniqueConstraint("model_task_id", name="uq_model_calls_task"),
        Index("ix_model_calls_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    consent_grant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    prompt_template_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("prompt_templates.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[ModelProvider] = mapped_column(
        Enum(
            ModelProvider,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_provider",
        ),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    request_payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ModelCallStatus] = mapped_column(
        Enum(
            ModelCallStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_call_status",
        ),
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    provider_request_id: Mapped[str | None] = mapped_column(String(255))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_write_input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_category: Mapped[str | None] = mapped_column(String(80))
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ModelCallAttempt(Base):
    __tablename__ = "model_call_attempts"
    __table_args__ = (
        CheckConstraint("attempt_number >= 1", name="attempt_number_positive"),
        CheckConstraint("latency_ms >= 0", name="latency_nonnegative"),
        CheckConstraint("retry_delay_ms >= 0", name="retry_delay_nonnegative"),
        ForeignKeyConstraint(
            ["model_call_id", "project_id"],
            ["model_calls.id", "model_calls.project_id"],
            ondelete="CASCADE",
            name="fk_model_call_attempts_call_project",
        ),
        UniqueConstraint(
            "model_call_id", "attempt_number", name="uq_model_call_attempts_call_number"
        ),
        Index("ix_model_call_attempts_project_call", "project_id", "model_call_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model_call_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ModelAttemptStatus] = mapped_column(
        Enum(
            ModelAttemptStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="model_attempt_status",
        ),
        nullable=False,
    )
    http_status: Mapped[int | None] = mapped_column(Integer)
    provider_request_id: Mapped[str | None] = mapped_column(String(255))
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    retry_delay_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(80))
    error_code: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ConversationThread(Base):
    __tablename__ = "conversation_threads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_conversation_threads_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_conversation_threads_id_project"),
        Index("ix_conversation_threads_project_updated", "project_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    __table_args__ = (
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["thread_id", "project_id"],
            ["conversation_threads.id", "conversation_threads.project_id"],
            ondelete="CASCADE",
            name="fk_conversation_messages_thread_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_conversation_messages_id_project"),
        Index("ix_conversation_messages_thread_created", "thread_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role: Mapped[MessageRole] = mapped_column(
        Enum(
            MessageRole,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="message_role",
        ),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    message_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint("max_reflections >= 0", name="max_reflections_nonnegative"),
        CheckConstraint("reflection_count >= 0", name="reflection_count_nonnegative"),
        CheckConstraint(
            "checkpoint_hmac IS NULL OR length(checkpoint_hmac) = 64",
            name="checkpoint_hmac_length",
        ),
        ForeignKeyConstraint(
            ["thread_id", "project_id"],
            ["conversation_threads.id", "conversation_threads.project_id"],
            ondelete="CASCADE",
            name="fk_workflow_runs_thread_project",
        ),
        ForeignKeyConstraint(
            ["parent_workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_workflow_runs_parent_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_workflow_runs_id_project"),
        UniqueConstraint("langgraph_thread_id", name="uq_workflow_runs_langgraph_thread"),
        Index("ix_workflow_runs_project_created", "project_id", "created_at"),
        Index("ix_workflow_runs_status_updated", "status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    parent_workflow_run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    langgraph_thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    graph_name: Mapped[str] = mapped_column(String(120), nullable=False)
    graph_version: Mapped[str] = mapped_column(String(64), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    input_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[WorkflowStatus] = mapped_column(
        Enum(
            WorkflowStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="workflow_status",
        ),
        default=WorkflowStatus.RUNNING,
        nullable=False,
    )
    current_node: Mapped[str | None] = mapped_column(String(120))
    current_approval_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    checkpoint_hmac: Mapped[str | None] = mapped_column(String(64))
    reflection_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_reflections: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class WorkflowNodeRun(Base):
    __tablename__ = "workflow_node_runs"
    __table_args__ = (
        CheckConstraint("iteration >= 0", name="iteration_nonnegative"),
        CheckConstraint("execution_count >= 1", name="execution_count_positive"),
        CheckConstraint("length(input_sha256) = 64", name="input_sha256_length"),
        ForeignKeyConstraint(
            ["workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_workflow_node_runs_run_project",
        ),
        UniqueConstraint(
            "workflow_run_id", "node_key", "iteration", name="uq_workflow_node_runs_node_iteration"
        ),
        UniqueConstraint(
            "workflow_run_id", "idempotency_key", name="uq_workflow_node_runs_idempotency"
        ),
        Index("ix_workflow_node_runs_project_run", "project_id", "workflow_run_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workflow_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    node_key: Mapped[str] = mapped_column(String(120), nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[NodeRunStatus] = mapped_column(
        Enum(
            NodeRunStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="node_run_status",
        ),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    output_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    execution_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint("sequence >= 1", name="sequence_positive"),
        CheckConstraint("length(payload_sha256) = 64", name="payload_sha256_length"),
        CheckConstraint("length(payload_hmac) = 64", name="payload_hmac_length"),
        ForeignKeyConstraint(
            ["workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_approval_requests_run_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_approval_requests_id_project"),
        UniqueConstraint("workflow_run_id", "approval_type", name="uq_approval_requests_run_type"),
        UniqueConstraint("workflow_run_id", "sequence", name="uq_approval_requests_run_sequence"),
        Index("ix_approval_requests_project_status", "project_id", "status", "requested_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workflow_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    approval_type: Mapped[ApprovalType] = mapped_column(
        Enum(
            ApprovalType,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="approval_type",
        ),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(
            ApprovalStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="approval_status",
        ),
        default=ApprovalStatus.PENDING,
        nullable=False,
    )
    subject_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hmac: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decided_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    decision_comment: Mapped[str | None] = mapped_column(Text)


class WorkflowMemory(Base):
    __tablename__ = "workflow_memories"
    __table_args__ = (
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["thread_id", "project_id"],
            ["conversation_threads.id", "conversation_threads.project_id"],
            ondelete="CASCADE",
            name="fk_workflow_memories_thread_project",
        ),
        ForeignKeyConstraint(
            ["workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_workflow_memories_run_project",
        ),
        UniqueConstraint("workflow_run_id", "memory_key", name="uq_workflow_memories_run_key"),
        Index("ix_workflow_memories_project_kind", "project_id", "kind", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workflow_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[WorkflowMemoryKind] = mapped_column(
        Enum(
            WorkflowMemoryKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="workflow_memory_kind",
        ),
        nullable=False,
    )
    memory_key: Mapped[str] = mapped_column(String(160), nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ToolInvocation(Base):
    __tablename__ = "tool_invocations"
    __table_args__ = (
        CheckConstraint("iteration >= 0", name="iteration_nonnegative"),
        CheckConstraint("attempt_count >= 1", name="attempt_count_positive"),
        CheckConstraint("length(input_sha256) = 64", name="input_sha256_length"),
        ForeignKeyConstraint(
            ["workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_tool_invocations_run_project",
        ),
        UniqueConstraint(
            "workflow_run_id", "idempotency_key", name="uq_tool_invocations_run_idempotency"
        ),
        UniqueConstraint(
            "workflow_run_id",
            "node_key",
            "iteration",
            "tool_name",
            name="uq_tool_invocations_node_iteration_tool",
        ),
        Index("ix_tool_invocations_project_run", "project_id", "workflow_run_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workflow_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    node_key: Mapped[str] = mapped_column(String(120), nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(120), nullable=False)
    permission: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[ToolInvocationStatus] = mapped_column(
        Enum(
            ToolInvocationStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="tool_invocation_status",
        ),
        nullable=False,
    )
    input_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    output_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AgentPlan(Base):
    __tablename__ = "agent_plans"
    __table_args__ = (
        CheckConstraint("active_revision_number >= 1", name="active_revision_number_positive"),
        ForeignKeyConstraint(
            ["thread_id", "project_id"],
            ["conversation_threads.id", "conversation_threads.project_id"],
            ondelete="CASCADE",
            name="fk_agent_plans_thread_project",
        ),
        ForeignKeyConstraint(
            ["workflow_run_id", "project_id"],
            ["workflow_runs.id", "workflow_runs.project_id"],
            ondelete="CASCADE",
            name="fk_agent_plans_run_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_agent_plans_id_project"),
        UniqueConstraint("workflow_run_id", name="uq_agent_plans_workflow_run"),
        Index("ix_agent_plans_thread_status", "thread_id", "status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    workflow_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    intent: Mapped[AgentIntent] = mapped_column(
        Enum(
            AgentIntent,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="agent_intent",
        ),
        nullable=False,
    )
    status: Mapped[AgentPlanStatus] = mapped_column(
        Enum(
            AgentPlanStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="agent_plan_status",
        ),
        default=AgentPlanStatus.DRAFT,
        nullable=False,
    )
    active_revision_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class PlanRevision(Base):
    __tablename__ = "plan_revisions"
    __table_args__ = (
        CheckConstraint("revision_number >= 1", name="revision_number_positive"),
        CheckConstraint("length(plan_sha256) = 64", name="plan_sha256_length"),
        ForeignKeyConstraint(
            ["plan_id", "project_id"],
            ["agent_plans.id", "agent_plans.project_id"],
            ondelete="CASCADE",
            name="fk_plan_revisions_plan_project",
        ),
        ForeignKeyConstraint(
            ["source_message_id", "project_id"],
            ["conversation_messages.id", "conversation_messages.project_id"],
            ondelete="RESTRICT",
            name="fk_plan_revisions_message_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_plan_revisions_id_project"),
        UniqueConstraint("plan_id", "revision_number", name="uq_plan_revisions_plan_number"),
        Index("ix_plan_revisions_plan_status", "plan_id", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_message_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    author: Mapped[PlanAuthor] = mapped_column(
        Enum(
            PlanAuthor,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="plan_author",
        ),
        nullable=False,
    )
    status: Mapped[PlanRevisionStatus] = mapped_column(
        Enum(
            PlanRevisionStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="plan_revision_status",
        ),
        nullable=False,
    )
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    plan_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class AgentTask(Base):
    __tablename__ = "agent_tasks"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
        ForeignKeyConstraint(
            ["plan_revision_id", "project_id"],
            ["plan_revisions.id", "plan_revisions.project_id"],
            ondelete="CASCADE",
            name="fk_agent_tasks_revision_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_agent_tasks_id_project"),
        UniqueConstraint("plan_revision_id", "task_key", name="uq_agent_tasks_revision_key"),
        UniqueConstraint("plan_revision_id", "ordinal", name="uq_agent_tasks_revision_ordinal"),
        Index("ix_agent_tasks_revision_status", "plan_revision_id", "status", "ordinal"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    plan_revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_key: Mapped[str] = mapped_column(String(120), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    capability: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[AgentTaskStatus] = mapped_column(
        Enum(
            AgentTaskStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="agent_task_status",
        ),
        default=AgentTaskStatus.PENDING,
        nullable=False,
    )
    side_effect: Mapped[TaskSideEffect] = mapped_column(
        Enum(
            TaskSideEffect,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="task_side_effect",
        ),
        default=TaskSideEffect.NONE,
        nullable=False,
    )
    network_required: Mapped[bool] = mapped_column(default=False, nullable=False)
    cloud_required: Mapped[bool] = mapped_column(default=False, nullable=False)
    input_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    expected_output_schema: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    required_approvals: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id <> depends_on_task_id", name="tasks_differ"),
        ForeignKeyConstraint(
            ["plan_revision_id", "project_id"],
            ["plan_revisions.id", "plan_revisions.project_id"],
            ondelete="CASCADE",
            name="fk_task_dependencies_revision_project",
        ),
        ForeignKeyConstraint(
            ["task_id", "project_id"],
            ["agent_tasks.id", "agent_tasks.project_id"],
            ondelete="CASCADE",
            name="fk_task_dependencies_task_project",
        ),
        ForeignKeyConstraint(
            ["depends_on_task_id", "project_id"],
            ["agent_tasks.id", "agent_tasks.project_id"],
            ondelete="CASCADE",
            name="fk_task_dependencies_parent_project",
        ),
        UniqueConstraint(
            "plan_revision_id",
            "task_id",
            "depends_on_task_id",
            name="uq_task_dependencies_edge",
        ),
        Index("ix_task_dependencies_revision", "plan_revision_id", "task_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    plan_revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    depends_on_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)


class TaskResult(Base):
    __tablename__ = "task_results"
    __table_args__ = (
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        CheckConstraint("length(output_sha256) = 64", name="output_sha256_length"),
        ForeignKeyConstraint(
            ["task_id", "project_id"],
            ["agent_tasks.id", "agent_tasks.project_id"],
            ondelete="CASCADE",
            name="fk_task_results_task_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_task_results_id_project"),
        UniqueConstraint("task_id", "attempt", name="uq_task_results_task_attempt"),
        Index("ix_task_results_task_created", "task_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[TaskResultStatus] = mapped_column(
        Enum(
            TaskResultStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="task_result_status",
        ),
        nullable=False,
    )
    verification_status: Mapped[VerificationStatus] = mapped_column(
        Enum(
            VerificationStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="verification_status",
        ),
        nullable=False,
    )
    output_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    output_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class LiteratureRecord(Base):
    __tablename__ = "literature_records"
    __table_args__ = (
        CheckConstraint("length(canonical_key) = 64", name="canonical_key_length"),
        CheckConstraint("length(content_sha256) = 64", name="content_sha256_length"),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_literature_records_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_literature_records_id_project"),
        UniqueConstraint(
            "project_id", "canonical_key", name="uq_literature_records_project_canonical"
        ),
        Index("ix_literature_records_project_year", "project_id", "year", "title"),
        Index("ix_literature_records_project_doi", "project_id", "doi"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[LiteratureRecordKind] = mapped_column(
        Enum(
            LiteratureRecordKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="literature_record_kind",
        ),
        nullable=False,
    )
    canonical_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    abstract: Mapped[str | None] = mapped_column(Text)
    year: Mapped[int | None] = mapped_column(Integer)
    publication_date: Mapped[str | None] = mapped_column(String(40))
    language_code: Mapped[str | None] = mapped_column(String(35))
    doi: Mapped[str | None] = mapped_column(String(300))
    url: Mapped[str | None] = mapped_column(Text)
    container_title: Mapped[str | None] = mapped_column(Text)
    authors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    identifiers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    open_access: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    record_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class LiteratureSource(Base):
    __tablename__ = "literature_sources"
    __table_args__ = (
        CheckConstraint("length(payload_sha256) = 64", name="payload_sha256_length"),
        ForeignKeyConstraint(
            ["literature_record_id", "project_id"],
            ["literature_records.id", "literature_records.project_id"],
            ondelete="CASCADE",
            name="fk_literature_sources_record_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_literature_sources_id_project"),
        UniqueConstraint(
            "project_id",
            "provider",
            "external_id",
            name="uq_literature_sources_project_provider_external",
        ),
        Index("ix_literature_sources_record", "literature_record_id", "provider"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    literature_record_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider: Mapped[LiteratureProvider] = mapped_column(
        Enum(
            LiteratureProvider,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="literature_provider",
        ),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(500), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_version: Mapped[int | None] = mapped_column(Integer)
    is_deleted: Mapped[bool] = mapped_column(default=False, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    retrieved_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class ZoteroSyncState(Base):
    __tablename__ = "zotero_sync_states"
    __table_args__ = (
        CheckConstraint("last_library_version >= 0", name="last_library_version_nonnegative"),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_zotero_sync_states_project",
        ),
        UniqueConstraint("project_id", name="uq_zotero_sync_states_project"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    library_path: Mapped[str] = mapped_column(String(200), default="users/0", nullable=False)
    last_library_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    api_version: Mapped[str | None] = mapped_column(String(20))
    schema_version: Mapped[str | None] = mapped_column(String(40))
    last_item_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error_code: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class ExternalSearchRun(Base):
    __tablename__ = "external_search_runs"
    __table_args__ = (
        CheckConstraint("limit_count >= 1", name="limit_count_positive"),
        CheckConstraint("result_count >= 0", name="result_count_nonnegative"),
        CheckConstraint("length(request_sha256) = 64", name="request_sha256_length"),
        CheckConstraint("length(request_hmac) = 64", name="request_hmac_length"),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_external_search_runs_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_external_search_runs_id_project"),
        Index("ix_external_search_runs_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider: Mapped[LiteratureProvider] = mapped_column(
        Enum(
            LiteratureProvider,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="literature_provider",
        ),
        nullable=False,
    )
    kind: Mapped[ExternalSearchKind] = mapped_column(
        Enum(
            ExternalSearchKind,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="external_search_kind",
        ),
        nullable=False,
    )
    query: Mapped[str] = mapped_column(Text, nullable=False)
    limit_count: Mapped[int] = mapped_column(Integer, nullable=False)
    request_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hmac: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ExternalRunStatus] = mapped_column(
        Enum(
            ExternalRunStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="external_run_status",
        ),
        nullable=False,
    )
    result_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ExternalSearchHit(Base):
    __tablename__ = "external_search_hits"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
        ForeignKeyConstraint(
            ["search_run_id", "project_id"],
            ["external_search_runs.id", "external_search_runs.project_id"],
            ondelete="CASCADE",
            name="fk_external_search_hits_run_project",
        ),
        ForeignKeyConstraint(
            ["literature_record_id", "project_id"],
            ["literature_records.id", "literature_records.project_id"],
            ondelete="CASCADE",
            name="fk_external_search_hits_record_project",
        ),
        UniqueConstraint("search_run_id", "ordinal", name="uq_external_search_hits_run_ordinal"),
        Index("ix_external_search_hits_project_run", "project_id", "search_run_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    search_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    literature_record_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str | None] = mapped_column(Text)
    snippet: Mapped[str | None] = mapped_column(Text)
    source_name: Mapped[str | None] = mapped_column(String(300))
    published_date: Mapped[str | None] = mapped_column(String(40))
    hit_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )


class DownloadCandidate(Base):
    __tablename__ = "download_candidates"
    __table_args__ = (
        CheckConstraint("length(payload_sha256) = 64", name="payload_sha256_length"),
        CheckConstraint("length(payload_hmac) = 64", name="payload_hmac_length"),
        CheckConstraint("byte_size IS NULL OR byte_size >= 0", name="byte_size_nonnegative"),
        ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            ondelete="CASCADE",
            name="fk_download_candidates_project",
        ),
        ForeignKeyConstraint(
            ["literature_record_id", "project_id"],
            ["literature_records.id", "literature_records.project_id"],
            ondelete="CASCADE",
            name="fk_download_candidates_record_project",
        ),
        ForeignKeyConstraint(
            ["artifact_id", "project_id"],
            ["artifacts.id", "artifacts.project_id"],
            ondelete="RESTRICT",
            name="fk_download_candidates_artifact_project",
        ),
        ForeignKeyConstraint(
            ["document_version_id", "project_id"],
            ["document_versions.id", "document_versions.project_id"],
            ondelete="RESTRICT",
            name="fk_download_candidates_version_project",
        ),
        UniqueConstraint("id", "project_id", name="uq_download_candidates_id_project"),
        Index("ix_download_candidates_project_status", "project_id", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    literature_record_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    license: Mapped[str] = mapped_column(String(160), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hmac: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[DownloadStatus] = mapped_column(
        Enum(
            DownloadStatus,
            values_callable=enum_values,
            native_enum=False,
            create_constraint=True,
            name="download_status",
        ),
        default=DownloadStatus.PREVIEWED,
        nullable=False,
    )
    resolved_url: Mapped[str | None] = mapped_column(Text)
    media_type: Mapped[str | None] = mapped_column(String(255))
    byte_size: Mapped[int | None] = mapped_column(Integer)
    artifact_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    document_version_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    error_code: Mapped[str | None] = mapped_column(String(120))
    error_message: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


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


@event.listens_for(EvidenceChunk, "before_update")
def prevent_evidence_chunk_update(
    _mapper: Mapper[EvidenceChunk], _connection: Connection, _target: EvidenceChunk
) -> None:
    raise ImmutableRecordError("evidence chunks are immutable within an index version")


@event.listens_for(ChunkEmbedding, "before_update")
def prevent_chunk_embedding_update(
    _mapper: Mapper[ChunkEmbedding], _connection: Connection, _target: ChunkEmbedding
) -> None:
    raise ImmutableRecordError("chunk embeddings are immutable")


@event.listens_for(PromptTemplate, "before_update")
def prevent_prompt_template_update(
    _mapper: Mapper[PromptTemplate], _connection: Connection, _target: PromptTemplate
) -> None:
    raise ImmutableRecordError("prompt templates are versioned and immutable")


@event.listens_for(ConsentGrant, "before_update")
def prevent_consent_scope_update(
    _mapper: Mapper[ConsentGrant], _connection: Connection, target: ConsentGrant
) -> None:
    state = inspect(target)
    immutable_fields = (
        "project_id",
        "model_task_id",
        "granted_by",
        "purpose",
        "provider",
        "model",
        "material_manifest",
        "payload_sha256",
        "granted_at",
    )
    if any(state.attrs[field].history.has_changes() for field in immutable_fields):
        raise ImmutableRecordError("consent scope is immutable; create a new model task")
