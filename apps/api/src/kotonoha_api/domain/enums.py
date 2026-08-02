from enum import StrEnum


class ProjectKind(StrEnum):
    JOURNAL_ARTICLE = "journal_article"
    THESIS = "thesis"


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ArtifactRole(StrEnum):
    MANUSCRIPT = "manuscript"
    FEEDBACK = "feedback"
    REFERENCE = "reference"
    SOURCE_TEXT = "source_text"
    EXPORT = "export"
    OTHER = "other"


class DocumentFormat(StrEnum):
    DOCX = "docx"
    LATEX = "latex"
    PDF = "pdf"
    TEXT = "text"
    IMAGE = "image"
    OTHER = "other"


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    TABLE = "table"
    IMAGE = "image"
    FOOTNOTE = "footnote"
    TEXTBOX = "textbox"
    FIELD = "field"
    PAGE = "page"
    OTHER = "other"


class AnnotationKind(StrEnum):
    COMMENT = "comment"
    INSERTION = "insertion"
    DELETION = "deletion"


class JobType(StrEnum):
    PARSE_DOCUMENT = "parse_document"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RetrievalMode(StrEnum):
    KEYWORD = "keyword"
    VECTOR = "vector"
    HYBRID = "hybrid"


class ModelProvider(StrEnum):
    OPENAI = "openai"
    DEEPSEEK = "deepseek"


class ModelTaskStatus(StrEnum):
    DRAFT = "draft"
    AUTHORIZED = "authorized"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    REFUSED = "refused"
    FAILED = "failed"
    REVOKED = "revoked"


class ModelCallStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    REFUSED = "refused"
    FAILED = "failed"


class ModelAttemptStatus(StrEnum):
    SUCCEEDED = "succeeded"
    RETRYABLE_ERROR = "retryable_error"
    FINAL_ERROR = "final_error"


class EvidenceStatementType(StrEnum):
    SOURCE = "source"
    SUMMARY = "summary"
    INFERENCE = "inference"
    USER_VIEW = "user_view"
    UNVERIFIED = "unverified"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class WorkflowStatus(StrEnum):
    RUNNING = "running"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


class NodeRunStatus(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ApprovalType(StrEnum):
    CLOUD_SCOPE = "cloud_scope"
    PLAN = "plan"
    EVIDENCE = "evidence"
    ACADEMIC_CLAIM = "academic_claim"
    CITATION = "citation"
    STRUCTURAL_CHANGE = "structural_change"
    EXPORT = "export"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class WorkflowMemoryKind(StrEnum):
    THREAD_SUMMARY = "thread_summary"
    PROJECT_FACT = "project_fact"
    PLAN = "plan"
    EVIDENCE_REFERENCE = "evidence_reference"
    REFLECTION = "reflection"
    RUN_HISTORY = "run_history"


class ToolInvocationStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class AssistantRoute(StrEnum):
    DIRECT = "direct"
    CLARIFY = "clarify"
    PLANNED = "planned"
    SPECIALIZED = "specialized"


class AgentIntent(StrEnum):
    DIRECT_CHAT = "direct_chat"
    DOCUMENT_QA = "document_qa"
    LITERATURE_RESEARCH = "literature_research"
    DOCUMENT_READING = "document_reading"
    TEXT_ANALYSIS = "text_analysis"
    RESEARCH_DESIGN = "research_design"
    OUTLINE_WRITING = "outline_writing"
    REVISION = "revision"
    SUBMISSION = "submission"
    GENERAL_RESEARCH = "general_research"


class AgentPlanStatus(StrEnum):
    DRAFT = "draft"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    ACTIVE = "active"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class PlanRevisionStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class PlanAuthor(StrEnum):
    AGENT = "agent"
    USER = "user"


class AgentTaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class TaskSideEffect(StrEnum):
    NONE = "none"
    PROJECT_WRITE = "project_write"
    DOCUMENT_WRITE = "document_write"
    EXTERNAL_NETWORK = "external_network"
    EXPORT = "export"


class TaskResultStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class VerificationStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NEEDS_USER = "needs_user"


class LiteratureProvider(StrEnum):
    ZOTERO_LOCAL = "zotero_local"
    OPENALEX = "openalex"
    CROSSREF = "crossref"
    BRAVE = "brave"
    UNPAYWALL = "unpaywall"


class LiteratureRecordKind(StrEnum):
    ARTICLE = "article"
    BOOK = "book"
    BOOK_CHAPTER = "book_chapter"
    THESIS = "thesis"
    CONFERENCE = "conference"
    WEBPAGE = "webpage"
    ATTACHMENT = "attachment"
    OTHER = "other"


class ExternalSearchKind(StrEnum):
    ACADEMIC = "academic"
    WEB = "web"
    OPEN_ACCESS = "open_access"


class ExternalRunStatus(StrEnum):
    PREVIEWED = "previewed"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"


class DownloadStatus(StrEnum):
    PREVIEWED = "previewed"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
