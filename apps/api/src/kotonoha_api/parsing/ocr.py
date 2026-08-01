import csv
import importlib
import importlib.util
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Protocol

from kotonoha_api.domain.errors import OcrUnavailableError, ParsingError
from kotonoha_api.parsing.models import TextOrientation, sha256_bytes


@dataclass(frozen=True, slots=True)
class OcrTextBlock:
    text: str
    bbox: tuple[int, int, int, int]
    confidence: float | None


@dataclass(frozen=True, slots=True)
class OcrResult:
    text: str
    blocks: tuple[OcrTextBlock, ...]
    engine: str
    languages: tuple[str, ...]
    orientation: TextOrientation
    mean_confidence: float | None
    image_sha256: str
    image_width: int
    image_height: int


class OcrEngine(Protocol):
    def recognize(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
    ) -> OcrResult: ...


class PaddlePipeline(Protocol):
    def predict(self, input: str, **kwargs: object) -> Iterable[object]: ...


class PaddleOcrEngine:
    """Resource-bounded PaddleOCR adapter with Japanese vertical reading order."""

    detection_model = "PP-OCRv5_mobile_det"
    recognition_model = "PP-OCRv5_mobile_rec"

    def __init__(
        self,
        *,
        model_cache: Path | None = None,
        pipeline_factory: Callable[[], PaddlePipeline] | None = None,
    ) -> None:
        self.model_cache = model_cache
        self.pipeline_factory = pipeline_factory
        self._pipeline: PaddlePipeline | None = None
        self._load_lock = threading.Lock()

    def prepare(self) -> None:
        self._get_pipeline()

    def recognize(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
    ) -> OcrResult:
        del dpi
        pipeline = self._get_pipeline()
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temporary:
                temporary.write(image)
                temporary_path = Path(temporary.name)
            raw_results = list(
                pipeline.predict(
                    str(temporary_path),
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                )
            )
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        entries: list[tuple[str, float | None, tuple[int, int, int, int]]] = []
        for raw_result in raw_results:
            payload = getattr(raw_result, "json", raw_result)
            if not isinstance(payload, dict):
                continue
            result = payload.get("res", payload)
            if not isinstance(result, dict):
                continue
            texts = result.get("rec_texts", ())
            scores = result.get("rec_scores", ())
            polygons = result.get("rec_polys", ())
            if not isinstance(texts, list) or not isinstance(polygons, list):
                continue
            for index, text in enumerate(texts):
                if not isinstance(text, str) or not text.strip() or index >= len(polygons):
                    continue
                bbox = self._polygon_bbox(polygons[index])
                if bbox is None:
                    continue
                score: float | None = None
                if isinstance(scores, list) and index < len(scores):
                    raw_score = scores[index]
                    if isinstance(raw_score, int | float):
                        score = float(raw_score)
                entries.append((text.strip(), score, bbox))

        detected_orientation = self._detect_orientation(entries, requested=orientation)
        if detected_orientation is TextOrientation.VERTICAL:
            entries.sort(key=lambda entry: (-entry[2][0], entry[2][1]))
        else:
            entries.sort(key=lambda entry: (entry[2][1], entry[2][0]))
        blocks = tuple(
            OcrTextBlock(text=text, confidence=confidence, bbox=bbox)
            for text, confidence, bbox in entries
        )
        confidences = [confidence for _, confidence, _ in entries if confidence is not None]
        return OcrResult(
            text="\n".join(block.text for block in blocks),
            blocks=blocks,
            engine="paddleocr-ppocrv5-mobile",
            languages=("zh", "ja", "en"),
            orientation=detected_orientation,
            mean_confidence=sum(confidences) / len(confidences) if confidences else None,
            image_sha256=sha256_bytes(image),
            image_width=image_width,
            image_height=image_height,
        )

    def _get_pipeline(self) -> PaddlePipeline:
        if self._pipeline is not None:
            return self._pipeline
        with self._load_lock:
            if self._pipeline is None:
                self._pipeline = (
                    self.pipeline_factory()
                    if self.pipeline_factory is not None
                    else self._create_pipeline()
                )
        return self._pipeline

    def _create_pipeline(self) -> PaddlePipeline:
        if (
            importlib.util.find_spec("paddleocr") is None
            or importlib.util.find_spec("paddle") is None
        ):
            raise OcrUnavailableError(
                "PaddleOCR is not installed; run `make setup-ocr` for local CJK OCR"
            )
        if self.model_cache is not None:
            self.model_cache.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(self.model_cache.resolve()))
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            os.environ.setdefault(variable, "1")
        try:
            module = importlib.import_module("paddleocr")
            paddle_ocr = module.PaddleOCR
            return paddle_ocr(
                text_detection_model_name=self.detection_model,
                text_recognition_model_name=self.recognition_model,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                text_recognition_batch_size=1,
                cpu_threads=1,
                enable_mkldnn=False,
                device="cpu",
            )
        except Exception as error:  # Paddle wraps model and runtime failures inconsistently.
            raise OcrUnavailableError(f"PaddleOCR could not be initialized: {error}") from error

    @staticmethod
    def _polygon_bbox(polygon: object) -> tuple[int, int, int, int] | None:
        if not isinstance(polygon, list | tuple):
            return None
        points = [
            point
            for point in polygon
            if isinstance(point, list | tuple)
            and len(point) >= 2
            and isinstance(point[0], int | float)
            and isinstance(point[1], int | float)
        ]
        if not points:
            return None
        return (
            int(min(point[0] for point in points)),
            int(min(point[1] for point in points)),
            int(max(point[0] for point in points)),
            int(max(point[1] for point in points)),
        )

    @staticmethod
    def _detect_orientation(
        entries: list[tuple[str, float | None, tuple[int, int, int, int]]],
        *,
        requested: TextOrientation,
    ) -> TextOrientation:
        if requested is not TextOrientation.UNKNOWN:
            return requested
        vertical = sum(
            bbox[3] - bbox[1] > (bbox[2] - bbox[0]) * 2 for _text, _score, bbox in entries
        )
        return (
            TextOrientation.VERTICAL
            if entries and vertical >= len(entries) / 2
            else TextOrientation.HORIZONTAL
        )


