import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from kotonoha_api.domain.errors import InvalidDocumentError, OcrUnavailableError
from kotonoha_api.parsing.metrics import character_error_rate, normalize_for_cer
from kotonoha_api.parsing.models import TextOrientation
from kotonoha_api.parsing.ocr import OcrResult, OcrTextBlock, TesseractOcrEngine
from kotonoha_api.parsing.pdf import (
    PdfParseOptions,
    PdfParser,
    apply_page_text_correction,
)

REPOSITORY = Path(__file__).parents[3]
FIXTURES = REPOSITORY / "fixtures"


class FixedOcrEngine:
    def __init__(self, text: str) -> None:
        self.text = text

    def recognize(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
    ) -> OcrResult:
        del dpi, orientation
        return OcrResult(
            text=self.text,
            blocks=(
                OcrTextBlock(
                    text=self.text,
                    bbox=(0, 0, image_width, image_height),
                    confidence=0.98,
                ),
            ),
            engine="fixed-test-engine",
            languages=("jpn_vert",),
            orientation=TextOrientation.VERTICAL,
            mean_confidence=0.98,
            image_sha256=hashlib.sha256(image).hexdigest(),
            image_width=image_width,
            image_height=image_height,
        )


class UnavailableOcrEngine:
    def recognize(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
    ) -> OcrResult:
        del image, image_width, image_height, dpi, orientation
        raise OcrUnavailableError("test OCR backend is unavailable")


def test_digital_pdf_pages_match_manifest_and_gold_evidence() -> None:
    primary_manifest = json.loads(
        (FIXTURES / "synthetic_kirikou/manifest.json").read_text(encoding="utf-8")
    )
    parser = PdfParser(options=PdfParseOptions(enable_ocr=False))
    for relative, expected in primary_manifest["pdf_checks"].items():
        if expected["extractable_characters"] == 0:
            continue
        result = parser.parse(FIXTURES / "synthetic_kirikou" / relative)
        assert result.page_count == expected["pages"]
        assert result.ocr_pages == ()
        assert all(
            block.locator.page_number is not None and block.locator.page_number >= 1
            for block in result.blocks
        )
        assert all(block.locator.bbox is not None for block in result.blocks)

    evidence = json.loads(
        (FIXTURES / "synthetic_kirikou/expected/gold_evidence.json").read_text(encoding="utf-8")
    )
    for item in evidence:
        if item["file"].endswith("vertical_scan.pdf"):
            continue
        result = parser.parse(FIXTURES / "synthetic_kirikou" / item["file"])
        actual = normalize_for_cer(result.text_for_page(item["page"]))
        assert normalize_for_cer(item["quote"]) in actual


def test_supplemental_pdf_evidence_stays_on_expected_one_based_page() -> None:
    parser = PdfParser(options=PdfParseOptions(enable_ocr=False))
    evidence = json.loads((FIXTURES / "expected/evidence_cases.json").read_text(encoding="utf-8"))

    for item in evidence:
        if item["expected_file"].endswith("vertical_scan.pdf"):
            continue
        result = parser.parse(FIXTURES / item["expected_file"])
        page_text = normalize_for_cer(result.text_for_page(item["expected_page"]))
        assert normalize_for_cer(item["excerpt"]) in page_text


def test_thirty_digital_pdfs_parse_sequentially() -> None:
    paths = [
        FIXTURES / "synthetic_kirikou/input/references/ref_01_boundary_space_zh.pdf",
        FIXTURES / "synthetic_kirikou/input/references/ref_02_threshold_narrative_ja.pdf",
        FIXTURES / "synthetic_kirikou/input/references/ref_04_evidence_cards_two_column.pdf",
    ]
    parser = PdfParser(options=PdfParseOptions(enable_ocr=False))

    for index in range(30):
        result = parser.parse(paths[index % len(paths)])
        assert result.page_count is not None and result.page_count >= 1
        assert result.blocks


