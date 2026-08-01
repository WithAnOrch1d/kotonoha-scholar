import hashlib
from pathlib import Path

import pytest

from kotonoha_api.domain.enums import BlockKind
from kotonoha_api.domain.errors import InvalidDocumentError, UnsupportedFormatError
from kotonoha_api.parsing.latex import LatexParser
from kotonoha_api.parsing.service import ParsingService

REPOSITORY = Path(__file__).parents[3]
FIXTURES = REPOSITORY / "fixtures"


def test_article_latex_preserves_title_sections_table_and_footnote() -> None:
    path = FIXTURES / "source/c_journal_draft.tex"
    expected_hash = hashlib.sha256(path.read_bytes()).hexdigest()

    result = LatexParser().parse(path)

    assert result.source_sha256 == expected_hash
    assert result.metadata["title"] == "《霧里物語》中“界限空间”的叙事功能"
    assert result.metadata["author"] == "匿名研究者\uff08合成测试稿\uff09"
    assert [block.text for block in result.blocks_of_kind(BlockKind.HEADING)] == [
        "《霧里物語》中“界限空间”的叙事功能",
        "问题提出与研究方法",
        "港口与桥",
        "结论",
    ]
    table = result.blocks_of_kind(BlockKind.TABLE)[0]
    assert table.metadata["rows"] == (
        ("场景", "感知线索", "视角变化"),
        ("港口", "足音", "外部到内部"),
        ("桥", "灯光", "远景到近景"),
        ("车站", "广播", "内部到群体"),
    )
    assert result.blocks_of_kind(BlockKind.FOOTNOTE)[0].text == ("该术语不是既有研究中的固定定义。")
    assert all(
        block.locator.source_line is not None and block.locator.source_line >= 1
        for block in result.blocks
    )


def test_proposal_latex_extracts_citation_keys_and_table() -> None:
    result = LatexParser().parse(FIXTURES / "synthetic_kirikou/input/proposal_draft.tex")

    assert result.metadata["object_counts"] == {
        "headings": 5,
        "tables": 1,
        "footnotes": 0,
        "citations": 1,
    }
    citation = result.blocks_of_kind(BlockKind.FIELD)[0]
    assert citation.text == "li2021,kato2024"
    assert citation.metadata == {"instruction": "cite", "keys": "li2021,kato2024"}
    assert "第一阶段\t整理文献与原作" in result.blocks_of_kind(BlockKind.TABLE)[0].text


def test_latex_does_not_execute_external_include(tmp_path: Path) -> None:
    included = tmp_path / "secret.tex"
    included.write_text("SHOULD NOT BE READ", encoding="utf-8")
    source = tmp_path / "main.tex"
    source.write_text(
        "\\begin{document}visible\\input{secret}\\end{document}",
        encoding="utf-8",
    )

    result = LatexParser().parse(source)

    assert "SHOULD NOT BE READ" not in "\n".join(block.text for block in result.blocks)
    assert [issue.code for issue in result.quality.issues] == ["latex.include_not_resolved"]


def test_latex_rejects_invalid_utf8_and_malformed_source(tmp_path: Path) -> None:
    invalid_encoding = tmp_path / "encoding.tex"
    invalid_encoding.write_bytes(b"\\section{\xff}")
    with pytest.raises(InvalidDocumentError, match="UTF-8"):
        LatexParser().parse(invalid_encoding)

    malformed = tmp_path / "malformed.tex"
    malformed.write_text("\\begin{document}missing end", encoding="utf-8")
    with pytest.raises(InvalidDocumentError, match="invalid LaTeX"):
        LatexParser().parse(malformed)


def test_parsing_service_dispatches_and_rejects_unknown_format(tmp_path: Path) -> None:
    result = ParsingService().parse(FIXTURES / "source/c_journal_draft.tex")
    assert result.source_path.suffix == ".tex"

    unsupported = tmp_path / "notes.rtf"
    unsupported.write_text("notes", encoding="utf-8")
    with pytest.raises(UnsupportedFormatError, match=r"\.rtf"):
        ParsingService().parse(unsupported)
