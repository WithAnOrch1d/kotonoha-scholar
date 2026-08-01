from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from docx import Document  # type: ignore[import-untyped]
from lxml import etree  # type: ignore[import-untyped]

from kotonoha_api.domain.enums import BlockKind, DocumentFormat
from kotonoha_api.domain.errors import InvalidDocumentError
from kotonoha_api.parsing.models import (
    IssueSeverity,
    ParsedBlock,
    ParsedComment,
    ParsedRevision,
    ParseIssue,
    ParseQuality,
    ParseResult,
    RevisionKind,
    SourceLocator,
    sha256_bytes,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
V_NS = "urn:schemas-microsoft-com:vml"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"w": W_NS, "w14": W14_NS, "r": R_NS, "a": A_NS, "v": V_NS, "pr": PKG_REL_NS}

MAX_PARTS = 10_000
MAX_PART_SIZE = 64 * 1024 * 1024
MAX_UNCOMPRESSED_SIZE = 256 * 1024 * 1024
MAX_COMPRESSION_RATIO = 1_000


@dataclass(frozen=True, slots=True)
class DocxParseOptions:
    """Optional diagnostics that must not affect the primary OOXML parse path."""

    enable_pandoc_cross_check: bool = False
    pandoc_memory_limit_bytes: int = 1024 * 1024 * 1024
    pandoc_swap_limit_bytes: int = 256 * 1024 * 1024
    pandoc_output_limit_bytes: int = 32 * 1024 * 1024
    pandoc_task_limit: int = 32
    pandoc_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        limits = {
            "Pandoc memory limit": self.pandoc_memory_limit_bytes,
            "Pandoc swap limit": self.pandoc_swap_limit_bytes,
            "Pandoc output limit": self.pandoc_output_limit_bytes,
            "Pandoc task limit": self.pandoc_task_limit,
            "Pandoc timeout": self.pandoc_timeout_seconds,
        }
        for name, value in limits.items():
            if value <= 0:
                raise ValueError(f"{name} must be positive")


def _attribute(namespace: str, local_name: str) -> str:
    return f"{{{namespace}}}{local_name}"


def _local_name(element: etree._Element) -> str:
    return etree.QName(element).localname


def _has_ancestor(element: etree._Element, local_name: str) -> bool:
    parent = element.getparent()
    while parent is not None:
        if _local_name(parent) == local_name:
            return True
        parent = parent.getparent()
    return False


def _text_from_element(
    element: etree._Element,
    *,
    view: str = "current",
    exclude_textboxes: bool = False,
) -> str:
    fragments: list[str] = []
    for node in element.iter():
        local_name = _local_name(node)
        if exclude_textboxes and _has_ancestor(node, "txbxContent"):
            continue
        if local_name in {"t", "delText"}:
            is_deleted = local_name == "delText" or _has_ancestor(node, "del")
            is_inserted = _has_ancestor(node, "ins")
            if view == "current" and is_deleted:
                continue
            if view == "original" and is_inserted:
                continue
            fragments.append(node.text or "")
        elif local_name == "tab":
            fragments.append("\t")
        elif local_name in {"br", "cr"}:
            fragments.append("\n")
    return "".join(fragments).strip()


