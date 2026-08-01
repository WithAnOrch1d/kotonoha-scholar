import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from kotonoha_api.domain.enums import BlockKind
from kotonoha_api.domain.errors import InvalidDocumentError
from kotonoha_api.parsing.docx import DocxParseOptions, DocxParser
from kotonoha_api.parsing.models import RevisionKind

REPOSITORY = Path(__file__).parents[3]
FIXTURES = REPOSITORY / "fixtures"


def test_primary_docx_matches_review_markup_and_complex_object_gate() -> None:
    path = FIXTURES / "synthetic_kirikou/input/c_journal_with_feedback.docx"
    expected_manifest = json.loads(
        (FIXTURES / "synthetic_kirikou/manifest.json").read_text(encoding="utf-8")
    )["expected"]["feedback_docx_structure"]
    expected_tasks = json.loads(
        (FIXTURES / "synthetic_kirikou/expected/gold_tasks.json").read_text(encoding="utf-8")
    )
    expected_comments = {
        task["task_id"]: task
        for task in expected_tasks
        if task["source_type"] in {"word_comment", "cross_source_duplicate"}
    }
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    result = DocxParser().parse(path)

    assert result.source_sha256 == before == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result.metadata["object_counts"] == expected_manifest
    assert not [
        issue for issue in result.quality.issues if issue.severity.value in {"warning", "error"}
    ]
    assert result.quality.cross_checks["python_docx"] == {
        "comments": 6,
        "tables": 1,
        "images": 1,
    }
    assert len(result.comments) == 6
    for comment in result.comments:
        task_id, _separator, comment_text = comment.text.partition("\uff1a")
        expected = expected_comments[task_id]
        assert comment_text == expected["source_text"]
        if expected["anchor_text"] is None:
            assert comment.anchor_text == "本文讨论《雾港纪事》中的空间书写"
        else:
            assert comment.anchor_text == expected["anchor_text"]
        assert comment.locator.paragraph_id == expected["paragraph_id"]

    revisions = {revision.kind: revision for revision in result.revisions}
    assert revisions[RevisionKind.DELETION].text == "人物始终处于被动状态"
    assert revisions[RevisionKind.INSERTION].text == "人物在往返行动中持续协商归属"
    assert {revision.locator.paragraph_id for revision in result.revisions} == {"KS-P011"}
    assert "合成内容" in result.blocks_of_kind(BlockKind.TEXTBOX)[0].text
    assert "进一步限定" in result.blocks_of_kind(BlockKind.FOOTNOTE)[0].text
    byte_size = result.blocks_of_kind(BlockKind.IMAGE)[0].metadata["byte_size"]
    assert isinstance(byte_size, int) and byte_size > 0


def test_supplemental_docx_matches_exact_expected_comments_and_structure() -> None:
    expected_structure = json.loads(
        (FIXTURES / "expected/document_structure.json").read_text(encoding="utf-8")
    )
    expected_comments = json.loads(
        (FIXTURES / "expected/comments.json").read_text(encoding="utf-8")
    )

    result = DocxParser().parse(FIXTURES / "source/c_journal_with_teacher_feedback.docx")

    assert result.metadata["object_counts"] == {
        "comments": expected_structure["comment_count"],
        "insertions": 1,
        "deletions": 1,
        "tables": expected_structure["table_count"],
        "text_boxes": expected_structure["textbox_count"],
        "citation_fields": expected_structure["citation_field_count"],
        "footnotes": expected_structure["footnote_count"],
        "images": expected_structure["image_count"],
    }
    actual_by_id = {int(comment.comment_id): comment for comment in result.comments}
    for expected in expected_comments:
        actual = actual_by_id[expected["comment_id"]]
        assert actual.text == expected["text"]
        assert actual.anchor_text == expected["anchor"]
        assert actual.locator.paragraph_id is not None
    assert {revision.text for revision in result.revisions} == {
        *expected_structure["tracked_deletions"],
        *expected_structure["tracked_insertions"],
    }


def test_clean_docx_has_no_review_markup() -> None:
    result = DocxParser().parse(FIXTURES / "source/c_journal_draft.docx")

    assert result.comments == ()
    assert result.revisions == ()
    counts = result.metadata["object_counts"]
    assert isinstance(counts, dict)
    assert counts["comments"] == counts["insertions"] == counts["deletions"] == 0


