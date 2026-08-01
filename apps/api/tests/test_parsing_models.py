from pathlib import Path

import pytest

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.parsing.metrics import character_error_rate, normalize_for_cer
from kotonoha_api.parsing.models import ParsedBlock, ParseResult, SourceLocator, sha256_text


def test_source_locator_enforces_user_facing_numbering() -> None:
    with pytest.raises(ValueError, match="1-based"):
        SourceLocator(part="page:0", ordinal=0, page_number=0)
    with pytest.raises(ValueError, match="nonnegative"):
        SourceLocator(part="source", ordinal=-1)


def test_parsed_block_hashes_exact_text() -> None:
    block = ParsedBlock.create(
        kind=BlockKind.PARAGRAPH,
        text="境界空間",
        locator=SourceLocator(part="source", ordinal=0),
    )

    assert block.content_sha256 == sha256_text("境界空間")


def test_parse_result_page_text_and_kind_filters() -> None:
    page_one = ParsedBlock.create(
        kind=BlockKind.HEADING,
        text="第一章",
        locator=SourceLocator(part="page:1", ordinal=0, page_number=1),
    )
    page_two = ParsedBlock.create(
        kind=BlockKind.PARAGRAPH,
        text="本文",
        locator=SourceLocator(part="page:2", ordinal=1, page_number=2),
    )
    result = ParseResult(
        source_path=Path("paper.pdf"),
        source_format=DocumentFormat.PDF,
        source_sha256="0" * 64,
        blocks=(page_one, page_two),
        page_count=2,
    )

    assert result.text_for_page(2) == "本文"
    assert result.blocks_of_kind(BlockKind.HEADING) == (page_one,)


def test_character_error_rate_normalizes_width_and_whitespace() -> None:
    assert normalize_for_cer("\uff21 B\n\uff23") == "ABC"
    assert character_error_rate("霧 港", "霧港") == 0
    assert character_error_rate("境界", "境") == 0.5
    assert character_error_rate("", "extra") == 1.0
