from __future__ import annotations

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

from docx import Document
from lxml import etree
from PIL import Image
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


class Validation:
    def __init__(self) -> None:
        self.checks: list[dict[str, str | bool]] = []

    def check(self, condition: bool, name: str, detail: str = "") -> None:
        self.checks.append({"name": name, "passed": condition, "detail": detail})

    def require(self, condition: bool, name: str, detail: str = "") -> None:
        self.check(condition, name, detail)
        if not condition:
            raise AssertionError(f"{name}: {detail}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", text)


def read_xml(archive: zipfile.ZipFile, name: str) -> etree._Element:
    return etree.fromstring(archive.read(name))


def validate_manifest(validation: Validation) -> None:
    manifest_path = FIXTURES / "manifest.json"
    validation.require(manifest_path.exists(), "manifest exists")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validation.require(manifest["synthetic"] is True, "manifest marks data synthetic")
    validation.require(manifest["license"] == "CC0-1.0", "manifest declares CC0")
    for item in manifest["files"]:
        path = FIXTURES / item["path"]
        validation.require(path.is_file(), f"manifest file exists: {item['path']}")
        validation.require(
            path.stat().st_size == item["bytes"],
            f"manifest size matches: {item['path']}",
        )
        validation.require(
            sha256(path) == item["sha256"],
            f"manifest hash matches: {item['path']}",
        )


def validate_docx(validation: Validation) -> None:
    expected = json.loads(
        (FIXTURES / "expected/document_structure.json").read_text(encoding="utf-8")
    )
    comments_expected = json.loads(
        (FIXTURES / "expected/comments.json").read_text(encoding="utf-8")
    )
    feedback_path = FIXTURES / "source/c_journal_with_teacher_feedback.docx"
    draft_path = FIXTURES / "source/c_journal_draft.docx"
    memo_path = FIXTURES / "feedback/teacher_feedback_memo.docx"

    for path in (feedback_path, draft_path, memo_path):
        validation.require(zipfile.is_zipfile(path), f"DOCX is valid ZIP: {path.name}")
        Document(path)
        validation.check(True, f"python-docx opens: {path.name}")

    document = Document(feedback_path)
    validation.require(
        len(document.comments) == expected["comment_count"],
        "feedback comment count",
        f"got {len(document.comments)}",
    )
    actual_comment_texts = [comment.text for comment in document.comments]
    for item in comments_expected:
        validation.require(
            item["text"] in actual_comment_texts,
            f"comment text present: {item['key']}",
        )
    validation.require(len(document.tables) == expected["table_count"], "table count")
    validation.require(
        len(document.inline_shapes) == expected["image_count"], "inline image count"
    )

    with zipfile.ZipFile(feedback_path) as archive:
        names = set(archive.namelist())
        validation.require("word/comments.xml" in names, "comments part exists")
        validation.require("word/footnotes.xml" in names, "footnotes part exists")
        root = read_xml(archive, "word/document.xml")
        comments_root = read_xml(archive, "word/comments.xml")
        footnotes_root = read_xml(archive, "word/footnotes.xml")

        comment_nodes = comments_root.xpath("./w:comment", namespaces=NS)
        validation.require(
            len(comment_nodes) == expected["comment_count"], "comments XML count"
        )
        ranges = root.xpath(".//w:commentRangeStart", namespaces=NS)
        validation.require(
            len(ranges) == expected["comment_count"], "comment anchor count"
        )

        deletions = [
            "".join(node.itertext()) for node in root.xpath(".//w:del", namespaces=NS)
        ]
        insertions = [
            "".join(node.itertext()) for node in root.xpath(".//w:ins", namespaces=NS)
        ]
        for text in expected["tracked_deletions"]:
            validation.require(text in deletions, f"tracked deletion present: {text}")
        for text in expected["tracked_insertions"]:
            validation.require(text in insertions, f"tracked insertion present: {text}")

        textboxes = root.xpath(".//w:txbxContent", namespaces=NS)
        validation.require(len(textboxes) == expected["textbox_count"], "textbox count")
        footnotes = footnotes_root.xpath(
            "./w:footnote[number(@w:id) > 0]", namespaces=NS
        )
        validation.require(
            len(footnotes) == expected["footnote_count"], "real footnote count"
        )
        validation.require(
            not footnotes_root.xpath(".//w:footnoteReference", namespaces=NS),
            "footnote body has no recursive footnote reference",
        )
        validation.require(
            len(footnotes_root.xpath(".//w:footnoteRef", namespaces=NS))
            == expected["footnote_count"],
            "footnote body marker count",
        )
        fields = root.xpath(".//w:instrText", namespaces=NS)
        citation_fields = [
            node for node in fields if (node.text or "").strip().startswith("CITATION")
        ]
        validation.require(
            len(citation_fields) == expected["citation_field_count"],
            "citation field count",
        )

    with zipfile.ZipFile(draft_path) as archive:
        validation.require(
            "word/comments.xml" not in archive.namelist(),
            "clean draft has no comments part",
        )