def test_pandoc_cross_check_is_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        del command, kwargs
        raise AssertionError("default DOCX parsing must not start an external process")

    monkeypatch.setattr("kotonoha_api.parsing.docx.subprocess.run", unexpected_run)

    result = DocxParser().parse(FIXTURES / "source/c_journal_draft.docx")

    assert result.quality.cross_checks["pandoc"] == {"status": "disabled"}


def test_explicit_pandoc_cross_check_uses_systemd_resource_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_command: list[str] = []

    def fake_which(name: str) -> str:
        return f"/usr/bin/{name}"

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        observed_command.extend(command)
        output_argument = next(value for value in command if value.startswith("--output="))
        spans = [
            {"t": "Span", "c": [["", [class_name], []], []]}
            for class_name in [*(["comment-start"] * 6), "insertion", "deletion"]
        ]
        Path(output_argument.removeprefix("--output=")).write_text(
            json.dumps({"blocks": spans}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("kotonoha_api.parsing.docx.shutil.which", fake_which)
    monkeypatch.setattr("kotonoha_api.parsing.docx.subprocess.run", fake_run)

    result = DocxParser(options=DocxParseOptions(enable_pandoc_cross_check=True)).parse(
        FIXTURES / "synthetic_kirikou/input/c_journal_with_feedback.docx"
    )

    pandoc_check = result.quality.cross_checks["pandoc"]
    assert isinstance(pandoc_check, dict)
    assert pandoc_check["status"] == "passed"
    assert observed_command[:6] == [
        "/usr/bin/systemd-run",
        "--user",
        "--pipe",
        "--wait",
        "--collect",
        "--quiet",
    ]
    assert "MemoryMax=1073741824" in observed_command
    assert "MemorySwapMax=268435456" in observed_command
    assert "TasksMax=32" in observed_command
    assert "RuntimeMaxSec=30s" in observed_command
    assert "LimitFSIZE=33554432" in observed_command


def test_pandoc_timeout_is_reported_without_failing_primary_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kotonoha_api.parsing.docx.shutil.which", lambda name: f"/usr/bin/{name}")

    def fake_timeout(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        del kwargs
        raise subprocess.TimeoutExpired(command, timeout=30)

    monkeypatch.setattr("kotonoha_api.parsing.docx.subprocess.run", fake_timeout)

    result = DocxParser(options=DocxParseOptions(enable_pandoc_cross_check=True)).parse(
        FIXTURES / "source/c_journal_draft.docx"
    )

    assert result.quality.cross_checks["pandoc"] == {
        "status": "resource-limited",
        "reason": "timeout",
    }
    assert [issue.code for issue in result.quality.issues][-1] == ("docx.pandoc_resource_limited")


@pytest.mark.system_pandoc
def test_pandoc_cross_check_matches_ooxml_when_installed() -> None:
    if shutil.which("pandoc") is None:
        if os.getenv("KOTONOHA_REQUIRE_SYSTEM_PARSERS") == "1":
            pytest.fail("Pandoc is required for the strict parsing gate")
        pytest.skip("Pandoc is not installed")

    result = DocxParser(options=DocxParseOptions(enable_pandoc_cross_check=True)).parse(
        FIXTURES / "synthetic_kirikou/input/c_journal_with_feedback.docx"
    )

    assert result.quality.cross_checks["pandoc"] == {
        "status": "passed",
        "comments": 6,
        "insertions": 1,
        "deletions": 1,
    }


def test_docx_rejects_non_zip_and_unsafe_package_parts(tmp_path: Path) -> None:
    invalid = tmp_path / "invalid.docx"
    invalid.write_text("not a ZIP", encoding="utf-8")
    with pytest.raises(InvalidDocumentError, match="valid ZIP"):
        DocxParser().parse(invalid)

    unsafe = tmp_path / "unsafe.docx"
    with ZipFile(unsafe, "w", ZIP_DEFLATED) as archive:
        archive.writestr("../document.xml", "<document/>")
        archive.writestr("word/document.xml", "<document/>")
    with pytest.raises(InvalidDocumentError, match="unsafe part name"):
        DocxParser().parse(unsafe)


def test_docx_rejects_package_without_document_part(tmp_path: Path) -> None:
    path = tmp_path / "missing-document.docx"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")

    with pytest.raises(InvalidDocumentError, match=r"document\.xml"):
        DocxParser().parse(path)
