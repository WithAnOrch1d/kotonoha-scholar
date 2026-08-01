import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pylatexenc.latex2text import LatexNodes2Text  # type: ignore[import-untyped]
from pylatexenc.latexwalker import (  # type: ignore[import-untyped]
    LatexEnvironmentNode,
    LatexMacroNode,
    LatexWalker,
    LatexWalkerParseError,
    get_default_latex_context_db,
)
from pylatexenc.macrospec import MacroSpec  # type: ignore[import-untyped]

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.domain.errors import InvalidDocumentError
from kotonoha_api.parsing.models import (
    IssueSeverity,
    ParsedBlock,
    ParseIssue,
    ParseQuality,
    ParseResult,
    SourceLocator,
    sha256_bytes,
)

SECTION_LEVELS = {
    "part": 0,
    "chapter": 0,
    "section": 1,
    "subsection": 2,
    "subsubsection": 3,
    "paragraph": 4,
    "subparagraph": 5,
}
TABLE_ENVIRONMENTS = {"tabular", "tabularx", "longtable"}
UNRESOLVED_INCLUDE_MACROS = {"input", "include", "subfile", "import", "includefrom"}


class LatexParser:
    """Parse a LaTeX source into blocks without executing TeX or resolving includes."""

    def __init__(self) -> None:
        self.converter = LatexNodes2Text(math_mode="with-delimiters")
        self.context = get_default_latex_context_db()
        self.context.add_context_category(
            "kotonoha",
            macros=[
                MacroSpec("bibliography", "{"),
                MacroSpec("bibliographystyle", "{"),
            ],
            prepend=True,
        )

    def parse(self, path: Path) -> ParseResult:
        source_bytes = path.read_bytes()
        try:
            source = source_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise InvalidDocumentError("LaTeX source must be UTF-8") from error

        try:
            nodes, _position, _length = LatexWalker(
                source,
                latex_context=self.context,
                tolerant_parsing=False,
            ).get_latex_nodes(pos=0)
        except LatexWalkerParseError as error:
            raise InvalidDocumentError(f"invalid LaTeX source: {error}") from error

        title = self._first_macro_argument(nodes, "title")
        author = self._first_macro_argument(nodes, "author")
        document = next(
            (
                node
                for node in nodes
                if isinstance(node, LatexEnvironmentNode) and node.environmentname == "document"
            ),
            None,
        )
        content_nodes = nodes if document is None else document.nodelist
        blocks: list[ParsedBlock] = []
        if title:
            title_node = self._first_macro(nodes, "title")
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.HEADING,
                    text=title,
                    locator=self._locator(
                        source,
                        title_node,
                        ordinal=len(blocks),
                        object_id="title",
                    ),
                    metadata={"level": 0, "macro": "title"},
                )
            )
        self._content_blocks(source, content_nodes, blocks)
        self._supplementary_blocks(source, content_nodes, blocks)

        issues: list[ParseIssue] = []
        include_nodes = [
            node
            for node in self._walk_nodes(nodes)
            if isinstance(node, LatexMacroNode) and node.macroname in UNRESOLVED_INCLUDE_MACROS
        ]
        for node in include_nodes:
            issues.append(
                ParseIssue(
                    code="latex.include_not_resolved",
                    severity=IssueSeverity.WARNING,
                    message=f"LaTeX \\{node.macroname} is recorded but not resolved in the PoC",
                    locator=self._locator(
                        source,
                        node,
                        ordinal=len(blocks),
                        object_id=f"macro:{node.macroname}",
                    ),
                )
            )
        if document is None:
            issues.append(
                ParseIssue(
                    code="latex.document_environment_missing",
                    severity=IssueSeverity.WARNING,
                    message=(
                        "LaTeX source has no document environment; all top-level nodes were parsed"
                    ),
                )
            )

        metadata: dict[str, object] = {
            "title": title,
            "author": author,
            "object_counts": {
                "headings": sum(block.kind is BlockKind.HEADING for block in blocks),
                "tables": sum(block.kind is BlockKind.TABLE for block in blocks),
                "footnotes": sum(block.kind is BlockKind.FOOTNOTE for block in blocks),
                "citations": sum(block.kind is BlockKind.FIELD for block in blocks),
            },
        }
        return ParseResult(
            source_path=path,
            source_format=DocumentFormat.LATEX,
            source_sha256=sha256_bytes(source_bytes),
            blocks=tuple(blocks),
            metadata=metadata,
            quality=ParseQuality(
                issues=tuple(issues),
                cross_checks={"pylatexenc_nodes": len(list(self._walk_nodes(nodes)))},
            ),
        )

    def _content_blocks(self, source: str, nodes: list[Any], blocks: list[ParsedBlock]) -> None:
        pending: list[Any] = []
        skip_next_group = False

        def flush() -> None:
            if not pending:
                return
            text = self._nodes_text(pending)
            if text:
                blocks.append(
                    ParsedBlock.create(
                        kind=BlockKind.PARAGRAPH,
                        text=text,
                        locator=self._range_locator(
                            source,
                            pending,
                            ordinal=len(blocks),
                            object_id=f"paragraph:{len(blocks) + 1}",
                        ),
                    )
                )
            pending.clear()

        for node in nodes:
            if skip_next_group and type(node).__name__ == "LatexGroupNode":
                skip_next_group = False
                continue
            skip_next_group = False
            if isinstance(node, LatexMacroNode) and node.macroname in SECTION_LEVELS:
                flush()
                heading = self._macro_argument_text(node)
                if heading:
                    blocks.append(
                        ParsedBlock.create(
                            kind=BlockKind.HEADING,
                            text=heading,
                            locator=self._locator(
                                source,
                                node,
                                ordinal=len(blocks),
                                object_id=f"section:{node.macroname}",
                            ),
                            metadata={
                                "level": SECTION_LEVELS[node.macroname],
                                "macro": node.macroname,
                            },
                        )
                    )
            elif isinstance(node, LatexEnvironmentNode) and node.environmentname == "abstract":
                flush()
                text = self._nodes_text(node.nodelist)
                if text:
                    blocks.append(
                        ParsedBlock.create(
                            kind=BlockKind.PARAGRAPH,
                            text=text,
                            locator=self._locator(
                                source,
                                node,
                                ordinal=len(blocks),
                                object_id="environment:abstract",
                            ),
                            metadata={"environment": "abstract"},
                        )
                    )
            elif (
                isinstance(node, LatexEnvironmentNode)
                and node.environmentname in TABLE_ENVIRONMENTS
            ):
                flush()
                rows = self._table_rows(source[node.pos : node.pos + node.len])
                blocks.append(
                    ParsedBlock.create(
                        kind=BlockKind.TABLE,
                        text="\n".join("\t".join(row) for row in rows),
                        locator=self._locator(
                            source,
                            node,
                            ordinal=len(blocks),
                            object_id=f"environment:{node.environmentname}",
                        ),
                        metadata={
                            "environment": node.environmentname,
                            "rows": tuple(tuple(row) for row in rows),
                        },
                    )
                )
            elif isinstance(node, LatexEnvironmentNode) and node.environmentname in {
                "table",
                "center",
            }:
                flush()
                self._content_blocks(source, node.nodelist, blocks)
            elif isinstance(node, LatexMacroNode) and node.macroname in {
                "maketitle",
                "bibliography",
                "bibliographystyle",
            }:
                flush()
                skip_next_group = node.macroname == "bibliographystyle" and not getattr(
                    getattr(node, "nodeargd", None), "argnlist", ()
                )
            else:
                pending.append(node)
        flush()

    def _supplementary_blocks(
        self, source: str, nodes: list[Any], blocks: list[ParsedBlock]
    ) -> None:
        footnote_index = 0
        citation_index = 0
        for node in self._walk_nodes(nodes):
            if not isinstance(node, LatexMacroNode):
                continue
            if node.macroname == "footnote":
                text = self._macro_argument_text(node)
                if text:
                    footnote_index += 1
                    blocks.append(
                        ParsedBlock.create(
                            kind=BlockKind.FOOTNOTE,
                            text=text,
                            locator=self._locator(
                                source,
                                node,
                                ordinal=len(blocks),
                                object_id=f"footnote:{footnote_index}",
                            ),
                        )
                    )
            elif node.macroname in {"cite", "citep", "citet", "autocite", "parencite"}:
                keys = self._macro_argument_text(node)
                if keys:
                    citation_index += 1
                    blocks.append(
                        ParsedBlock.create(
                            kind=BlockKind.FIELD,
                            text=keys,
                            locator=self._locator(
                                source,
                                node,
                                ordinal=len(blocks),
                                object_id=f"citation:{citation_index}",
                            ),
                            metadata={"instruction": node.macroname, "keys": keys},
                        )
                    )

    def _table_rows(self, raw_environment: str) -> list[list[str]]:
        begin_end_removed = re.sub(
            r"\\begin\{(?:tabularx?|longtable)\}(?:\[[^]]*\])?(?:\{[^}]*\})?",
            "",
            raw_environment,
            count=1,
        )
        begin_end_removed = re.sub(r"\\end\{(?:tabularx?|longtable)\}\s*$", "", begin_end_removed)
        begin_end_removed = re.sub(
            r"\\(?:toprule|midrule|bottomrule|hline|centering)\b", "", begin_end_removed
        )
        rows: list[list[str]] = []
        for raw_row in re.split(r"\\\\(?:\[[^]]*\])?", begin_end_removed):
            cells = [self._latex_fragment_text(cell) for cell in raw_row.split("&")]
            if any(cells):
                rows.append(cells)
        return rows

    def _latex_fragment_text(self, source: str) -> str:
        try:
            nodes, _position, _length = LatexWalker(
                source,
                latex_context=self.context,
                tolerant_parsing=False,
            ).get_latex_nodes(pos=0)
        except LatexWalkerParseError:
            return source.strip()
        return self._nodes_text(nodes)

    def _first_macro(self, nodes: Iterable[Any], name: str) -> Any | None:
        return next(
            (
                node
                for node in self._walk_nodes(nodes)
                if isinstance(node, LatexMacroNode) and node.macroname == name
            ),
            None,
        )

    def _first_macro_argument(self, nodes: Iterable[Any], name: str) -> str | None:
        node = self._first_macro(nodes, name)
        if node is None:
            return None
        return self._macro_argument_text(node) or None

    def _macro_argument_text(self, node: Any) -> str:
        arguments = getattr(getattr(node, "nodeargd", None), "argnlist", ())
        for argument in reversed(arguments):
            if argument is not None:
                return self._nodes_text(getattr(argument, "nodelist", [argument]))
        return ""

    def _nodes_text(self, nodes: Iterable[Any]) -> str:
        text = self.converter.nodelist_to_text(list(nodes)).strip()
        return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text))

    def _walk_nodes(self, nodes: Iterable[Any]) -> Iterable[Any]:
        for node in nodes:
            yield node
            children = getattr(node, "nodelist", None)
            if children:
                yield from self._walk_nodes(children)
            arguments = getattr(getattr(node, "nodeargd", None), "argnlist", ())
            for argument in arguments:
                argument_nodes = getattr(argument, "nodelist", None)
                if argument_nodes:
                    yield from self._walk_nodes(argument_nodes)

    def _range_locator(
        self,
        source: str,
        nodes: list[Any],
        *,
        ordinal: int,
        object_id: str,
    ) -> SourceLocator:
        start = nodes[0].pos
        end = nodes[-1].pos + nodes[-1].len
        return SourceLocator(
            part="source.tex",
            ordinal=ordinal,
            source_line=source.count("\n", 0, start) + 1,
            source_start=start,
            source_end=end,
            object_id=object_id,
        )

    def _locator(
        self,
        source: str,
        node: Any | None,
        *,
        ordinal: int,
        object_id: str,
    ) -> SourceLocator:
        if node is None:
            return SourceLocator(part="source.tex", ordinal=ordinal, object_id=object_id)
        return SourceLocator(
            part="source.tex",
            ordinal=ordinal,
            source_line=source.count("\n", 0, node.pos) + 1,
            source_start=node.pos,
            source_end=node.pos + node.len,
            object_id=object_id,
        )
