from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.parsing.models import (
    IssueSeverity,
    ParsedBlock,
    ParsedComment,
    ParsedRevision,
    ParseIssue,
    ParseQuality,
    ParseResult,
    RevisionKind,
    SourceLocator,
)


class LocatorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part: str
    ordinal: int = Field(ge=0)
    page_number: int | None = Field(default=None, ge=1)
    paragraph_id: str | None = None
    source_line: int | None = Field(default=None, ge=1)
    source_start: int | None = Field(default=None, ge=0)
    source_end: int | None = Field(default=None, ge=0)
    bbox: tuple[float, float, float, float] | None = None
    object_id: str | None = None


class BlockPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: BlockKind
    text: str
    locator: LocatorPayload
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    metadata: dict[str, Any] = Field(default_factory=dict)


class CommentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment_id: str
    text: str
    anchor_text: str
    locator: LocatorPayload
    author: str | None = None
    created_at: str | None = None


class RevisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision_id: str
    kind: RevisionKind
    text: str
    locator: LocatorPayload
    author: str | None = None
    created_at: str | None = None


class IssuePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: IssueSeverity
    message: str
    locator: LocatorPayload | None = None


class QualityPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[IssuePayload] = Field(default_factory=list)
    cross_checks: dict[str, Any] = Field(default_factory=dict)


class ParseResultPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    source_path: str
    source_format: DocumentFormat
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    blocks: list[BlockPayload] = Field(default_factory=list)
    comments: list[CommentPayload] = Field(default_factory=list)
    revisions: list[RevisionPayload] = Field(default_factory=list)
    page_count: int | None = Field(default=None, ge=1)
    ocr_pages: list[int] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    quality: QualityPayload = Field(default_factory=QualityPayload)


def _locator_payload(locator: SourceLocator) -> LocatorPayload:
    return LocatorPayload(
        part=locator.part,
        ordinal=locator.ordinal,
        page_number=locator.page_number,
        paragraph_id=locator.paragraph_id,
        source_line=locator.source_line,
        source_start=locator.source_start,
        source_end=locator.source_end,
        bbox=locator.bbox,
        object_id=locator.object_id,
    )


def parse_result_to_payload(result: ParseResult) -> ParseResultPayload:
    return ParseResultPayload(
        source_path=str(result.source_path),
        source_format=result.source_format,
        source_sha256=result.source_sha256,
        blocks=[
            BlockPayload(
                kind=block.kind,
                text=block.text,
                locator=_locator_payload(block.locator),
                content_sha256=block.content_sha256,
                metadata=block.metadata,
            )
            for block in result.blocks
        ],
        comments=[
            CommentPayload(
                comment_id=comment.comment_id,
                text=comment.text,
                anchor_text=comment.anchor_text,
                locator=_locator_payload(comment.locator),
                author=comment.author,
                created_at=comment.created_at,
            )
            for comment in result.comments
        ],
        revisions=[
            RevisionPayload(
                revision_id=revision.revision_id,
                kind=revision.kind,
                text=revision.text,
                locator=_locator_payload(revision.locator),
                author=revision.author,
                created_at=revision.created_at,
            )
            for revision in result.revisions
        ],
        page_count=result.page_count,
        ocr_pages=list(result.ocr_pages),
        metadata=result.metadata,
        quality=QualityPayload(
            issues=[
                IssuePayload(
                    code=issue.code,
                    severity=issue.severity,
                    message=issue.message,
                    locator=None if issue.locator is None else _locator_payload(issue.locator),
                )
                for issue in result.quality.issues
            ],
            cross_checks=result.quality.cross_checks,
        ),
    )


def _source_locator(payload: LocatorPayload) -> SourceLocator:
    return SourceLocator(**payload.model_dump())


def parse_result_from_payload(payload: ParseResultPayload | dict[str, Any]) -> ParseResult:
    validated = (
        payload
        if isinstance(payload, ParseResultPayload)
        else ParseResultPayload.model_validate(payload)
    )
    return ParseResult(
        source_path=Path(validated.source_path),
        source_format=validated.source_format,
        source_sha256=validated.source_sha256,
        blocks=tuple(
            ParsedBlock(
                kind=block.kind,
                text=block.text,
                locator=_source_locator(block.locator),
                content_sha256=block.content_sha256,
                metadata=block.metadata,
            )
            for block in validated.blocks
        ),
        comments=tuple(
            ParsedComment(
                comment_id=comment.comment_id,
                text=comment.text,
                anchor_text=comment.anchor_text,
                locator=_source_locator(comment.locator),
                author=comment.author,
                created_at=comment.created_at,
            )
            for comment in validated.comments
        ),
        revisions=tuple(
            ParsedRevision(
                revision_id=revision.revision_id,
                kind=revision.kind,
                text=revision.text,
                locator=_source_locator(revision.locator),
                author=revision.author,
                created_at=revision.created_at,
            )
            for revision in validated.revisions
        ),
        page_count=validated.page_count,
        ocr_pages=tuple(validated.ocr_pages),
        metadata=validated.metadata,
        quality=ParseQuality(
            issues=tuple(
                ParseIssue(
                    code=issue.code,
                    severity=issue.severity,
                    message=issue.message,
                    locator=None if issue.locator is None else _source_locator(issue.locator),
                )
                for issue in validated.quality.issues
            ),
            cross_checks=validated.quality.cross_checks,
        ),
    )
