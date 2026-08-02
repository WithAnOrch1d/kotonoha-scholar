from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
from kotonoha_api.providers.contracts import ResearchAssistanceResult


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


class EvidenceIndexResponse(BaseModel):
    project_id: UUID
    document_id: UUID
    document_version_id: UUID
    index_version: str
    model_id: str
    chunk_count: int
    embedding_count: int
    created: bool


class RetrievalSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=20_000)
    mode: RetrievalMode = RetrievalMode.HYBRID
    top_k: int = Field(default=5, ge=1, le=100)
    document_version_ids: list[UUID] | None = Field(default=None, max_length=500)

    @field_validator("query")
    @classmethod
    def query_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("retrieval query cannot be blank")
        return normalized


class EvidenceHitResponse(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    version_number: int
    artifact_id: UUID | None
    source_name: str
    document_title: str
    rank: int
    keyword_rank: int | None
    keyword_score: float | None
    vector_rank: int | None
    vector_score: float | None
    fusion_score: float
    section_path: list[str]
    page_start: int | None
    page_end: int | None
    text: str
    content_sha256: str
    source_block_ids: list[UUID]
    locator: dict[str, Any]


class RetrievalSearchResponse(BaseModel):
    run_id: UUID
    project_id: UUID
    query: str
    mode: RetrievalMode
    model_id: str | None
    index_version: str
    document_version_ids: list[UUID]
    latency_ms: float
    hits: list[EvidenceHitResponse]


class ResearchProviderStatusResponse(BaseModel):
    provider: LiteratureProvider
    configured: bool
    purpose: str
    credential: str | None
    local_only: bool


class ZoteroSyncRequest(BaseModel):
    full: bool = False


class ZoteroSyncStateResponse(OrmResponse):
    project_id: UUID
    library_path: str
    last_library_version: int
    api_version: str | None
    schema_version: str | None
    last_item_count: int
    last_synced_at: datetime | None
    last_error_code: str | None


class ZoteroSyncResponse(BaseModel):
    state: ZoteroSyncStateResponse
    imported: int
    updated: int
    deleted: int


class LiteratureRecordResponse(OrmResponse):
    id: UUID
    project_id: UUID
    kind: LiteratureRecordKind
    title: str
    abstract: str | None
    year: int | None
    publication_date: str | None
    language_code: str | None
    doi: str | None
    url: str | None
    container_title: str | None
    authors: list[dict[str, Any]]
    identifiers: dict[str, Any]
    open_access: dict[str, Any]
    metadata: dict[str, Any] = Field(validation_alias="record_metadata")
    content_sha256: str
    created_at: datetime
    updated_at: datetime


class ExternalSearchPreviewRequest(BaseModel):
    provider: LiteratureProvider
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=20, ge=1, le=200)

    @field_validator("query")
    @classmethod
    def external_query_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("external search query cannot be blank")
        return normalized


class ExternalSearchExecuteRequest(BaseModel):
    confirmed: Literal[True]
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ExternalSearchHitResponse(OrmResponse):
    id: UUID
    ordinal: int
    literature_record_id: UUID | None
    title: str
    url: str | None
    snippet: str | None
    source_name: str | None
    published_date: str | None
    metadata: dict[str, Any] = Field(validation_alias="hit_metadata")


class ExternalSearchRunResponse(OrmResponse):
    id: UUID
    project_id: UUID
    provider: LiteratureProvider
    kind: ExternalSearchKind
    query: str
    limit_count: int
    request_manifest: dict[str, Any]
    request_sha256: str
    status: ExternalRunStatus
    result_count: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class ExternalSearchResponse(BaseModel):
    run: ExternalSearchRunResponse
    hits: list[ExternalSearchHitResponse]
    requires_confirmation: bool = False


class DownloadPreviewRequest(BaseModel):
    literature_record_id: UUID
    source_url: str = Field(min_length=1, max_length=4000)


class DownloadExecuteRequest(BaseModel):
    confirmed: Literal[True]
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DownloadCandidateResponse(OrmResponse):
    id: UUID
    project_id: UUID
    literature_record_id: UUID
    source_url: str
    license: str
    payload_sha256: str
    status: DownloadStatus
    resolved_url: str | None
    media_type: str | None
    byte_size: int | None
    artifact_id: UUID | None
    document_version_id: UUID | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class DownloadExecutionResponse(BaseModel):
    candidate: DownloadCandidateResponse
    document_id: UUID | None = None
    parse_job_id: UUID | None = None