def validate_pdfs(validation: Validation) -> None:
    expected_pages = {
        "references/ref_01_boundary_space_cn.pdf": 3,
        "references/ref_02_threshold_narrative_ja.pdf": 3,
        "references/ref_03_sound_memory_cn.pdf": 2,
        "references/ref_04_archive_method_ja.pdf": 2,
        "references/ref_05_two_column_review.pdf": 1,
        "original/kirisato_horizontal.pdf": 2,
        "original/kirisato_vertical_scan.pdf": 1,
    }
    for relative, page_count in expected_pages.items():
        reader = PdfReader(FIXTURES / relative)
        validation.require(
            len(reader.pages) == page_count,
            f"PDF page count: {relative}",
            f"got {len(reader.pages)}",
        )

    cases = json.loads(
        (FIXTURES / "expected/evidence_cases.json").read_text(encoding="utf-8")
    )
    for case in cases:
        path = FIXTURES / case["expected_file"]
        reader = PdfReader(path)
        page_text = reader.pages[case["expected_page"] - 1].extract_text() or ""
        if path.name == "kirisato_vertical_scan.pdf":
            validation.require(
                normalize_text(page_text) == "",
                "vertical scan has no hidden text layer",
            )
            ground_truth = (
                FIXTURES / "original/kirisato_vertical_ground_truth.txt"
            ).read_text(encoding="utf-8")
            validation.require(
                normalize_text(case["excerpt"]) in normalize_text(ground_truth),
                f"vertical ground truth contains: {case['id']}",
            )
        else:
            validation.require(
                normalize_text(case["excerpt"]) in normalize_text(page_text),
                f"evidence text found on expected page: {case['id']}",
            )


def validate_images_and_text(validation: Validation) -> None:
    scan_path = FIXTURES / "original/kirisato_vertical_scan.png"
    with Image.open(scan_path) as image:
        validation.require(image.size == (1654, 2339), "scan image dimensions")
        validation.require(image.mode == "L", "scan image is grayscale")

    route_path = FIXTURES / "assets/boundary_route.png"
    with Image.open(route_path) as image:
        validation.require(image.size == (1200, 520), "route figure dimensions")

    latex = (FIXTURES / "source/c_journal_draft.tex").read_text(encoding="utf-8")
    for token in (
        r"\documentclass",
        r"\footnote",
        r"\begin{table}",
        r"\bibliography{synthetic_references}",
        "雨のやんだ港",
    ):
        validation.require(token in latex, f"LaTeX token present: {token}")

    chat = (FIXTURES / "feedback/chat_feedback.md").read_text(encoding="utf-8")
    validation.require("老师：" in chat, "chat feedback contains teacher turns")
    validation.require("研究者：" in chat, "chat feedback contains researcher turn")


def main() -> int:
    validation = Validation()
    try:
        validate_manifest(validation)
        validate_docx(validation)
        validate_pdfs(validation)
        validate_images_and_text(validation)
    except Exception as exc:  # noqa: BLE001 - CLI boundary emits a structured failure report.
        print(
            json.dumps(
                {"ok": False, "error": str(exc), "checks": validation.checks},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    summary = {
        "ok": True,
        "checks_passed": sum(1 for item in validation.checks if item["passed"]),
        "checks_total": len(validation.checks),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
