from dataclasses import dataclass, replace
from pathlib import Path

import pymupdf  # type: ignore[import-untyped]

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.domain.errors import InvalidDocumentError, OcrUnavailableError
from kotonoha_api.parsing.models import (
    IssueSeverity,
    ParsedBlock,
    ParseIssue,
    ParseQuality,
    ParseResult,
    SourceLocator,
    TextOrientation,
    sha256_bytes,
)
from kotonoha_api.parsing.ocr import OcrEngine, OcrResult, preferred_ocr_engine

type PdfTextBlock = tuple[float, float, float, float, str, int, int]


@dataclass(frozen=True, slots=True)
class PdfParseOptions:
    enable_ocr: bool = True
    minimum_text_characters: int = 20
    ocr_dpi: int = 300
    orientation: TextOrientation = TextOrientation.UNKNOWN

    def __post_init__(self) -> None:
        if self.minimum_text_characters < 0:
            raise ValueError("minimum text characters must be nonnegative")
        if self.ocr_dpi < 72:
            raise ValueError("OCR resolution must be at least 72 DPI")


class PdfParser:
    def __init__(
        self,
        *,
        ocr_engine: OcrEngine | None = None,
        options: PdfParseOptions | None = None,
    ) -> None:
        self._ocr_engine = ocr_engine
        self.options = PdfParseOptions() if options is None else options

    def parse(self, path: Path) -> ParseResult:
        source = path.read_bytes()
        source_sha256 = sha256_bytes(source)
        try:
            document = pymupdf.open(stream=source, filetype="pdf")
        except Exception as error:
            raise InvalidDocumentError("PDF cannot be opened") from error

        with document:
            if document.needs_pass:
                raise InvalidDocumentError("encrypted PDF files require a password")
            if document.page_count < 1:
                raise InvalidDocumentError("PDF contains no pages")

            blocks: list[ParsedBlock] = []
            issues: list[ParseIssue] = []
            ocr_pages: list[int] = []
            page_character_counts: dict[int, int] = {}
            for page_index in range(document.page_count):
                page = document.load_page(page_index)
                page_number = page_index + 1
                page_blocks = self._text_layer_blocks(page, page_number, len(blocks))
                character_count = sum(
                    1
                    for block in page_blocks
                    for character in block.text
                    if not character.isspace()
                )
                page_character_counts[page_number] = character_count
                if character_count >= self.options.minimum_text_characters:
                    blocks.extend(page_blocks)
                    continue

                if not self.options.enable_ocr:
                    blocks.extend(page_blocks)
                    issues.append(
                        ParseIssue(
                            code="pdf.image_only_page",
                            severity=IssueSeverity.WARNING,
                            message=(
                                f"page {page_number} has no usable text layer and OCR is disabled"
                            ),
                            locator=SourceLocator(
                                part=f"page:{page_number}",
                                ordinal=len(blocks),
                                page_number=page_number,
                            ),
                        )
                    )
                    continue

                try:
                    ocr_result = self._ocr_page(page)
                except OcrUnavailableError as error:
                    blocks.extend(page_blocks)
                    issues.append(
                        ParseIssue(
                            code="pdf.ocr_unavailable",
                            severity=IssueSeverity.ERROR,
                            message=str(error),
                            locator=SourceLocator(
                                part=f"page:{page_number}",
                                ordinal=len(blocks),
                                page_number=page_number,
                            ),
                        )
                    )
                    continue

                ocr_pages.append(page_number)
                ocr_blocks = self._ocr_blocks(
                    result=ocr_result,
                    page_number=page_number,
                    page_width=float(page.rect.width),
                    page_height=float(page.rect.height),
                    start_ordinal=len(blocks),
                )
                blocks.extend(ocr_blocks)
                issues.append(
                    ParseIssue(
                        code="pdf.ocr_applied",
                        severity=IssueSeverity.INFO,
                        message=(
                            f"page {page_number} used {ocr_result.engine} OCR "
                            f"({ocr_result.orientation.value})"
                        ),
                        locator=SourceLocator(
                            part=f"page:{page_number}",
                            ordinal=(ocr_blocks[0].locator.ordinal if ocr_blocks else len(blocks)),
                            page_number=page_number,
                        ),
                    )
                )
                if ocr_result.mean_confidence is None or ocr_result.mean_confidence < 0.75:
                    issues.append(
                        ParseIssue(
                            code="pdf.ocr_review_required",
                            severity=IssueSeverity.WARNING,
                            message=f"page {page_number} OCR requires human review",
                            locator=SourceLocator(
                                part=f"page:{page_number}",
                                ordinal=ocr_blocks[0].locator.ordinal
                                if ocr_blocks
                                else len(blocks),
                                page_number=page_number,
                            ),
                        )
                    )

            metadata = {key: value for key, value in document.metadata.items() if value}
            metadata["page_character_counts"] = page_character_counts
            return ParseResult(
                source_path=path,
                source_format=DocumentFormat.PDF,
                source_sha256=source_sha256,
                blocks=tuple(blocks),
                page_count=document.page_count,
                ocr_pages=tuple(ocr_pages),
                metadata=metadata,
                quality=ParseQuality(
                    issues=tuple(issues),
                    cross_checks={"pymupdf_page_count": document.page_count},
                ),
            )

    def _text_layer_blocks(
        self, page: pymupdf.Page, page_number: int, start_ordinal: int
    ) -> list[ParsedBlock]:
        blocks: list[ParsedBlock] = []
        raw_blocks: list[PdfTextBlock] = [
            raw
            for raw in page.get_text("blocks", sort=False)
            if raw[6] == 0 and str(raw[4]).strip()
        ]
        for raw in self._reading_order(raw_blocks, page_width=float(page.rect.width)):
            x0, y0, x1, y1, text, block_number, _block_type = raw
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.PARAGRAPH,
                    text=str(text).strip(),
                    locator=SourceLocator(
                        part=f"page:{page_number}",
                        ordinal=start_ordinal + len(blocks),
                        page_number=page_number,
                        bbox=(float(x0), float(y0), float(x1), float(y1)),
                        object_id=f"text-block:{block_number}",
                    ),
                    metadata={"source": "text_layer"},
                )
            )
        return blocks

    @staticmethod
    def _reading_order(raw_blocks: list[PdfTextBlock], *, page_width: float) -> list[PdfTextBlock]:
        """Keep single-column order and read detected two-column regions left then right."""
        midpoint = page_width / 2
        left = [raw for raw in raw_blocks if float(raw[2]) < midpoint]
        right = [raw for raw in raw_blocks if float(raw[0]) > midpoint]
        if len(left) < 2 or len(right) < 2:
            return sorted(raw_blocks, key=lambda raw: (float(raw[1]), float(raw[0])))

        spanning = [raw for raw in raw_blocks if raw not in left and raw not in right]
        first_column_top = min(float(raw[1]) for raw in (*left, *right))
        headers = [raw for raw in spanning if float(raw[1]) <= first_column_top]
        trailing = [raw for raw in spanning if raw not in headers]

        def sort_key(raw: PdfTextBlock) -> tuple[float, float]:
            return raw[1], raw[0]

        return [
            *sorted(headers, key=sort_key),
            *sorted(left, key=sort_key),
            *sorted(right, key=sort_key),
            *sorted(trailing, key=sort_key),
        ]

    def _ocr_page(self, page: pymupdf.Page) -> OcrResult:
        scale = self.options.ocr_dpi / 72
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        image = pixmap.tobytes("png")
        if self._ocr_engine is None:
            self._ocr_engine = preferred_ocr_engine()
        engine = self._ocr_engine
        return engine.recognize(
            image,
            image_width=pixmap.width,
            image_height=pixmap.height,
            dpi=self.options.ocr_dpi,
            orientation=self.options.orientation,
        )

    def _ocr_blocks(
        self,
        *,
        result: OcrResult,
        page_number: int,
        page_width: float,
        page_height: float,
        start_ordinal: int,
    ) -> list[ParsedBlock]:
        if not result.blocks and result.text:
            return [
                ParsedBlock.create(
                    kind=BlockKind.PARAGRAPH,
                    text=result.text,
                    locator=SourceLocator(
                        part=f"page:{page_number}",
                        ordinal=start_ordinal,
                        page_number=page_number,
                        bbox=(0.0, 0.0, page_width, page_height),
                        object_id="ocr:page",
                    ),
                    metadata=self._ocr_metadata(result, None),
                )
            ]

        blocks: list[ParsedBlock] = []
        x_scale = page_width / result.image_width
        y_scale = page_height / result.image_height
        for index, raw in enumerate(result.blocks):
            x0, y0, x1, y1 = raw.bbox
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.PARAGRAPH,
                    text=raw.text,
                    locator=SourceLocator(
                        part=f"page:{page_number}",
                        ordinal=start_ordinal + index,
                        page_number=page_number,
                        bbox=(x0 * x_scale, y0 * y_scale, x1 * x_scale, y1 * y_scale),
                        object_id=f"ocr-line:{index + 1}",
                    ),
                    metadata=self._ocr_metadata(result, raw.confidence),
                )
            )
        return blocks

    @staticmethod
    def _ocr_metadata(result: OcrResult, confidence: float | None) -> dict[str, object]:
        return {
            "source": "ocr",
            "engine": result.engine,
            "languages": result.languages,
            "orientation": result.orientation.value,
            "confidence": confidence,
            "page_mean_confidence": result.mean_confidence,
            "page_image_sha256": result.image_sha256,
        }