class ModelTaskPreviewRequest(BaseModel):
    provider: ModelProvider
    purpose: str = Field(min_length=1, max_length=2000)
    instruction: str = Field(min_length=1, max_length=20_000)
    evidence_chunk_ids: list[UUID] = Field(min_length=1, max_length=100)
    max_output_tokens: int | None = Field(default=None, ge=64, le=32_000)
    max_total_tokens: int | None = Field(default=None, ge=128, le=1_000_000)
    max_cost_microusd: int | None = Field(default=None, ge=1, le=1_000_000_000)

    @field_validator("purpose", "instruction")
    @classmethod
    def model_text_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("model task text cannot be blank")
        return normalized

    @field_validator("evidence_chunk_ids")
    @classmethod
    def evidence_ids_must_be_unique(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("evidence chunk IDs must be unique")
        return value


class MaterialScopeResponse(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    source_name: str
    section_path: list[str]
    page_start: int | None
    page_end: int | None
    content_sha256: str
    characters: int


class ModelTaskResponse(OrmResponse):
    id: UUID
    project_id: UUID
    provider: ModelProvider
    model: str
    purpose: str
    instruction: str
    material_manifest: list[MaterialScopeResponse]
    payload_sha256: str
    payload_bytes: int
    estimated_input_tokens: int
    estimated_cost_microusd: int
    max_output_tokens: int
    max_total_tokens: int
    max_cost_microusd: int | None
    status: ModelTaskStatus
    created_at: datetime
    updated_at: datetime


class ModelTaskPreviewResponse(BaseModel):
    task: ModelTaskResponse
    requires_consent: Literal[True] = True
    price_snapshot_date: str | None
    price_source_url: str | None


class ConsentGrantRequest(BaseModel):
    confirmed: Literal[True]
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ConsentGrantResponse(OrmResponse):
    id: UUID
    project_id: UUID
    model_task_id: UUID
    granted_by: UUID
    purpose: str
    provider: ModelProvider
    model: str
    material_manifest: list[MaterialScopeResponse]
    payload_sha256: str
    granted_at: datetime
    revoked_at: datetime | None


class ModelCallAttemptResponse(OrmResponse):
    id: UUID
    model_call_id: UUID
    attempt_number: int
    status: ModelAttemptStatus
    http_status: int | None
    provider_request_id: str | None
    latency_ms: float
    retry_delay_ms: int
    error_category: str | None
    error_code: str | None
    created_at: datetime


class ModelCallResponse(OrmResponse):
    id: UUID
    project_id: UUID
    model_task_id: UUID
    consent_grant_id: UUID
    provider: ModelProvider
    model: str
    request_payload_sha256: str
    status: ModelCallStatus
    attempt_count: int
    provider_request_id: str | None
    input_tokens: int | None
    cached_input_tokens: int | None
    cache_write_input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    estimated_cost_microusd: int | None
    latency_ms: float | None
    result: ResearchAssistanceResult | None
    error_category: str | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime
    finished_at: datetime | None


class ModelProviderStatusResponse(BaseModel):
    provider: ModelProvider
    configured: bool
    default_model: str
    price_snapshot_date: str | None
    price_source_url: str | None


class WorkflowStartRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)
    document_version_ids: list[UUID] = Field(default_factory=list, max_length=100)
    evidence_chunk_ids: list[UUID] = Field(default_factory=list, max_length=20)
    provider: ModelProvider = ModelProvider.DEEPSEEK
    model: str | None = Field(default=None, min_length=1, max_length=255)
    structural_change_expected: bool = False

    @field_validator("goal")
    @classmethod
    def goal_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("goal cannot be blank")
        return normalized

    @field_validator("document_version_ids", "evidence_chunk_ids")
    @classmethod
    def ids_must_be_unique(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("IDs must be unique")
        return value

    @field_validator("model")
    @classmethod
    def model_cannot_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("model cannot be blank")
        return normalized


class WorkflowResumeRequest(BaseModel):
    approval_request_id: UUID
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=2000)


class WorkflowRunResponse(OrmResponse):
    id: UUID
    project_id: UUID
    thread_id: UUID
    parent_workflow_run_id: UUID | None
    graph_name: str
    graph_version: str
    goal: str
    input_manifest: dict[str, Any]
    status: WorkflowStatus
    current_node: str | None
    current_approval_id: UUID | None
    reflection_count: int
    max_reflections: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class ApprovalRequestResponse(OrmResponse):
    id: UUID
    project_id: UUID
    workflow_run_id: UUID
    approval_type: ApprovalType
    sequence: int
    status: ApprovalStatus
    subject_manifest: dict[str, Any]
    payload_sha256: str
    requested_at: datetime
    decided_at: datetime | None
    decided_by: UUID | None
    decision_comment: str | None


class WorkflowNodeRunResponse(OrmResponse):
    id: UUID
    project_id: UUID
    workflow_run_id: UUID
    node_key: str
    iteration: int
    status: NodeRunStatus
    input_sha256: str
    output_summary: dict[str, Any]
    execution_count: int
    error_code: str | None
    error_message: str | None
    started_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class WorkflowMemoryResponse(OrmResponse):
    id: UUID
    project_id: UUID
    thread_id: UUID
    workflow_run_id: UUID
    kind: WorkflowMemoryKind
    memory_key: str
    content: dict[str, Any]
    content_sha256: str
    created_at: datetime


class ToolInvocationResponse(OrmResponse):
    id: UUID
    project_id: UUID
    workflow_run_id: UUID
    node_key: str
    iteration: int
    tool_name: str
    permission: str
    status: ToolInvocationStatus
    input_sha256: str
    output_manifest: dict[str, Any]
    attempt_count: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class WorkflowSnapshotResponse(BaseModel):
    run: WorkflowRunResponse
    current_approval: ApprovalRequestResponse | None
    approvals: list[ApprovalRequestResponse]
    nodes: list[WorkflowNodeRunResponse]
    tools: list[ToolInvocationResponse]
    memories: list[WorkflowMemoryResponse]


class AssistantThreadCreate(BaseModel):
    title: str = Field(default="新研究对话", min_length=1, max_length=300)

    @field_validator("title")
    @classmethod
    def title_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("thread title cannot be blank")
        return normalized


class AssistantThreadResponse(OrmResponse):
    id: UUID
    project_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationMessageResponse(OrmResponse):
    id: UUID
    project_id: UUID
    thread_id: UUID
    role: MessageRole
    content: str
    content_sha256: str
    message_metadata: dict[str, Any]
    created_at: datetime


class AssistantTurnRequest(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)
    document_version_ids: list[UUID] = Field(default_factory=list, max_length=100)
    evidence_chunk_ids: list[UUID] = Field(default_factory=list, max_length=100)
    use_cloud_model: bool = False
    provider: ModelProvider = ModelProvider.DEEPSEEK
    model: str | None = Field(default=None, min_length=1, max_length=255)
    max_output_tokens: int | None = Field(default=None, ge=64, le=32_000)
    max_total_tokens: int | None = Field(default=None, ge=128, le=1_000_000)
    max_cost_microusd: int | None = Field(default=None, ge=1, le=1_000_000_000)

    @field_validator("content")
    @classmethod
    def content_cannot_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("assistant turn cannot be blank")
        return normalized

    @field_validator("model")
    @classmethod
    def assistant_model_cannot_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("assistant model cannot be blank")
        return normalized

    @field_validator("document_version_ids", "evidence_chunk_ids")
    @classmethod
    def assistant_ids_must_be_unique(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("assistant material IDs must be unique")
        return value


class AssistantPlanTaskEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_key: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9_]+$")
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=4000)
    capability: str = Field(min_length=1, max_length=160)
    depends_on: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("depends_on")
    @classmethod
    def dependencies_must_be_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("task dependencies must be unique")
        return value


class AssistantResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_request_id: UUID
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "edit", "reject"]
    edited_tasks: list[AssistantPlanTaskEdit] | None = Field(
        default=None, min_length=1, max_length=50
    )
    comment: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def edited_tasks_match_decision(self) -> "AssistantResumeRequest":
        if self.decision == "edit" and not self.edited_tasks:
            raise ValueError("edit decision requires edited_tasks")
        if self.decision != "edit" and self.edited_tasks is not None:
            raise ValueError("edited_tasks are only valid for edit decision")
        return self


class AgentPlanResponse(OrmResponse):
    id: UUID
    project_id: UUID
    thread_id: UUID
    workflow_run_id: UUID
    intent: AgentIntent
    status: AgentPlanStatus
    active_revision_number: int
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class PlanRevisionResponse(OrmResponse):
    id: UUID
    project_id: UUID
    plan_id: UUID
    source_message_id: UUID
    revision_number: int
    author: PlanAuthor
    status: PlanRevisionStatus
    goal: str
    rationale: str
    plan_sha256: str
    created_at: datetime


class AgentTaskResponse(OrmResponse):
    id: UUID
    project_id: UUID
    plan_revision_id: UUID
    task_key: str
    ordinal: int
    title: str
    description: str
    capability: str
    status: AgentTaskStatus
    side_effect: TaskSideEffect
    network_required: bool
    cloud_required: bool
    input_manifest: dict[str, Any]
    expected_output_schema: dict[str, Any]
    required_approvals: list[str]
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class TaskDependencyResponse(OrmResponse):
    id: UUID
    project_id: UUID
    plan_revision_id: UUID
    task_id: UUID
    depends_on_task_id: UUID


class TaskResultResponse(OrmResponse):
    id: UUID
    project_id: UUID
    task_id: UUID
    attempt: int
    status: TaskResultStatus
    verification_status: VerificationStatus
    output_manifest: dict[str, Any]
    output_sha256: str
    verification: dict[str, Any]
    error_code: str | None
    error_message: str | None
    created_at: datetime


class AssistantRunSnapshotResponse(BaseModel):
    run: WorkflowRunResponse
    plan: AgentPlanResponse | None
    revisions: list[PlanRevisionResponse]
    active_revision: PlanRevisionResponse | None
    tasks: list[AgentTaskResponse]
    dependencies: list[TaskDependencyResponse]
    results: list[TaskResultResponse]
    current_approval: ApprovalRequestResponse | None
    approvals: list[ApprovalRequestResponse]
    nodes: list[WorkflowNodeRunResponse]
    tools: list[ToolInvocationResponse]


class AssistantThreadSnapshotResponse(BaseModel):
    thread: AssistantThreadResponse
    messages: list[ConversationMessageResponse]
    runs: list[WorkflowRunResponse]
