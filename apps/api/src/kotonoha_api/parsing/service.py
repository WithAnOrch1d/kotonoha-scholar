from pathlib import Path
from typing import Protocol

from kotonoha_api.domain.errors import UnsupportedFormatError
from kotonoha_api.parsing.docx import DocxParser
from kotonoha_api.parsing.latex import LatexParser
from kotonoha_api.parsing.models import ParseResult
from kotonoha_api.parsing.pdf import PdfParser


class DocumentParser(Protocol):
    def parse(self, path: Path) -> ParseResult: ...


class ParsingService:
    def __init__(
        self,
        *,
        docx_parser: DocumentParser | None = None,
        pdf_parser: DocumentParser | None = None,
        latex_parser: DocumentParser | None = None,
    ) -> None:
        self.parsers: dict[str, DocumentParser] = {
            ".docx": docx_parser or DocxParser(),
            ".pdf": pdf_parser or PdfParser(),
            ".tex": latex_parser or LatexParser(),
            ".ltx": latex_parser or LatexParser(),
        }

    def parse(self, path: Path) -> ParseResult:
        parser = self.parsers.get(path.suffix.lower())
        if parser is None:
            raise UnsupportedFormatError(f"unsupported document format: {path.suffix or '<none>'}")
        return parser.parse(path)