class DocxParser:
    """Extract review semantics from OOXML without mutating the package."""

    def __init__(self, *, options: DocxParseOptions | None = None) -> None:
        self.options = DocxParseOptions() if options is None else options

    def parse(self, path: Path) -> ParseResult:
        source = path.read_bytes()
        source_sha256 = sha256_bytes(source)
        try:
            archive = ZipFile(BytesIO(source))
        except BadZipFile as error:
            raise InvalidDocumentError("DOCX is not a valid ZIP package") from error

        with archive:
            self._validate_package(archive)
            names = set(archive.namelist())
            if "word/document.xml" not in names:
                raise InvalidDocumentError("DOCX package has no word/document.xml part")

            document_root = self._read_xml(archive, "word/document.xml")
            comments_root = (
                self._read_xml(archive, "word/comments.xml")
                if "word/comments.xml" in names
                else None
            )
            footnotes_root = (
                self._read_xml(archive, "word/footnotes.xml")
                if "word/footnotes.xml" in names
                else None
            )
            relationships = self._relationships(archive, names)
            blocks, paragraph_locations, anchor_text, anchor_locations = self._body_blocks(
                document_root, archive, relationships
            )
            comments, comment_issues = self._comments(comments_root, anchor_text, anchor_locations)
            revisions = self._revisions(document_root, paragraph_locations)
            self._append_textboxes(blocks, document_root, paragraph_locations)
            self._append_fields(blocks, document_root, paragraph_locations)
            self._append_footnotes(blocks, footnotes_root)
            self._append_images(blocks, document_root, paragraph_locations, archive, relationships)

            cross_checks, cross_check_issues = self._python_docx_cross_check(
                source,
                comment_count=len(comments),
                table_count=sum(block.kind is BlockKind.TABLE for block in blocks),
                image_count=sum(block.kind is BlockKind.IMAGE for block in blocks),
            )
            revision_counts = {
                "insertions": sum(
                    revision.kind is RevisionKind.INSERTION for revision in revisions
                ),
                "deletions": sum(revision.kind is RevisionKind.DELETION for revision in revisions),
            }
            if self.options.enable_pandoc_cross_check:
                pandoc_check, pandoc_issues = self._pandoc_cross_check(
                    path,
                    expected={"comments": len(comments), **revision_counts},
                )
            else:
                pandoc_check, pandoc_issues = {"status": "disabled"}, ()
            cross_checks["pandoc"] = pandoc_check
            issues = (*comment_issues, *cross_check_issues, *pandoc_issues)
            object_counts = {
                "comments": len(comments),
                **revision_counts,
                "tables": sum(block.kind is BlockKind.TABLE for block in blocks),
                "text_boxes": sum(block.kind is BlockKind.TEXTBOX for block in blocks),
                "citation_fields": sum(
                    block.kind is BlockKind.FIELD
                    and str(block.metadata.get("instruction", "")).strip().startswith("CITATION")
                    for block in blocks
                ),
                "footnotes": sum(block.kind is BlockKind.FOOTNOTE for block in blocks),
                "images": sum(block.kind is BlockKind.IMAGE for block in blocks),
            }
            title = next(
                (
                    block.text
                    for block in blocks
                    if block.kind is BlockKind.HEADING and block.metadata.get("style") == "Title"
                ),
                None,
            )
            return ParseResult(
                source_path=path,
                source_format=DocumentFormat.DOCX,
                source_sha256=source_sha256,
                blocks=tuple(blocks),
                comments=comments,
                revisions=revisions,
                metadata={"title": title, "object_counts": object_counts},
                quality=ParseQuality(issues=issues, cross_checks=cross_checks),
            )

    def _validate_package(self, archive: ZipFile) -> None:
        infos = archive.infolist()
        if len(infos) > MAX_PARTS:
            raise InvalidDocumentError("DOCX package contains too many parts")

        total_size = 0
        for info in infos:
            name = PurePosixPath(info.filename)
            if name.is_absolute() or ".." in name.parts or "\\" in info.filename:
                raise InvalidDocumentError("DOCX package contains an unsafe part name")
            if info.flag_bits & 0x1:
                raise InvalidDocumentError("encrypted DOCX package parts are not supported")
            if info.file_size > MAX_PART_SIZE:
                raise InvalidDocumentError("DOCX package part exceeds the size limit")
            total_size += info.file_size
            if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                raise InvalidDocumentError("DOCX package contains a suspicious compression ratio")
        if total_size > MAX_UNCOMPRESSED_SIZE:
            raise InvalidDocumentError("DOCX package exceeds the uncompressed size limit")

    def _read_xml(self, archive: ZipFile, part: str) -> etree._Element:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        try:
            return etree.fromstring(archive.read(part), parser=parser)
        except (KeyError, etree.XMLSyntaxError) as error:
            raise InvalidDocumentError(f"invalid OOXML part: {part}") from error

    def _relationships(self, archive: ZipFile, names: set[str]) -> dict[str, str]:
        part = "word/_rels/document.xml.rels"
        if part not in names:
            return {}
        root = self._read_xml(archive, part)
        relationships: dict[str, str] = {}
        for relationship in root.xpath("./pr:Relationship", namespaces=NS):
            if relationship.get("TargetMode") == "External":
                continue
            relationship_id = relationship.get("Id")
            target = relationship.get("Target")
            if relationship_id and target:
                relationships[relationship_id] = str(PurePosixPath("word") / target)
        return relationships

    def _body_blocks(
        self,
        root: etree._Element,
        archive: ZipFile,
        relationships: dict[str, str],
    ) -> tuple[
        list[ParsedBlock],
        dict[str, SourceLocator],
        dict[str, str],
        dict[str, SourceLocator],
    ]:
        del archive, relationships
        blocks: list[ParsedBlock] = []
        paragraph_locations: dict[str, SourceLocator] = {}
        anchor_fragments: defaultdict[str, list[str]] = defaultdict(list)
        anchor_locations: dict[str, SourceLocator] = {}
        body = root.find(f"{{{W_NS}}}body")
        if body is None:
            raise InvalidDocumentError("DOCX document body is missing")

        paragraph_index = 0
        table_index = 0
        for child in body:
            local_name = _local_name(child)
            if local_name == "p":
                paragraph_index += 1
                locator = self._paragraph_locator(
                    child, ordinal=len(blocks), paragraph_index=paragraph_index
                )
                paragraph_locations[child.getroottree().getpath(child)] = locator
                self._collect_comment_anchor_text(child, anchor_fragments)
                for comment_id in child.xpath(".//w:commentRangeStart/@w:id", namespaces=NS):
                    anchor_locations.setdefault(str(comment_id), locator)
                text = _text_from_element(child, view="current", exclude_textboxes=True)
                if not text:
                    continue
                style = self._paragraph_style(child)
                original_text = _text_from_element(child, view="original", exclude_textboxes=True)
                kind = (
                    BlockKind.HEADING
                    if style == "Title" or style.lower().startswith("heading")
                    else BlockKind.PARAGRAPH
                )
                metadata: dict[str, object] = {
                    "style": style,
                    "paragraph_index": paragraph_index,
                }
                if original_text != text:
                    metadata["original_text"] = original_text
                    metadata["current_text"] = text
                footnote_ids = child.xpath(".//w:footnoteReference/@w:id", namespaces=NS)
                if footnote_ids:
                    metadata["footnote_ids"] = tuple(footnote_ids)
                blocks.append(
                    ParsedBlock.create(kind=kind, text=text, locator=locator, metadata=metadata)
                )
            elif local_name == "tbl":
                table_index += 1
                rows: list[list[str]] = []
                for row in child.xpath("./w:tr", namespaces=NS):
                    rows.append(
                        [
                            "\n".join(
                                filter(
                                    None,
                                    (
                                        _text_from_element(paragraph)
                                        for paragraph in cell.xpath("./w:p", namespaces=NS)
                                    ),
                                )
                            )
                            for cell in row.xpath("./w:tc", namespaces=NS)
                        ]
                    )
                text = "\n".join("\t".join(row) for row in rows)
                blocks.append(
                    ParsedBlock.create(
                        kind=BlockKind.TABLE,
                        text=text,
                        locator=SourceLocator(
                            part="word/document.xml",
                            ordinal=len(blocks),
                            object_id=f"table:{table_index}",
                        ),
                        metadata={"rows": tuple(tuple(row) for row in rows)},
                    )
                )
        return (
            blocks,
            paragraph_locations,
            {
                comment_id: "".join(fragments).strip()
                for comment_id, fragments in anchor_fragments.items()
            },
            anchor_locations,
        )

    def _paragraph_style(self, paragraph: etree._Element) -> str:
        styles = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
        return styles[0] if styles else "Normal"

    def _paragraph_locator(
        self, paragraph: etree._Element, *, ordinal: int, paragraph_index: int
    ) -> SourceLocator:
        bookmarks = paragraph.xpath(".//w:bookmarkStart/@w:name", namespaces=NS)
        canonical = next((name for name in bookmarks if str(name).startswith("KS-")), None)
        paragraph_id = canonical or paragraph.get(_attribute(W14_NS, "paraId"))
        if paragraph_id is None:
            paragraph_id = f"docx-p{paragraph_index:04d}"
        return SourceLocator(
            part="word/document.xml",
            ordinal=ordinal,
            paragraph_id=str(paragraph_id),
            object_id=f"paragraph:{paragraph_index}",
        )

    def _collect_comment_anchor_text(
        self,
        paragraph: etree._Element,
        anchor_fragments: defaultdict[str, list[str]],
    ) -> None:
        active: set[str] = set()
        for node in paragraph.iter():
            local_name = _local_name(node)
            if local_name == "commentRangeStart":
                comment_id = node.get(_attribute(W_NS, "id"))
                if comment_id is not None:
                    active.add(comment_id)
            elif local_name in {"t", "delText"} and not _has_ancestor(node, "txbxContent"):
                if not _has_ancestor(node, "del"):
                    for comment_id in active:
                        anchor_fragments[comment_id].append(node.text or "")
            elif local_name == "commentRangeEnd":
                comment_id = node.get(_attribute(W_NS, "id"))
                if comment_id is not None:
                    active.discard(comment_id)

    def _comments(
        self,
        root: etree._Element | None,
        anchor_text: dict[str, str],
        anchor_locations: dict[str, SourceLocator],
    ) -> tuple[tuple[ParsedComment, ...], tuple[ParseIssue, ...]]:
        if root is None:
            return (), ()

        comments: list[ParsedComment] = []
        issues: list[ParseIssue] = []
        for comment in root.xpath("./w:comment", namespaces=NS):
            comment_id = comment.get(_attribute(W_NS, "id"))
            if comment_id is None:
                continue
            locator = anchor_locations.get(
                comment_id,
                SourceLocator(
                    part="word/comments.xml", ordinal=len(comments), object_id=comment_id
                ),
            )
            anchor = anchor_text.get(comment_id, "")
            if not anchor:
                issues.append(
                    ParseIssue(
                        code="docx.comment_anchor_missing",
                        severity=IssueSeverity.WARNING,
                        message=f"comment {comment_id} has no recoverable anchor text",
                        locator=locator,
                    )
                )
            comments.append(
                ParsedComment(
                    comment_id=comment_id,
                    text=_text_from_element(comment),
                    anchor_text=anchor,
                    locator=locator,
                    author=comment.get(_attribute(W_NS, "author")),
                    created_at=comment.get(_attribute(W_NS, "date")),
                )
            )
        return tuple(comments), tuple(issues)

    def _nearest_paragraph_locator(
        self,
        element: etree._Element,
        paragraph_locations: dict[str, SourceLocator],
        *,
        fallback_ordinal: int,
    ) -> SourceLocator:
        ancestors = element.xpath("ancestor::w:p[1]", namespaces=NS)
        if ancestors:
            paragraph = ancestors[0]
            known = paragraph_locations.get(paragraph.getroottree().getpath(paragraph))
            if known is not None:
                return known
            paragraph_id = paragraph.get(_attribute(W14_NS, "paraId"))
            bookmarks = paragraph.xpath(".//w:bookmarkStart/@w:name", namespaces=NS)
            paragraph_id = next(
                (str(name) for name in bookmarks if str(name).startswith("KS-")),
                paragraph_id,
            )
            if paragraph_id is None:
                paragraph_index = int(paragraph.xpath("count(preceding::w:p)", namespaces=NS)) + 1
                paragraph_id = f"docx-p{paragraph_index:04d}"
            return SourceLocator(
                part="word/document.xml",
                ordinal=fallback_ordinal,
                paragraph_id=paragraph_id,
            )
        return SourceLocator(part="word/document.xml", ordinal=fallback_ordinal)

    def _revisions(
        self, root: etree._Element, paragraph_locations: dict[str, SourceLocator]
    ) -> tuple[ParsedRevision, ...]:
        revisions: list[ParsedRevision] = []
        for kind, nodes in (
            (RevisionKind.INSERTION, root.xpath(".//w:ins", namespaces=NS)),
            (RevisionKind.DELETION, root.xpath(".//w:del", namespaces=NS)),
        ):
            for node in nodes:
                raw_id = node.get(_attribute(W_NS, "id")) or str(len(revisions))
                revisions.append(
                    ParsedRevision(
                        revision_id=f"{kind.value}:{raw_id}",
                        kind=kind,
                        text=_text_from_element(node, view="all"),
                        locator=self._nearest_paragraph_locator(
                            node,
                            paragraph_locations,
                            fallback_ordinal=len(revisions),
                        ),
                        author=node.get(_attribute(W_NS, "author")),
                        created_at=node.get(_attribute(W_NS, "date")),
                    )
                )
        return tuple(revisions)

    def _append_textboxes(
        self,
        blocks: list[ParsedBlock],
        root: etree._Element,
        paragraph_locations: dict[str, SourceLocator],
    ) -> None:
        for index, textbox in enumerate(root.xpath(".//w:txbxContent", namespaces=NS), start=1):
            text = _text_from_element(textbox)
            if not text:
                continue
            parent = self._nearest_paragraph_locator(
                textbox, paragraph_locations, fallback_ordinal=len(blocks)
            )
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.TEXTBOX,
                    text=text,
                    locator=SourceLocator(
                        part="word/document.xml",
                        ordinal=len(blocks),
                        paragraph_id=parent.paragraph_id,
                        object_id=f"textbox:{index}",
                    ),
                )
            )

    def _append_fields(
        self,
        blocks: list[ParsedBlock],
        root: etree._Element,
        paragraph_locations: dict[str, SourceLocator],
    ) -> None:
        field_specs: list[tuple[etree._Element, str]] = []
        for field in root.xpath(".//w:fldSimple", namespaces=NS):
            field_specs.append((field, field.get(_attribute(W_NS, "instr")) or ""))
        for instruction in root.xpath(".//w:instrText", namespaces=NS):
            field_specs.append((instruction, instruction.text or ""))

        for index, (field, instruction) in enumerate(field_specs, start=1):
            parent = self._nearest_paragraph_locator(
                field, paragraph_locations, fallback_ordinal=len(blocks)
            )
            result_text = _text_from_element(field)
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.FIELD,
                    text=result_text or instruction.strip(),
                    locator=SourceLocator(
                        part="word/document.xml",
                        ordinal=len(blocks),
                        paragraph_id=parent.paragraph_id,
                        object_id=f"field:{index}",
                    ),
                    metadata={"instruction": instruction.strip(), "result_text": result_text},
                )
            )

    def _append_footnotes(self, blocks: list[ParsedBlock], root: etree._Element | None) -> None:
        if root is None:
            return
        for footnote in root.xpath("./w:footnote[number(@w:id) > 0]", namespaces=NS):
            footnote_id = footnote.get(_attribute(W_NS, "id"))
            text = _text_from_element(footnote)
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.FOOTNOTE,
                    text=text,
                    locator=SourceLocator(
                        part="word/footnotes.xml",
                        ordinal=len(blocks),
                        object_id=footnote_id,
                    ),
                )
            )

    def _append_images(
        self,
        blocks: list[ParsedBlock],
        root: etree._Element,
        paragraph_locations: dict[str, SourceLocator],
        archive: ZipFile,
        relationships: dict[str, str],
    ) -> None:
        image_nodes = [
            *root.xpath(".//a:blip", namespaces=NS),
            *root.xpath(".//v:imagedata", namespaces=NS),
        ]
        seen_targets: set[str] = set()
        for image in image_nodes:
            relationship_id = image.get(_attribute(R_NS, "embed")) or image.get(
                _attribute(R_NS, "id")
            )
            if relationship_id is None:
                continue
            target = relationships.get(relationship_id)
            if target is None or target in seen_targets or target not in archive.namelist():
                continue
            seen_targets.add(target)
            media = archive.read(target)
            parent = self._nearest_paragraph_locator(
                image, paragraph_locations, fallback_ordinal=len(blocks)
            )
            blocks.append(
                ParsedBlock.create(
                    kind=BlockKind.IMAGE,
                    text="",
                    locator=SourceLocator(
                        part=target,
                        ordinal=len(blocks),
                        paragraph_id=parent.paragraph_id,
                        object_id=relationship_id,
                    ),
                    metadata={
                        "relationship_id": relationship_id,
                        "media_sha256": sha256_bytes(media),
                        "byte_size": len(media),
                    },
                )
            )

    def _python_docx_cross_check(
        self,
        source: bytes,
        *,
        comment_count: int,
        table_count: int,
        image_count: int,
    ) -> tuple[dict[str, object], tuple[ParseIssue, ...]]:
        try:
            document = Document(BytesIO(source))
        except Exception as error:
            return (
                {"python_docx": "failed"},
                (
                    ParseIssue(
                        code="docx.cross_check_failed",
                        severity=IssueSeverity.WARNING,
                        message=f"python-docx could not cross-check the package: {error}",
                    ),
                ),
            )

        observed = {
            "comments": len(document.comments),
            "tables": len(document.tables),
            "images": len(document.inline_shapes),
        }
        expected = {
            "comments": comment_count,
            "tables": table_count,
            "images": image_count,
        }
        issues = tuple(
            ParseIssue(
                code="docx.cross_check_mismatch",
                severity=IssueSeverity.WARNING,
                message=f"python-docx reported {observed[name]} {name}; OOXML reported {count}",
            )
            for name, count in expected.items()
            if observed[name] != count
        )
        return {"python_docx": observed, "ooxml": expected}, issues

    def _pandoc_cross_check(
        self, path: Path, *, expected: dict[str, int]
    ) -> tuple[dict[str, object], tuple[ParseIssue, ...]]:
        executable = shutil.which("pandoc")
        if executable is None:
            return (
                {"status": "unavailable"},
                (
                    ParseIssue(
                        code="docx.pandoc_unavailable",
                        severity=IssueSeverity.INFO,
                        message=(
                            "Pandoc is not installed; "
                            + "OOXML review semantics were not cross-checked"
                        ),
                    ),
                ),
            )

        systemd_run = shutil.which("systemd-run")
        if systemd_run is None:
            return (
                {"status": "isolation-unavailable"},
                (
                    ParseIssue(
                        code="docx.pandoc_isolation_unavailable",
                        severity=IssueSeverity.WARNING,
                        message=(
                            "Pandoc was not run because systemd cgroup isolation is unavailable"
                        ),
                    ),
                ),
            )

        with tempfile.TemporaryDirectory(prefix="kotonoha-pandoc-") as temporary_directory:
            output_path = Path(temporary_directory) / "document.json"
            error_path = Path(temporary_directory) / "pandoc.stderr"
            command = [
                systemd_run,
                "--user",
                "--pipe",
                "--wait",
                "--collect",
                "--quiet",
                "-p",
                f"MemoryMax={self.options.pandoc_memory_limit_bytes}",
                "-p",
                f"MemorySwapMax={self.options.pandoc_swap_limit_bytes}",
                "-p",
                f"TasksMax={self.options.pandoc_task_limit}",
                "-p",
                f"RuntimeMaxSec={self.options.pandoc_timeout_seconds}s",
                "-p",
                f"LimitFSIZE={self.options.pandoc_output_limit_bytes}",
                "--",
                executable,
                "--sandbox",
                "--from=docx",
                "--to=json",
                "--track-changes=all",
                f"--output={output_path}",
                str(path),
            ]
            try:
                with error_path.open("wb") as error_stream:
                    completed = subprocess.run(
                        command,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=error_stream,
                        timeout=self.options.pandoc_timeout_seconds + 5,
                        start_new_session=True,
                    )
            except subprocess.TimeoutExpired:
                return (
                    {"status": "resource-limited", "reason": "timeout"},
                    (
                        ParseIssue(
                            code="docx.pandoc_resource_limited",
                            severity=IssueSeverity.WARNING,
                            message="Pandoc DOCX cross-check exceeded its runtime limit",
                        ),
                    ),
                )
            if completed.returncode != 0:
                error_message = error_path.read_bytes()[:65_536].decode("utf-8", errors="replace")
                return (
                    {"status": "resource-limited", "exit_code": completed.returncode},
                    (
                        ParseIssue(
                            code="docx.pandoc_cross_check_failed",
                            severity=IssueSeverity.WARNING,
                            message=(
                                error_message.strip()
                                or "Pandoc DOCX cross-check failed inside its resource limits"
                            ),
                        ),
                    ),
                )
            if not output_path.is_file():
                return (
                    {"status": "failed", "exit_code": 0},
                    (
                        ParseIssue(
                            code="docx.pandoc_cross_check_failed",
                            severity=IssueSeverity.WARNING,
                            message="Pandoc returned no JSON output",
                        ),
                    ),
                )
            output_size = output_path.stat().st_size
            if output_size > self.options.pandoc_output_limit_bytes:
                return (
                    {"status": "resource-limited", "reason": "output"},
                    (
                        ParseIssue(
                            code="docx.pandoc_resource_limited",
                            severity=IssueSeverity.WARNING,
                            message="Pandoc DOCX cross-check exceeded its output limit",
                        ),
                    ),
                )
            output = output_path.read_text(encoding="utf-8")
        try:
            document = json.loads(output)
        except json.JSONDecodeError:
            return (
                {"status": "failed", "exit_code": 0},
                (
                    ParseIssue(
                        code="docx.pandoc_cross_check_failed",
                        severity=IssueSeverity.WARNING,
                        message="Pandoc returned invalid JSON",
                    ),
                ),
            )

        classes: defaultdict[str, int] = defaultdict(int)
        self._count_pandoc_span_classes(document, classes)
        observed = {
            "comments": classes["comment-start"],
            "insertions": classes["insertion"] + classes["paragraph-insertion"],
            "deletions": classes["deletion"] + classes["paragraph-deletion"],
        }
        issues = tuple(
            ParseIssue(
                code="docx.pandoc_cross_check_mismatch",
                severity=IssueSeverity.WARNING,
                message=f"Pandoc reported {observed[name]} {name}; OOXML reported {count}",
            )
            for name, count in expected.items()
            if observed[name] != count
        )
        return {"status": "passed" if not issues else "mismatch", **observed}, issues

    def _count_pandoc_span_classes(self, value: object, counts: defaultdict[str, int]) -> None:
        if isinstance(value, dict):
            if value.get("t") == "Span":
                content = value.get("c")
                if isinstance(content, list) and content:
                    attributes = content[0]
                    if isinstance(attributes, list) and len(attributes) >= 2:
                        classes = attributes[1]
                        if isinstance(classes, list):
                            for class_name in classes:
                                if isinstance(class_name, str):
                                    counts[class_name] += 1
            for child in value.values():
                self._count_pandoc_span_classes(child, counts)
        elif isinstance(value, list):
            for child in value:
                self._count_pandoc_span_classes(child, counts)
