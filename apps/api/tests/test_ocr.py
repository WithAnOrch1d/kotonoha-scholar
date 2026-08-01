import subprocess
from pathlib import Path
from typing import Any

import pytest

from kotonoha_api.domain.errors import OcrUnavailableError
from kotonoha_api.parsing.models import TextOrientation
from kotonoha_api.parsing.ocr import (
    PaddleOcrEngine,
    TesseractOcrEngine,
    preferred_ocr_engine,
)


class FixedPaddlePipeline:
    def predict(self, input: str, **kwargs: object) -> list[dict[str, Any]]:
        assert Path(input).is_file()
        assert kwargs["use_doc_unwarping"] is False
        assert kwargs["use_textline_orientation"] is False
        return [
            {
                "res": {
                    "rec_texts": ["左列", "标题", "右列"],
                    "rec_scores": [0.91, 0.99, 0.98],
                    "rec_polys": [
                        [[10, 5], [20, 5], [20, 100], [10, 100]],
                        [[90, 5], [100, 5], [100, 80], [90, 80]],
                        [[50, 5], [60, 5], [60, 100], [50, 100]],
                    ],
                }
            }
        ]


def test_default_ocr_engine_is_tesseract_even_when_optional_packages_exist() -> None:
    assert isinstance(preferred_ocr_engine(), TesseractOcrEngine)


def test_tesseract_requires_local_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kotonoha_api.parsing.ocr.shutil.which", lambda _name: None)

    with pytest.raises(OcrUnavailableError, match="not installed"):
        TesseractOcrEngine().available_languages()


def test_tesseract_auto_mode_selects_higher_confidence_orientation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kotonoha_api.parsing.ocr.shutil.which", lambda _name: "/bin/tesseract")

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str | bytes]:
        if "--list-langs" in command:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="List of available languages in x (3):\njpn\njpn_vert\neng\n",
                stderr="",
            )
        language = command[command.index("-l") + 1]
        confidence = "97" if language.startswith("jpn_vert") else "45"
        output = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            f"5\t1\t1\t1\t1\t1\t10\t20\t30\t40\t{confidence}\t霧港\n"
        ).encode()
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr=b"")

    monkeypatch.setattr("kotonoha_api.parsing.ocr.subprocess.run", fake_run)

    result = TesseractOcrEngine().recognize(
        b"png",
        image_width=100,
        image_height=200,
        dpi=300,
        orientation=TextOrientation.UNKNOWN,
    )

    assert result.orientation is TextOrientation.VERTICAL
    assert result.mean_confidence == pytest.approx(0.97)
    assert result.text == "霧港"


def test_paddle_ocr_detects_vertical_layout_and_reads_right_to_left() -> None:
    engine = PaddleOcrEngine(pipeline_factory=FixedPaddlePipeline)

    result = engine.recognize(
        b"png",
        image_width=120,
        image_height=200,
        dpi=300,
        orientation=TextOrientation.UNKNOWN,
    )

    assert result.orientation is TextOrientation.VERTICAL
    assert result.text == "标题\n右列\n左列"
    assert result.mean_confidence == pytest.approx(0.96)
    assert [block.bbox for block in result.blocks] == [
        (90, 5, 100, 80),
        (50, 5, 60, 100),
        (10, 5, 20, 100),
    ]
