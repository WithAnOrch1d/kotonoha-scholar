import hashlib
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from kotonoha_api.domain.enums import BlockKind, DocumentFormat


class IssueSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class RevisionKind(StrEnum):
    INSERTION = "insertion"
    DELETION = "deletion"


class TextOrientation(StrEnum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"
    UNKNOWN = "unknown"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class SourceLocator:
    part: str
    ordinal: int
    page_number: int | None = None
    paragraph_id: str | None = None
    source_line: int | None = None
    source_start: int | None = None
    source_end: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    object_id: str | None = None

    def __post_init__(self) -> None:
        if self.ordinal < 0:
            raise ValueError("locator ordinal must be nonnegative")
        if self.page_number is not None and self.page_number < 1:
            raise ValueError("page numbers are 1-based")
        if self.source_line is not None and self.source_line < 1:
            raise ValueError("source lines are 1-based")


@dataclass(frozen=True, slots=True)
class ParsedBlock:
    kind: BlockKind
    text: str
    locator: SourceLocator
    content_sha256: str
    metadata: dict[str, object] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        kind: BlockKind,
        text: str,
        locator: SourceLocator,
        metadata: dict[str, object] | None = None,
    ) -> "ParsedBlock":
        return cls(
            kind=kind,
            text=text,
            locator=locator,
            content_sha256=sha256_text(text),
            metadata={} if metadata is None else metadata,
        )


@dataclass(frozen=True, slots=True)
class ParsedComment:
    comment_id: str
    text: str
    anchor_text: str
    locator: SourceLocator
    author: str | None = None
    created_at: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedRevision:
    revision_id: str
    kind: RevisionKind
    text: str
    locator: SourceLocator
    author: str | None = None
    created_at: str | None = None


@dataclass(frozen=True, slots=True)
class ParseIssue:
    code: str
    severity: IssueSeverity
    message: str
    locator: SourceLocator | None = None


@dataclass(frozen=True, slots=True)
class ParseQuality:
    issues: tuple[ParseIssue, ...] = ()
    cross_checks: dict[str, object] = field(default_factory=dict)

    @property
    def has_errors(self) -> bool:
        return any(issue.severity is IssueSeverity.ERROR for issue in self.issues)


@dataclass(frozen=True, slots=True)
class ParseResult:
    source_path: Path
    source_format: DocumentFormat
    source_sha256: str
    blocks: tuple[ParsedBlock, ...]
    comments: tuple[ParsedComment, ...] = ()
    revisions: tuple[ParsedRevision, ...] = ()
    page_count: int | None = None
    ocr_pages: tuple[int, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)
    quality: ParseQuality = field(default_factory=ParseQuality)

    def __post_init__(self) -> None:
        if len(self.source_sha256) != 64:
            raise ValueError("source SHA-256 must contain 64 hexadecimal characters")
        if self.page_count is not None and self.page_count < 1:
            raise ValueError("a paged document must contain at least one page")
        if any(page < 1 for page in self.ocr_pages):
            raise ValueError("OCR page numbers are 1-based")

    def blocks_of_kind(self, kind: BlockKind) -> tuple[ParsedBlock, ...]:
        return tuple(block for block in self.blocks if block.kind is kind)

    def text_for_page(self, page_number: int) -> str:
        if page_number < 1:
            raise ValueError("page numbers are 1-based")
        return "\n".join(
            block.text for block in self.blocks if block.locator.page_number == page_number
        )

    def with_blocks(
        self, blocks: tuple[ParsedBlock, ...], *, quality: ParseQuality | None = None
    ) -> "ParseResult":
        return replace(self, blocks=blocks, quality=self.quality if quality is None else quality)