def preferred_ocr_engine() -> OcrEngine:
    return TesseractOcrEngine()


class TesseractOcrEngine:
    """Local Tesseract adapter; automatic mode compares horizontal and vertical passes."""

    def __init__(self, executable: str = "tesseract") -> None:
        self.executable = executable

    def available_languages(self) -> tuple[str, ...]:
        if shutil.which(self.executable) is None:
            raise OcrUnavailableError(
                "Tesseract is not installed; install tesseract-ocr and Japanese language data"
            )
        completed = subprocess.run(
            [self.executable, "--list-langs"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0:
            raise OcrUnavailableError(completed.stderr.strip() or "Tesseract is unavailable")
        return tuple(
            line.strip()
            for line in completed.stdout.splitlines()
            if line.strip() and not line.startswith("List of available languages")
        )

    def recognize(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
    ) -> OcrResult:
        available = set(self.available_languages())
        candidates: list[tuple[TextOrientation, tuple[str, ...], int]] = []
        horizontal = tuple(
            language for language in ("jpn", "chi_sim", "eng") if language in available
        )
        vertical = tuple(language for language in ("jpn_vert", "jpn") if language in available)
        if orientation in {TextOrientation.UNKNOWN, TextOrientation.VERTICAL} and vertical:
            candidates.append((TextOrientation.VERTICAL, vertical, 5))
        if orientation in {TextOrientation.UNKNOWN, TextOrientation.HORIZONTAL} and horizontal:
            candidates.append((TextOrientation.HORIZONTAL, horizontal, 6))
        if not candidates:
            requested = (
                "vertical Japanese" if orientation is TextOrientation.VERTICAL else "Japanese"
            )
            raise OcrUnavailableError(f"Tesseract has no {requested} language model")

        results = [
            self._recognize_once(
                image,
                image_width=image_width,
                image_height=image_height,
                dpi=dpi,
                orientation=candidate_orientation,
                languages=languages,
                page_segmentation_mode=page_segmentation_mode,
            )
            for candidate_orientation, languages, page_segmentation_mode in candidates
        ]
        return max(
            results,
            key=lambda result: (
                -1.0 if result.mean_confidence is None else result.mean_confidence,
                len(result.text),
            ),
        )

    def _recognize_once(
        self,
        image: bytes,
        *,
        image_width: int,
        image_height: int,
        dpi: int,
        orientation: TextOrientation,
        languages: tuple[str, ...],
        page_segmentation_mode: int,
    ) -> OcrResult:
        completed = subprocess.run(
            [
                self.executable,
                "stdin",
                "stdout",
                "--dpi",
                str(dpi),
                "--psm",
                str(page_segmentation_mode),
                "-l",
                "+".join(languages),
                "tsv",
            ],
            input=image,
            check=False,
            capture_output=True,
            timeout=180,
        )
        if completed.returncode != 0:
            message = completed.stderr.decode("utf-8", errors="replace").strip()
            raise ParsingError(message or "Tesseract OCR failed")

        rows = csv.DictReader(
            StringIO(completed.stdout.decode("utf-8", errors="replace")),
            delimiter="\t",
        )
        lines: dict[
            tuple[str, str, str, str],
            list[tuple[str, float | None, tuple[int, int, int, int]]],
        ] = {}
        for row in rows:
            text = (row.get("text") or "").strip()
            if not text:
                continue
            try:
                confidence_value = float(row.get("conf", "-1"))
                confidence = confidence_value / 100 if confidence_value >= 0 else None
                left = int(row.get("left", "0"))
                top = int(row.get("top", "0"))
                width = int(row.get("width", "0"))
                height = int(row.get("height", "0"))
            except ValueError:
                continue
            key_values = [
                str(row.get(name, "0")) for name in ("page_num", "block_num", "par_num", "line_num")
            ]
            key = (key_values[0], key_values[1], key_values[2], key_values[3])
            lines.setdefault(key, []).append(
                (text, confidence, (left, top, left + width, top + height))
            )

        blocks: list[OcrTextBlock] = []
        confidence_values: list[float] = []
        for words in lines.values():
            line_text = self._join_words([word[0] for word in words])
            confidences = [word[1] for word in words if word[1] is not None]
            confidence = sum(confidences) / len(confidences) if confidences else None
            if confidence is not None:
                confidence_values.extend(confidences)
            blocks.append(
                OcrTextBlock(
                    text=line_text,
                    bbox=(
                        min(word[2][0] for word in words),
                        min(word[2][1] for word in words),
                        max(word[2][2] for word in words),
                        max(word[2][3] for word in words),
                    ),
                    confidence=confidence,
                )
            )
        mean_confidence = (
            sum(confidence_values) / len(confidence_values) if confidence_values else None
        )
        return OcrResult(
            text="\n".join(block.text for block in blocks),
            blocks=tuple(blocks),
            engine="tesseract",
            languages=languages,
            orientation=orientation,
            mean_confidence=mean_confidence,
            image_sha256=sha256_bytes(image),
            image_width=image_width,
            image_height=image_height,
        )

    @staticmethod
    def _join_words(words: list[str]) -> str:
        result = ""
        for word in words:
            if (
                result
                and result[-1].isascii()
                and result[-1].isalnum()
                and word[0].isascii()
                and word[0].isalnum()
            ):
                result += " "
            result += word
        return result
