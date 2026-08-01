from pathlib import Path

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.domain.errors import InvalidDocumentError
from kotonoha_api.parsing.models import (
    ParsedBlock,
    ParseResult,
    SourceLocator,
    sha256_bytes,
)


class TextParser:
    """Parse UTF-8 notes and pasted feedback without executing embedded content."""

    def parse(self, path: Path) -> ParseResult:
        source_bytes = path.read_bytes()
        try:
            source = source_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise InvalidDocumentError("text source must be UTF-8") from error
        if "\x00" in source:
            raise InvalidDocumentError("text source contains null bytes")

        blocks: list[ParsedBlock] = []
        paragraph_lines: list[str] = []
        paragraph_start = 1

        def flush() -> None:
            if not paragraph_lines:
                return
            text = "\n".join(paragraph_lines).strip()
            paragraph_lines.clear()
            if not text:
                return
            is_heading = text.startswith("#") and "\n" not in text
            normalized = text.lstrip("#").strip() if is_heading else text
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.HEADING if is_heading else BlockKind.PARAGRAPH,
                    text=normalized,
                    locator=SourceLocator(
                        part="text",
                        ordinal=len(blocks),
                        source_line=paragraph_start,
                    ),
                )
            )

        for line_number, line in enumerate(source.splitlines(), start=1):
            if not line.strip():
                flush()
                paragraph_start = line_number + 1
                continue
            if not paragraph_lines:
                paragraph_start = line_number
            paragraph_lines.append(line)
        flush()

        return ParseResult(
            source_path=path,
            source_format=DocumentFormat.TEXT,
            source_sha256=sha256_bytes(source_bytes),
            blocks=tuple(blocks),
            metadata={"encoding": "utf-8", "line_count": len(source.splitlines())},
        )
