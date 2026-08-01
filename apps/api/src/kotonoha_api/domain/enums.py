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