def apply_page_text_correction(
    result: ParseResult, *, page_number: int, corrected_text: str
) -> ParseResult:
    if result.source_format is not DocumentFormat.PDF:
        raise ValueError("page corrections can only be applied to parsed PDF documents")
    if result.page_count is None or not 1 <= page_number <= result.page_count:
        raise ValueError("page number is outside the parsed PDF")
    if not corrected_text.strip():
        raise ValueError("corrected page text cannot be empty")

    retained = [block for block in result.blocks if block.locator.page_number != page_number]
    insertion_ordinal = min(
        (
            block.locator.ordinal
            for block in result.blocks
            if block.locator.page_number == page_number
        ),
        default=len(result.blocks),
    )
    corrected = ParsedBlock.create(
        kind=BlockKind.PARAGRAPH,
        text=corrected_text,
        locator=SourceLocator(
            part=f"page:{page_number}",
            ordinal=insertion_ordinal,
            page_number=page_number,
            object_id="human-correction",
        ),
        metadata={"source": "human_correction", "reviewed": True},
    )
    retained.append(corrected)
    retained.sort(
        key=lambda block: (
            block.locator.page_number or 0,
            block.locator.ordinal,
            block.locator.object_id or "",
        )
    )
    correction_issue = ParseIssue(
        code="pdf.ocr_human_corrected",
        severity=IssueSeverity.INFO,
        message=f"page {page_number} text was replaced by a human-reviewed correction",
        locator=corrected.locator,
    )
    metadata = dict(result.metadata)
    raw_corrected_pages = metadata.get("human_corrected_pages", ())
    corrected_pages: set[int] = set()
    if isinstance(raw_corrected_pages, list | tuple | set):
        corrected_pages.update(
            int(page) for page in raw_corrected_pages if isinstance(page, int | str)
        )
    corrected_pages.add(page_number)
    metadata["human_corrected_pages"] = tuple(sorted(corrected_pages))
    return replace(
        result,
        blocks=tuple(retained),
        metadata=metadata,
        quality=ParseQuality(
            issues=(*result.quality.issues, correction_issue),
            cross_checks=result.quality.cross_checks,
        ),
    )