def test_image_only_page_triggers_ocr_and_retains_provenance() -> None:
    path = FIXTURES / "synthetic_kirikou/input/original/kirikou_vertical_scan.pdf"
    hypothesis = "霧港紀事 第二章\n霧の向こうで汽笛が鳴った。"
    result = PdfParser(ocr_engine=FixedOcrEngine(hypothesis)).parse(path)

    assert result.page_count == 1
    assert result.ocr_pages == (1,)
    assert result.text_for_page(1) == hypothesis
    block = result.blocks[0]
    assert block.metadata["source"] == "ocr"
    assert block.metadata["orientation"] == "vertical"
    assert block.metadata["page_image_sha256"]
    assert block.locator.page_number == 1
    assert block.locator.bbox is not None
    assert "pdf.ocr_applied" in {issue.code for issue in result.quality.issues}


def test_default_ocr_engine_is_loaded_once_and_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = FIXTURES / "synthetic_kirikou/input/original/kirikou_vertical_scan.pdf"
    engine = FixedOcrEngine("霧港紀事")
    load_count = 0

    def load_engine() -> FixedOcrEngine:
        nonlocal load_count
        load_count += 1
        return engine

    monkeypatch.setattr("kotonoha_api.parsing.pdf.preferred_ocr_engine", load_engine)
    parser = PdfParser()

    parser.parse(path)
    parser.parse(path)

    assert load_count == 1


def test_image_only_page_reports_disabled_or_unavailable_ocr() -> None:
    path = FIXTURES / "synthetic_kirikou/input/original/kirikou_vertical_scan.pdf"
    disabled = PdfParser(options=PdfParseOptions(enable_ocr=False)).parse(path)
    assert disabled.blocks == ()
    assert [issue.code for issue in disabled.quality.issues] == ["pdf.image_only_page"]

    unavailable = PdfParser(ocr_engine=UnavailableOcrEngine()).parse(path)
    assert unavailable.blocks == ()
    assert unavailable.quality.has_errors
    assert [issue.code for issue in unavailable.quality.issues] == ["pdf.ocr_unavailable"]


def test_human_ocr_correction_reaches_zero_cer_without_changing_source_identity() -> None:
    path = FIXTURES / "synthetic_kirikou/input/original/kirikou_vertical_scan.pdf"
    truth = path.with_name("kirikou_vertical_ground_truth.txt").read_text(encoding="utf-8")
    parsed = PdfParser(ocr_engine=FixedOcrEngine("霧港紀事 誤認識")).parse(path)
    assert character_error_rate(truth, parsed.text_for_page(1)) > 0

    corrected = apply_page_text_correction(parsed, page_number=1, corrected_text=truth)

    assert character_error_rate(truth, corrected.text_for_page(1)) == 0
    assert corrected.source_sha256 == parsed.source_sha256
    assert corrected.blocks[0].metadata == {"source": "human_correction", "reviewed": True}
    assert corrected.metadata["human_corrected_pages"] == (1,)


def test_pdf_rejects_invalid_input(tmp_path: Path) -> None:
    path = tmp_path / "invalid.pdf"
    path.write_bytes(b"not a PDF")

    with pytest.raises(InvalidDocumentError, match="cannot be opened"):
        PdfParser(options=PdfParseOptions(enable_ocr=False)).parse(path)


@pytest.mark.ocr_acceptance
def test_tesseract_vertical_japanese_is_a_bounded_fallback() -> None:
    if shutil.which("tesseract") is None:
        if os.getenv("KOTONOHA_REQUIRE_TESSERACT") == "1":
            pytest.fail("Tesseract is required for the strict parsing gate")
        pytest.skip("Tesseract is not installed")
    engine = TesseractOcrEngine()
    if "jpn_vert" not in engine.available_languages():
        if os.getenv("KOTONOHA_REQUIRE_TESSERACT") == "1":
            pytest.fail("Tesseract jpn_vert is required for the strict parsing gate")
        pytest.skip("Tesseract jpn_vert model is not installed")
    path = FIXTURES / "synthetic_kirikou/input/original/kirikou_vertical_scan.pdf"
    expected = path.with_name("kirikou_vertical_ground_truth.txt").read_text(encoding="utf-8")

    result = PdfParser(
        ocr_engine=engine,
        options=PdfParseOptions(orientation=TextOrientation.VERTICAL),
    ).parse(path)

    assert result.ocr_pages == (1,)
    assert character_error_rate(expected, result.text_for_page(1)) <= 0.15
