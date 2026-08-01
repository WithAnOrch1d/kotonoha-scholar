from pathlib import Path

import pytest

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.domain.errors import InvalidDocumentError
from kotonoha_api.parsing.text import TextParser


def test_text_parser_preserves_paragraphs_headings_and_source_lines(tmp_path: Path) -> None:
    source = tmp_path / "teacher-chat.md"
    source.write_text(
        "# 修改意见\n\n补充先行研究。\n说明材料选择。\n\n结论需要收束。\n",
        encoding="utf-8",
    )

    result = TextParser().parse(source)

    assert result.source_format is DocumentFormat.TEXT
    assert [block.kind for block in result.blocks] == [
        BlockKind.HEADING,
        BlockKind.PARAGRAPH,
        BlockKind.PARAGRAPH,
    ]
    assert [block.locator.source_line for block in result.blocks] == [1, 3, 6]
    assert result.blocks[1].text == "补充先行研究。\n说明材料选择。"


def test_text_parser_rejects_non_utf8_and_null_bytes(tmp_path: Path) -> None:
    invalid_utf8 = tmp_path / "invalid.txt"
    invalid_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(InvalidDocumentError, match="UTF-8"):
        TextParser().parse(invalid_utf8)

    null_bytes = tmp_path / "null.txt"
    null_bytes.write_bytes(b"feedback\x00hidden")
    with pytest.raises(InvalidDocumentError, match="null"):
        TextParser().parse(null_bytes)
