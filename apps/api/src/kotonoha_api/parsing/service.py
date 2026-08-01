from pathlib import Path
from typing import Protocol

from kotonoha_api.domain.enums import DocumentFormat
from kotonoha_api.domain.errors import UnsupportedFormatError
from kotonoha_api.parsing.docx import DocxParser
from kotonoha_api.parsing.latex import LatexParser
from kotonoha_api.parsing.models import ParseResult
from kotonoha_api.parsing.pdf import PdfParser
from kotonoha_api.parsing.text import TextParser


class DocumentParser(Protocol):
    def parse(self, path: Path) -> ParseResult: ...


class ParsingService:
    def __init__(
        self,
        *,
        docx_parser: DocumentParser | None = None,
        pdf_parser: DocumentParser | None = None,
        latex_parser: DocumentParser | None = None,
        text_parser: DocumentParser | None = None,
    ) -> None:
        resolved_latex_parser = latex_parser or LatexParser()
        resolved_text_parser = text_parser or TextParser()
        self.parsers: dict[str, DocumentParser] = {
            ".docx": docx_parser or DocxParser(),
            ".pdf": pdf_parser or PdfParser(),
            ".tex": resolved_latex_parser,
            ".latex": resolved_latex_parser,
            ".ltx": resolved_latex_parser,
            ".txt": resolved_text_parser,
            ".md": resolved_text_parser,
        }
        self.format_parsers: dict[DocumentFormat, DocumentParser] = {
            DocumentFormat.DOCX: self.parsers[".docx"],
            DocumentFormat.PDF: self.parsers[".pdf"],
            DocumentFormat.LATEX: self.parsers[".tex"],
            DocumentFormat.TEXT: self.parsers[".txt"],
        }

    def parse(self, path: Path) -> ParseResult:
        parser = self.parsers.get(path.suffix.lower())
        if parser is None:
            raise UnsupportedFormatError(f"unsupported document format: {path.suffix or '<none>'}")
        return parser.parse(path)

    def parse_format(self, path: Path, document_format: DocumentFormat) -> ParseResult:
        parser = self.format_parsers.get(document_format)
        if parser is None:
            raise UnsupportedFormatError(f"unsupported document format: {document_format.value}")
        return parser.parse(path)
