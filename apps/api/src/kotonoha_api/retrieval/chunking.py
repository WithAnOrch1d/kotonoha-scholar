from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kotonoha_api.domain.enums import BlockKind

WHITESPACE = re.compile(r"[\t\x0b\x0c\r ]+")


@dataclass(frozen=True, slots=True)
class SourceBlock:
    id: UUID
    ordinal: int
    kind: BlockKind
    text: str
    page_number: int | None
    locator: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    ordinal: int
    section_path: tuple[str, ...]
    text: str
    page_start: int | None
    page_end: int | None
    source_block_ids: tuple[UUID, ...]
    locator: dict[str, Any]
    content_sha256: str


def normalize_text(value: str) -> str:
    lines = [WHITESPACE.sub(" ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def _heading_level(block: SourceBlock) -> int:
    metadata = block.locator.get("metadata")
    raw_level = metadata.get("level") if isinstance(metadata, dict) else None
    if isinstance(raw_level, int) and raw_level >= 0:
        return raw_level
    return 1


def _render(section_path: tuple[str, ...], blocks: list[SourceBlock]) -> str:
    normalized_blocks = [normalize_text(block.text) for block in blocks]
    body = _join_blocks([text for text in normalized_blocks if text])
    if not section_path:
        return body
    section = " > ".join(section_path)
    return f"section: {section}\n{body}" if body else f"section: {section}"


def _join_blocks(blocks: list[str]) -> str:
    if not blocks:
        return ""
    sentence_endings = {
        "\u3002",
        "\uff01",
        "\uff1f",
        ".",
        "!",
        "?",
        ":",
        ";",
        "\uff1a",
        "\uff1b",
    }
    result = blocks[0]
    for current in blocks[1:]:
        if result[-1] in sentence_endings:
            separator = "\n"
        elif _is_cjk(result[-1]) and _is_cjk(current[0]):
            separator = ""
        else:
            separator = " "
        result = f"{result}{separator}{current}"
    return result


def _is_cjk(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3040 <= codepoint <= 0x30FF
        or 0x3400 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
    )


def _draft(
    *,
    ordinal: int,
    section_path: tuple[str, ...],
    blocks: list[SourceBlock],
    text_override: str | None = None,
    source_offsets: tuple[int, int] | None = None,
) -> ChunkDraft:
    text = text_override if text_override is not None else _render(section_path, blocks)
    pages = [block.page_number for block in blocks if block.page_number is not None]
    locator: dict[str, Any] = {
        "source_block_ordinals": [block.ordinal for block in blocks],
        "source_kind": "source_evidence",
    }
    if source_offsets is not None:
        locator["source_start"], locator["source_end"] = source_offsets
    return ChunkDraft(
        ordinal=ordinal,
        section_path=section_path,
        text=text,
        page_start=min(pages) if pages else None,
        page_end=max(pages) if pages else None,
        source_block_ids=tuple(block.id for block in blocks),
        locator=locator,
        content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def _split_oversized(
    *,
    block: SourceBlock,
    section_path: tuple[str, ...],
    max_chars: int,
    overlap_chars: int,
    ordinal_start: int,
) -> list[ChunkDraft]:
    body = normalize_text(block.text)
    prefix = f"section: {' > '.join(section_path)}\n" if section_path else ""
    available = max(1, max_chars - len(prefix))
    drafts: list[ChunkDraft] = []
    start = 0
    while start < len(body):
        end = min(len(body), start + available)
        if end < len(body):
            sentence_marks = ("\u3002", "\uff01", "\uff1f", ".", "!", "?", "\n")
            sentence_end = max(body.rfind(mark, start, end) for mark in sentence_marks)
            if sentence_end > start + available // 2:
                end = sentence_end + 1
        text = f"{prefix}{body[start:end]}"
        drafts.append(
            _draft(
                ordinal=ordinal_start + len(drafts),
                section_path=section_path,
                blocks=[block],
                text_override=text,
                source_offsets=(start, end),
            )
        )
        if end >= len(body):
            break
        start = max(start + 1, end - overlap_chars)
    return drafts


def chunk_blocks(
    blocks: list[SourceBlock],
    *,
    max_chars: int = 900,
    overlap_chars: int = 120,
) -> list[ChunkDraft]:
    if max_chars < 200:
        raise ValueError("chunk maximum must be at least 200 characters")
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("chunk overlap must be nonnegative and smaller than the maximum")

    drafts: list[ChunkDraft] = []
    section_levels: list[str] = []
    pending: list[SourceBlock] = []
    pending_section: tuple[str, ...] = ()
    pending_page: int | None = None

    def flush() -> None:
        nonlocal pending, pending_page
        if pending:
            drafts.append(
                _draft(
                    ordinal=len(drafts),
                    section_path=pending_section,
                    blocks=pending,
                )
            )
            pending = []
            pending_page = None

    for block in sorted(blocks, key=lambda item: item.ordinal):
        text = normalize_text(block.text)
        if not text:
            continue
        if block.kind is BlockKind.HEADING:
            flush()
            level = _heading_level(block)
            level = max(0, level - 1)
            if level >= len(section_levels):
                section_levels.append(text)
            else:
                section_levels[level] = text
                del section_levels[level + 1 :]
            continue

        section_path = tuple(section_levels)
        rendered_single = _render(section_path, [block])
        if len(rendered_single) > max_chars:
            flush()
            oversized = _split_oversized(
                block=block,
                section_path=section_path,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
                ordinal_start=len(drafts),
            )
            drafts.extend(oversized)
            continue

        crosses_page = (
            pending
            and pending_page is not None
            and block.page_number is not None
            and block.page_number != pending_page
        )
        crosses_section = bool(pending and section_path != pending_section)
        too_large = bool(pending and len(_render(section_path, [*pending, block])) > max_chars)
        if crosses_page or crosses_section or too_large:
            flush()
        if not pending:
            pending_section = section_path
            pending_page = block.page_number
        pending.append(block)

    flush()
    return drafts
