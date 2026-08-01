from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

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


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str
    environment: str
    checked_at: datetime


class OrmResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    kind: ProjectKind
    description: str | None = Field(default=None, max_length=20_000)

    @field_validator("name")
    @classmethod
    def name_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("project name cannot be blank")
        return normalized


class ProjectResponse(OrmResponse):
    id: UUID
    name: str
    kind: ProjectKind
    status: ProjectStatus
    description: str | None
    created_at: datetime
    updated_at: datetime


class ArtifactResponse(OrmResponse):
    id: UUID
    project_id: UUID
    original_name: str
    media_type: str
    role: ArtifactRole
    byte_size: int
    sha256: str
    created_at: datetime


class DocumentResponse(OrmResponse):
    id: UUID
    project_id: UUID
    title: str
    format: DocumentFormat
    language_code: str | None
    created_at: datetime


class DocumentVersionResponse(OrmResponse):
    id: UUID
    project_id: UUID
    document_id: UUID
    version_number: int
    parent_version_id: UUID | None
    artifact_id: UUID | None
    content_sha256: str
    change_summary: str | None
    created_at: datetime


class ParseJobResponse(OrmResponse):
    id: UUID
    project_id: UUID
    document_id: UUID
    document_version_id: UUID
    job_type: JobType
    status: JobStatus
    attempt: int
    max_attempts: int
    progress: int
    cancellation_requested_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None
    result_summary: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class DocumentUploadResponse(BaseModel):
    artifact: ArtifactResponse
    document: DocumentResponse
    version: DocumentVersionResponse
    job: ParseJobResponse
    artifact_created: bool
    document_created: bool
    job_created: bool


class DocumentParseResponse(OrmResponse):
    id: UUID
    document_version_id: UUID
    source_format: DocumentFormat
    source_sha256: str
    parser_version: str
    page_count: int | None
    ocr_pages: list[int]
    metadata: dict[str, Any] = Field(validation_alias="parse_metadata")
    quality: dict[str, Any]
    created_at: datetime


class ContentBlockResponse(OrmResponse):
    id: UUID
    ordinal: int
    kind: BlockKind
    text: str | None
    page_number: int | None
    locator: dict[str, Any]
    content_sha256: str


class DocumentAnnotationResponse(OrmResponse):
    id: UUID
    ordinal: int
    external_id: str
    kind: AnnotationKind
    text: str
    anchor_text: str | None
    author: str | None
    source_created_at: str | None
    locator: dict[str, Any]
    metadata: dict[str, Any] = Field(validation_alias="annotation_metadata")


class ParseResultResponse(BaseModel):
    parse: DocumentParseResponse
    blocks: list[ContentBlockResponse]
    annotations: list[DocumentAnnotationResponse]
