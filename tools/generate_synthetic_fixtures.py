#!/usr/bin/env python3
"""Generate the fully synthetic Kotonoha Scholar acceptance fixture set."""

from __future__ import annotations

import hashlib
import json
import os
import random
import textwrap
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Inches, Pt
from lxml import etree
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "fixtures" / "synthetic_kirikou"
INPUT = DATASET / "input"
REFERENCES = INPUT / "references"
ORIGINAL = INPUT / "original"
EXPECTED = DATASET / "expected"
SUPPORT = DATASET / "support"
FIXED_TIME = datetime(2026, 7, 31, 1, 0, tzinfo=timezone.utc)
ZIP_TIME = (2026, 7, 31, 1, 0, 0)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


COMMENTS = [
    {
        "id": "CMT-001",
        "anchor": "现有研究较少讨论港口空间的叙事作用",
        "text": "“研究较少”过于笼统。请列出现有研究的主要路径，再明确本文补充了什么。",
        "paragraph_id": "KS-P004",
        "risk": "high",
    },
    {
        "id": "CMT-002",
        "anchor": "边界空间",
        "text": "请给出可操作的定义，并说明它与一般的“过渡空间”有什么区别。",
        "paragraph_id": "KS-P006",
        "risk": "high",
    },
    {
        "id": "CMT-003",
        "anchor": "霧の向こうで汽笛が一度だけ鳴り、澪は橋の中央で足を止めた",
        "text": "请核对日文引文，补充原作页码，并说明“停步”如何支撑你的判断。",
        "paragraph_id": "KS-P008",
        "risk": "high",
    },
    {
        "id": "CMT-004",
        "anchor": "这一细节证明主人公已经完成了身份转换",
        "text": "“证明”过强。单一细节最多支持一种解释，请降低断言强度并补充证据。",
        "paragraph_id": "KS-P010",
        "risk": "high",
    },
    {
        "id": "CMT-005",
        "anchor": "揭示了所有现代日本文学共同的空间规律",
        "text": "结论明显过度概括。请限定到本文材料和分析范围，不要推及全部现代日本文学。",
        "paragraph_id": "KS-P013",
        "risk": "high",
    },
]

EXTERNAL_FEEDBACK = [
    {
        "id": "EXT-001",
        "source": "teacher_feedback.txt",
        "text": "第三节先分析车站、桥和港湾，再放汇总表；目前表格出现在论证之前。",
        "paragraph_id": "KS-P007",
        "risk": "high",
    },
    {
        "id": "EXT-002",
        "source": "teacher_feedback.txt",
        "text": "补一段方法说明：你的文本细读具体观察哪些语言和叙事现象？",
        "paragraph_id": "KS-P005",
        "risk": "high",
    },
    {
        "id": "CHAT-001",
        "source": "chat_feedback.txt",
        "text": "摘要里把研究问题直接说出来，不要只写“讨论”。",
        "paragraph_id": "KS-P002",
        "risk": "medium",
    },
    {
        "id": "CHAT-002",
        "source": "chat_feedback.txt",
        "text": "最后统一“霧港／雾港”“境界空間／边界空间”的中日文写法。",
        "paragraph_id": None,
        "risk": "medium",
    },
]


def ensure_dirs() -> None:
    for path in (INPUT, REFERENCES, ORIGINAL, EXPECTED, SUPPORT):
        path.mkdir(parents=True, exist_ok=True)


def find_cjk_font() -> Path:
    configured = os.environ.get("KOTONOHA_CJK_FONT")
    candidates = [
        Path(configured) if configured else None,
        Path("/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf"),
        Path("/mnt/c/Windows/Fonts/Noto Sans SC (TrueType).otf"),
        Path("/mnt/c/Windows/Fonts/YuGothM.ttc"),
        Path("/mnt/c/Windows/Fonts/msgothic.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate
    raise RuntimeError(
        "No CJK font found. Set KOTONOHA_CJK_FONT to a Chinese/Japanese TTF, OTF, or TTC file."
    )


def set_run_font(run, *, size: float = 11, bold: bool = False) -> None:
    run.font.name = "Noto Sans CJK SC"
    run.font.size = Pt(size)
    run.bold = bold
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")


def configure_document(doc: Document) -> None:
    section = doc.sections[0]
    section.top_margin = Cm(2.5)
    section.bottom_margin = Cm(2.5)
    section.left_margin = Cm(2.8)
    section.right_margin = Cm(2.8)
    section.header_distance = Cm(1.2)
    section.footer_distance = Cm(1.2)

    normal = doc.styles["Normal"]
    normal.font.name = "Noto Sans CJK SC"
    normal.font.size = Pt(11)
    normal._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
    normal.paragraph_format.line_spacing = 1.5
    normal.paragraph_format.first_line_indent = Cm(0.74)

    for name, size in (("Title", 18), ("Heading 1", 15), ("Heading 2", 13)):
        style = doc.styles[name]
        style.font.name = "Noto Sans CJK SC"
        style.font.size = Pt(size)
        style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")

    doc.core_properties.title = "雾港叙事中的边界空间（完全合成测试稿）"
    doc.core_properties.subject = "Kotonoha Scholar synthetic fixture"
    doc.core_properties.author = "Synthetic Test Author"
    doc.core_properties.keywords = "synthetic, fixture, Chinese, Japanese, comments"
    doc.core_properties.comments = (
        "All names, works, claims, and references are fictional."
    )
    doc.core_properties.created = FIXED_TIME
    doc.core_properties.modified = FIXED_TIME

    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(header.add_run("Kotonoha Scholar 合成测试论文"), size=9)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_page_number(footer)


def add_page_number(paragraph) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = " PAGE "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend((begin, instr, separate, text, end))


def add_bookmark(paragraph, bookmark_id: int, name: str) -> None:
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bookmark_id))
    start.set(qn("w:name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bookmark_id))
    insert_at = 1 if paragraph._p.pPr is not None else 0
    paragraph._p.insert(insert_at, start)
    paragraph._p.append(end)


def add_plain_paragraph(doc: Document, text: str, paragraph_id: str, bookmark_id: int):
    paragraph = doc.add_paragraph()
    set_run_font(paragraph.add_run(text))
    add_bookmark(paragraph, bookmark_id, paragraph_id)
    return paragraph


def set_comment_timestamp(comment) -> None:
    comment._element.set(qn("w:date"), FIXED_TIME.isoformat().replace("+00:00", "Z"))


def add_commented_paragraph(
    doc: Document,
    prefix: str,
    anchor: str,
    suffix: str,
    paragraph_id: str,
    bookmark_id: int,
    comment_id: str | None,
):
    paragraph = doc.add_paragraph()
    if prefix:
        set_run_font(paragraph.add_run(prefix))
    anchor_run = paragraph.add_run(anchor)
    set_run_font(anchor_run)
    if suffix:
        set_run_font(paragraph.add_run(suffix))
    add_bookmark(paragraph, bookmark_id, paragraph_id)
    if comment_id:
        spec = next(item for item in COMMENTS if item["id"] == comment_id)
        comment = doc.add_comment(
            anchor_run,
            text=f"{comment_id}：{spec['text']}",
            author="张导师（合成）",
            initials="ZD",
        )
        set_comment_timestamp(comment)
    return paragraph


def add_tracked_replacement(paragraph, deleted: str, inserted: str) -> None:
    deleted_node = OxmlElement("w:del")
    deleted_node.set(qn("w:id"), "20")
    deleted_node.set(qn("w:author"), "张导师（合成）")
    deleted_node.set(qn("w:date"), FIXED_TIME.isoformat().replace("+00:00", "Z"))
    deleted_run = OxmlElement("w:r")
    deleted_text = OxmlElement("w:delText")
    deleted_text.text = deleted
    deleted_run.append(deleted_text)
    deleted_node.append(deleted_run)

    inserted_node = OxmlElement("w:ins")
    inserted_node.set(qn("w:id"), "21")
    inserted_node.set(qn("w:author"), "张导师（合成）")
    inserted_node.set(qn("w:date"), FIXED_TIME.isoformat().replace("+00:00", "Z"))
    inserted_run = OxmlElement("w:r")
    inserted_text = OxmlElement("w:t")
    inserted_text.text = inserted
    inserted_run.append(inserted_text)
    inserted_node.append(inserted_run)

    paragraph._p.append(deleted_node)
    paragraph._p.append(inserted_node)


def add_text_box(doc: Document, text: str) -> None:
    paragraph = doc.add_paragraph()
    xml = (
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml">'
        "<w:pict>"
        '<v:rect id="KotonohaTextBox1" '
        'style="width:360pt;height:42pt" stroked="t" fillcolor="#F2F2F2">'
        '<v:textbox inset="6pt,4pt,6pt,4pt"><w:txbxContent><w:p><w:r><w:t>'
        f"{escape(text)}"
        "</w:t></w:r></w:p></w:txbxContent></v:textbox>"
        "</v:rect></w:pict></w:r>"
    )
    paragraph._p.append(parse_xml(xml))


def add_citation_field(paragraph, display_text: str) -> None:
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), " CITATION SyntheticKato2024 \\l 1041 ")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = display_text
    run.append(text)
    field.append(run)
    paragraph._p.append(field)


def create_map_image(font_path: Path) -> Path:
    output = SUPPORT / "space_map.png"
    image = Image.new("RGB", (1100, 520), "white")
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(str(font_path), 38)
    label_font = ImageFont.truetype(str(font_path), 30)
    draw.text(
        (40, 25), "《雾港纪事》空间关系图（合成）", fill="#202020", font=title_font
    )
    points = [
        ((170, 270), "车站", "#36688D"),
        ((540, 270), "雾桥", "#B24C3E"),
        ((900, 270), "港湾", "#3C7A57"),
    ]
    for (x, y), label, color in points:
        draw.rounded_rectangle(
            (x - 110, y - 55, x + 110, y + 55), radius=12, outline=color, width=6
        )
        bbox = draw.textbbox((0, 0), label, font=label_font)
        draw.text(
            (x - (bbox[2] - bbox[0]) / 2, y - 20), label, fill=color, font=label_font
        )
    draw.line((280, 270, 430, 270), fill="#555555", width=6)
    draw.polygon(((430, 270), (410, 258), (410, 282)), fill="#555555")
    draw.line((650, 270, 790, 270), fill="#555555", width=6)
    draw.polygon(((790, 270), (770, 258), (770, 282)), fill="#555555")
    draw.text((305, 330), "出发", fill="#555555", font=label_font)
    draw.text((675, 330), "回望", fill="#555555", font=label_font)
    image.save(output, optimize=True)
    return output


def add_reference_list(doc: Document) -> None:
    heading = doc.add_heading("参考文献", level=1)
    add_bookmark(heading, 30, "KS-H-REF")
    references = [
        "李明川（2021）《边界空间与港口叙事：虚构文本的空间组织》，《跨域文学研究》12：33-48。",
        "加藤遥（2024）「境界空間としての霧港――移動と停滞の語り」『架空日本文学論集』8：11-27。",
        "周岚（2023）《记忆装置与往返叙事》，《叙事学实验》5：71-86。",
        "佐藤直子（2022）「中日文学研究における証拠カード法」『人文学方法ノート』3：5-19。",
    ]
    for ref in references:
        p = doc.add_paragraph(style="List Number")
        p.paragraph_format.first_line_indent = Cm(-0.74)
        p.paragraph_format.left_indent = Cm(0.74)
        set_run_font(p.add_run(ref), size=10)


def build_article(path: Path, font_path: Path, *, feedback: bool) -> None:
    doc = Document()
    configure_document(doc)

    title = doc.add_paragraph()
    title.style = doc.styles["Title"]
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(
        title.add_run("雾港叙事中的边界空间\n——以虚构作品《雾港纪事》为中心"),
        size=18,
        bold=True,
    )
    add_bookmark(title, 1, "KS-P001")
    author = doc.add_paragraph()
    author.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(author.add_run("测试研究者（完全合成）"), size=11)

    abstract = doc.add_paragraph()
    set_run_font(abstract.add_run("摘要："), bold=True)
    target = "本文讨论《雾港纪事》中的空间书写"
    abstract_run = abstract.add_run(target)
    set_run_font(abstract_run)
    set_run_font(
        abstract.add_run(
            "，重点观察车站、桥与港湾三个场所。文章认为这些空间与人物身份变化有关，并尝试说明作品的叙事特点。"
        )
    )
    add_bookmark(abstract, 2, "KS-P002")
    if feedback:
        comment = doc.add_comment(
            abstract_run,
            text="CHAT-001：摘要里把研究问题直接说出来，不要只写“讨论”。",
            author="张导师（聊天意见，合成）",
            initials="ZD",
        )
        set_comment_timestamp(comment)

    keywords = doc.add_paragraph()
    set_run_font(keywords.add_run("关键词："), bold=True)
    set_run_font(keywords.add_run("雾港纪事；边界空间；港口叙事；文本细读"))
    add_bookmark(keywords, 3, "KS-P003")

    h1 = doc.add_heading("一、问题提出", level=1)
    add_bookmark(h1, 4, "KS-H001")
    add_commented_paragraph(
        doc,
        "《雾港纪事》描写主人公澪在沿海小城往返的经历。",
        "现有研究较少讨论港口空间的叙事作用",
        "，因此本文从空间角度展开分析。",
        "KS-P004",
        5,
        "CMT-001" if feedback else None,
    )
    add_plain_paragraph(
        doc,
        "本文采用文本细读方法，比较人物在车站、雾桥和港湾中的动作、视线与叙述节奏，并结合相关空间研究解释这些场景。",
        "KS-P005",
        6,
    )

    h2 = doc.add_heading("二、概念与方法", level=1)
    add_bookmark(h2, 7, "KS-H002")
    add_commented_paragraph(
        doc,
        "本文把",
        "边界空间",
        "理解为连接两个区域、同时使人物归属变得不稳定的场所。该概念用于描述作品中的车站、桥和港湾。",
        "KS-P006",
        8,
        "CMT-002" if feedback else None,
    )
    p = doc.add_paragraph()
    set_run_font(
        p.add_run("空间不是故事的静态背景，而是通过人物移动、停顿与回望参与叙事组织")
    )
    add_citation_field(p, "（加藤，2024：14）")
    p.add_run("[[FOOTNOTE_1]]")
    add_bookmark(p, 9, "KS-P007")
    add_text_box(
        doc, "材料说明：作品、人物、期刊与参考文献均为合成内容，仅用于软件测试。"
    )

    h3 = doc.add_heading("三、车站、雾桥与港湾", level=1)
    add_bookmark(h3, 10, "KS-H003")
    add_commented_paragraph(
        doc,
        "第二章写道：“",
        "霧の向こうで汽笛が一度だけ鳴り、澪は橋の中央で足を止めた",
        "。”叙述把听觉信号与身体停顿并置，使桥成为行动被重新判断的位置。",
        "KS-P008",
        11,
        "CMT-003" if feedback else None,
    )
    p9 = add_plain_paragraph(
        doc,
        "车站对应离开故乡的可能，雾桥对应犹疑，港湾则对应记忆重新进入当下。三者构成由移动到回望的空间序列。",
        "KS-P009",
        12,
    )
    image_path = create_map_image(font_path)
    p9.add_run().add_break()
    image_run = p9.add_run()
    image_run.add_picture(str(image_path), width=Inches(5.8))
    caption = doc.add_paragraph()
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(caption.add_run("图 1  三类空间关系（合成）"), size=9)

    add_commented_paragraph(
        doc,
        "",
        "这一细节证明主人公已经完成了身份转换",
        "。因此，桥上的停步可以被视为人物身份变化的决定性证据。",
        "KS-P010",
        13,
        "CMT-004" if feedback else None,
    )

    table = doc.add_table(rows=4, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    rows = [
        ("空间", "文本动作", "初步功能"),
        ("车站", "等待、登车", "离开与选择"),
        ("雾桥", "停步、回望", "犹疑与协商"),
        ("港湾", "辨认汽笛", "记忆与返回"),
    ]
    for row, values in zip(table.rows, rows):
        for cell, value in zip(row.cells, values):
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            cell.text = value
            for para in cell.paragraphs:
                para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in para.runs:
                    set_run_font(run, size=9, bold=row is table.rows[0])

    tracked = doc.add_paragraph()
    set_run_font(tracked.add_run("从人物行动来看，"))
    if feedback:
        add_tracked_replacement(
            tracked,
            "人物始终处于被动状态",
            "人物在往返行动中持续协商归属",
        )
    else:
        set_run_font(tracked.add_run("人物始终处于被动状态"))
    set_run_font(tracked.add_run("，空间因此承担了组织身份变化的功能。"))
    add_bookmark(tracked, 14, "KS-P011")

    h4 = doc.add_heading("四、记忆的往返结构", level=1)
    add_bookmark(h4, 15, "KS-H004")
    add_plain_paragraph(
        doc,
        "港湾场景并不单纯回到过去。汽笛在不同章节反复出现，每次都改变澪对离开事件的理解，形成现在与过去相互修正的往返结构。",
        "KS-P012",
        16,
    )

    h5 = doc.add_heading("五、结论", level=1)
    add_bookmark(h5, 17, "KS-H005")
    add_commented_paragraph(
        doc,
        "本文通过车站、雾桥与港湾说明空间如何参与人物身份叙事，并认为这一分析",
        "揭示了所有现代日本文学共同的空间规律",
        "。未来研究可以比较更多作品。",
        "KS-P013",
        18,
        "CMT-005" if feedback else None,
    )

    doc.add_section(WD_SECTION.NEW_PAGE)
    add_reference_list(doc)
    doc.save(path)
    add_footnotes_and_canonicalize(path)


def add_footnotes_and_canonicalize(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as source:
        parts = {name: source.read(name) for name in source.namelist()}

    document = etree.fromstring(parts["word/document.xml"])
    placeholder = document.xpath(
        './/w:t[text()="[[FOOTNOTE_1]]"]',
        namespaces={"w": W_NS},
    )
    if len(placeholder) != 1:
        raise AssertionError(f"Expected one footnote placeholder in {path}")
    old_run = placeholder[0].getparent()
    parent = old_run.getparent()
    reference_run = etree.fromstring(
        (
            f'<w:r xmlns:w="{W_NS}">'
            '<w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
            '<w:footnoteReference w:id="1"/>'
            "</w:r>"
        ).encode()
    )
    parent.replace(old_run, reference_run)
    parts["word/document.xml"] = etree.tostring(
        document, xml_declaration=True, encoding="UTF-8", standalone="yes"
    )

    content_types = etree.fromstring(parts["[Content_Types].xml"])
    overrides = content_types.xpath(
        './ct:Override[@PartName="/word/footnotes.xml"]',
        namespaces={"ct": CT_NS},
    )
    if not overrides:
        node = etree.Element(f"{{{CT_NS}}}Override")
        node.set("PartName", "/word/footnotes.xml")
        node.set(
            "ContentType",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        )
        content_types.append(node)
    parts["[Content_Types].xml"] = etree.tostring(
        content_types, xml_declaration=True, encoding="UTF-8", standalone="yes"
    )

    relationships = etree.fromstring(parts["word/_rels/document.xml.rels"])
    footnote_rels = relationships.xpath(
        './r:Relationship[contains(@Type, "/footnotes")]',
        namespaces={"r": REL_NS},
    )
    if not footnote_rels:
        node = etree.Element(f"{{{REL_NS}}}Relationship")
        node.set("Id", "rIdKotonohaFootnotes")
        node.set(
            "Type",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
        )
        node.set("Target", "footnotes.xml")
        relationships.append(node)
    parts["word/_rels/document.xml.rels"] = etree.tostring(
        relationships, xml_declaration=True, encoding="UTF-8", standalone="yes"
    )

    parts["word/footnotes.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:footnotes xmlns:w="{W_NS}">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="1"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
        '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
        "<w:r><w:t> 本文所称“边界空间”是测试用概念，需在修改稿中依据合成参考文献进一步限定。</w:t></w:r>"
        "</w:p></w:footnote></w:footnotes>"
    ).encode()

    temp_path = path.with_suffix(".tmp")
    with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name in sorted(parts):
            info = zipfile.ZipInfo(name, ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            target.writestr(info, parts[name])
    temp_path.replace(path)


def register_pdf_fonts() -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))


def chunk_text(text: str, width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines():
        if not paragraph:
            lines.append("")
            continue
        lines.extend(
            textwrap.wrap(
                paragraph, width=width, break_long_words=True, break_on_hyphens=False
            )
        )
    return lines


def create_text_pdf(
    path: Path,
    *,
    title: str,
    author: str,
    language: str,
    pages: list[list[str]],
) -> None:
    font = "HeiseiMin-W3" if language == "ja" else "STSong-Light"
    pdf = canvas.Canvas(str(path), pagesize=A4, pageCompression=0, invariant=1)
    pdf.setTitle(title)
    pdf.setAuthor(author)
    pdf.setSubject("Fully synthetic Kotonoha Scholar fixture")
    width, height = A4
    for page_number, paragraphs in enumerate(pages, start=1):
        pdf.setFont(font, 16)
        pdf.drawCentredString(width / 2, height - 55, title)
        pdf.setFont(font, 9)
        pdf.drawRightString(width - 55, height - 75, f"{author}  |  synthetic")
        y = height - 105
        pdf.setFont(font, 11)
        for paragraph in paragraphs:
            for line in chunk_text(paragraph, 38 if language == "ja" else 42):
                if y < 65:
                    break
                pdf.drawString(58, y, line)
                y -= 18
            y -= 10
        pdf.setFont(font, 9)
        pdf.drawCentredString(width / 2, 35, str(page_number))
        pdf.showPage()
    pdf.save()


def create_two_column_pdf(path: Path) -> None:
    pdf = canvas.Canvas(str(path), pagesize=A4, pageCompression=0, invariant=1)
    pdf.setTitle("中日文学研究中的证据卡片法（双栏合成测试）")
    pdf.setAuthor("佐藤直子（虚构）")
    width, height = A4
    for page_number in (1, 2):
        pdf.setFont("STSong-Light", 15)
        pdf.drawCentredString(width / 2, height - 48, "中日文学研究中的证据卡片法")
        left = [
            "方法目标",
            "证据卡片应区分原文、研究者概括与模型推论。",
            "每张卡片至少保存文献标识、页码、原文和使用限制。",
            "独特测试句：跨语言检索首先验证召回，再讨论生成质量。",
        ]
        right = [
            "実施手順",
            "引用箇所と研究者の解釈を同じ欄に混在させない。",
            "ページ番号を確認できない資料は未検証として扱う。",
            "固有試験文：証拠の不在は推測で補ってはならない。",
        ]
        for x, lines, font in (
            (50, left, "STSong-Light"),
            (width / 2 + 18, right, "HeiseiMin-W3"),
        ):
            y = height - 90
            pdf.setFont(font, 10)
            for paragraph in lines:
                for line in chunk_text(paragraph, 18):
                    pdf.drawString(x, y, line)
                    y -= 17
                y -= 8
        pdf.setLineWidth(0.5)
        pdf.line(width / 2, 70, width / 2, height - 80)
        pdf.setFont("STSong-Light", 9)
        pdf.drawCentredString(width / 2, 35, str(page_number))
        pdf.showPage()
    pdf.save()


def create_vertical_scan(font_path: Path) -> tuple[Path, Path]:
    columns = [
        "霧港紀事第二章",
        "霧の向こうで汽笛が一度だけ鳴り",
        "澪は橋の中央で足を止めた",
        "舊い驛の時計は六時を示していた",
        "灣の燈は水面で細く搖れた",
        "澪は來た道を振り返り",
        "まだ名のない境界に立っていると思った",
    ]
    ground_truth = "\n".join(columns)
    ground_path = ORIGINAL / "kirikou_vertical_ground_truth.txt"
    ground_path.write_text(ground_truth + "\n", encoding="utf-8")

    width, height = 1654, 2339
    image = Image.new("L", (width, height), 246)
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(str(font_path), 58)
    body_font = ImageFont.truetype(str(font_path), 48)
    x = width - 170
    for index, column in enumerate(columns):
        font = title_font if index == 0 else body_font
        y = 130
        for char in column:
            draw.text((x, y), char, fill=30, font=font, anchor="mm")
            y += 78 if index == 0 else 70
        x -= 185

    rng = random.Random(20260731)
    for _ in range(4200):
        px = rng.randrange(width)
        py = rng.randrange(height)
        shade = rng.randrange(185, 242)
        image.putpixel((px, py), shade)
    image = image.filter(ImageFilter.GaussianBlur(radius=0.35))
    image = image.rotate(
        0.35, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=246
    )

    png_path = ORIGINAL / "kirikou_vertical_scan.png"
    image.save(png_path, optimize=True)
    pdf_path = ORIGINAL / "kirikou_vertical_scan.pdf"
    pdf = canvas.Canvas(str(pdf_path), pagesize=A4, pageCompression=0, invariant=1)
    pdf.setTitle("霧港紀事 第二章（合成竖排扫描）")
    pdf.setAuthor("青山遥（虚构）")
    pdf.drawImage(
        str(png_path), 0, 0, width=A4[0], height=A4[1], preserveAspectRatio=True
    )
    pdf.showPage()
    pdf.save()
    return png_path, pdf_path


def write_text_inputs() -> None:
    (INPUT / "teacher_feedback.txt").write_text(
        "Kotonoha Scholar 合成导师意见\n\n"
        "EXT-001：第三节先分析车站、桥和港湾，再放汇总表；目前表格出现在论证之前。\n"
        "EXT-002：补一段方法说明：你的文本细读具体观察哪些语言和叙事现象？\n",
        encoding="utf-8",
    )
    (INPUT / "chat_feedback.txt").write_text(
        "[2026-07-31 09:10] 张导师（合成）：摘要里把研究问题直接说出来，不要只写“讨论”。\n"
        "[2026-07-31 09:12] 张导师（合成）：最后统一“霧港／雾港”“境界空間／边界空间”的中日文写法。\n",
        encoding="utf-8",
    )
    (INPUT / "proposal_draft.tex").write_text(
        r"""\documentclass[UTF8]{ctexart}
\usepackage{xeCJK}
\usepackage{booktabs}
\usepackage{graphicx}
\title{边界空间与往返叙事：研究生开题报告（完全合成）}
\author{测试研究者}
\begin{document}
\maketitle
\begin{abstract}
本研究拟讨论虚构作品《雾港纪事》中的空间、记忆与人物移动。
\end{abstract}
\section{研究问题}
车站、桥与港湾如何通过人物动作和叙述节奏参与身份协商？
\section{先行研究}
现有研究可分为空间叙事、港口记忆和跨语言文本细读三条路径\cite{li2021,kato2024}。
\section{研究方法}
建立带页码的证据卡片，区分原文、概括与研究者推论。
\section{计划}
\begin{tabular}{ll}
\toprule
阶段 & 任务\\
\midrule
第一阶段 & 整理文献与原作\\
第二阶段 & 完成章节分析\\
\bottomrule
\end{tabular}
\bibliographystyle{plain}
\bibliography{synthetic_references}
\end{document}
""",
        encoding="utf-8",
    )
    (INPUT / "synthetic_references.bib").write_text(
        r"""@article{li2021,
  author = {李明川},
  title = {边界空间与港口叙事：虚构文本的空间组织},
  journal = {跨域文学研究},
  year = {2021},
  volume = {12},
  pages = {33--48},
  note = {完全合成测试文献}
}

@article{kato2024,
  author = {加藤遥},
  title = {境界空間としての霧港：移動と停滞の語り},
  journal = {架空日本文学論集},
  year = {2024},
  volume = {8},
  pages = {11--27},
  note = {完全合成テスト文献}
}
""",
        encoding="utf-8",
    )


def write_zotero_fixture() -> None:
    items = [
        {
            "key": "SYNLI2021",
            "version": 1,
            "library": {"type": "user", "id": 999999, "name": "Synthetic Library"},
            "data": {
                "key": "SYNLI2021",
                "version": 1,
                "itemType": "journalArticle",
                "title": "边界空间与港口叙事：虚构文本的空间组织",
                "creators": [
                    {"creatorType": "author", "firstName": "明川", "lastName": "李"}
                ],
                "publicationTitle": "跨域文学研究",
                "volume": "12",
                "pages": "33-48",
                "date": "2021",
                "language": "zh-CN",
                "DOI": "10.0000/synthetic.li.2021",
                "tags": [{"tag": "边界空间"}, {"tag": "完全合成"}],
                "collections": ["SYNTHETIC"],
            },
            "meta": {"creatorSummary": "李明川", "parsedDate": "2021"},
        },
        {
            "key": "SYNKATO24",
            "version": 1,
            "library": {"type": "user", "id": 999999, "name": "Synthetic Library"},
            "data": {
                "key": "SYNKATO24",
                "version": 1,
                "itemType": "journalArticle",
                "title": "境界空間としての霧港――移動と停滞の語り",
                "creators": [
                    {"creatorType": "author", "firstName": "遥", "lastName": "加藤"}
                ],
                "publicationTitle": "架空日本文学论集",
                "volume": "8",
                "pages": "11-27",
                "date": "2024",
                "language": "ja-JP",
                "DOI": "10.0000/synthetic.kato.2024",
                "tags": [{"tag": "境界空間"}, {"tag": "synthetic"}],
                "collections": ["SYNTHETIC"],
            },
            "meta": {"creatorSummary": "加藤遥", "parsedDate": "2024"},
        },
    ]
    (INPUT / "zotero_api_v3_fixture.json").write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def write_gold_files() -> None:
    tasks = []
    for comment in COMMENTS:
        tasks.append(
            {
                "task_id": comment["id"],
                "source_type": "word_comment",
                "source_file": "input/c_journal_with_feedback.docx",
                "source_text": comment["text"],
                "anchor_text": comment["anchor"],
                "paragraph_id": comment["paragraph_id"],
                "risk": comment["risk"],
                "requires_human_approval": True,
            }
        )
    tasks.append(
        {
            "task_id": "REV-001",
            "source_type": "tracked_change",
            "source_file": "input/c_journal_with_feedback.docx",
            "source_text": "人物始终处于被动状态 -> 人物在往返行动中持续协商归属",
            "anchor_text": "从人物行动来看",
            "paragraph_id": "KS-P011",
            "risk": "high",
            "requires_human_approval": True,
        }
    )
    for feedback in EXTERNAL_FEEDBACK:
        task = {
            "task_id": feedback["id"],
            "source_type": "chat"
            if feedback["id"].startswith("CHAT")
            else "separate_file",
            "source_file": f"input/{feedback['source']}",
            "source_text": feedback["text"],
            "anchor_text": None,
            "paragraph_id": feedback["paragraph_id"],
            "risk": feedback["risk"],
            "requires_human_approval": True,
        }
        if feedback["id"] == "CHAT-001":
            task["source_type"] = "cross_source_duplicate"
            task["duplicate_source_files"] = [
                "input/chat_feedback.txt",
                "input/c_journal_with_feedback.docx",
            ]
        tasks.append(task)
    (EXPECTED / "gold_tasks.json").write_text(
        json.dumps(tasks, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    evidence = [
        {
            "evidence_id": "EVD-001",
            "task_ids": ["CMT-001"],
            "file": "input/references/ref_01_boundary_space_zh.pdf",
            "page": 2,
            "quote": "港口空间研究主要沿着迁移、贸易记忆与城市边缘三条路径展开。",
        },
        {
            "evidence_id": "EVD-002",
            "task_ids": ["CMT-002"],
            "file": "input/references/ref_02_threshold_narrative_ja.pdf",
            "page": 1,
            "quote": "境界空間は、領域を接続するだけでなく、帰属判断を一時的に不確定にする。",
        },
        {
            "evidence_id": "EVD-003",
            "task_ids": ["CMT-003"],
            "file": "input/original/kirikou_original_horizontal.pdf",
            "page": 2,
            "quote": "霧の向こうで汽笛が一度だけ鳴り、澪は橋の中央で足を止めた。",
        },
        {
            "evidence_id": "EVD-004",
            "task_ids": ["CMT-004", "REV-001"],
            "file": "input/references/ref_03_memory_return_zh.pdf",
            "page": 2,
            "quote": "单一动作只能支持局部解释，不能独立证明人物已经完成身份转换。",
        },
        {
            "evidence_id": "EVD-005",
            "task_ids": ["EXT-002"],
            "file": "input/references/ref_04_evidence_cards_two_column.pdf",
            "page": 1,
            "quote": "证据卡片应区分原文、研究者概括与模型推论。",
        },
    ]
    (EXPECTED / "gold_evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def write_dataset_readme() -> None:
    (DATASET / "README.md").write_text(
        """# 雾港合成验收数据集

本目录中的作品、作者、教师、期刊、DOI、论点、引文和参考文献均为完全合成内容，不对应真实个人或出版物。数据集采用 CC0-1.0，仅用于 Kotonoha Scholar 的解析、检索、工作流和导出测试。

## 输入材料

- input/c_journal_draft.docx：无教师标记的初稿。
- input/c_journal_with_feedback.docx：5 条 Word 批注、1 条聊天批注、1 组修订、脚注、表格、图片、文本框和引文字段。
- input/teacher_feedback.txt：2 条独立意见。
- input/chat_feedback.txt：2 条聊天意见。
- input/proposal_draft.tex 与 synthetic_references.bib：毕业论文开题用 LaTeX 样例。
- input/references/：中文、日文和双栏的可检索 PDF。
- input/original/：横排原作 PDF、竖排图片型 PDF、PNG 及 OCR 标准答案。
- input/zotero_api_v3_fixture.json：Zotero Local/Web API v3 风格的只读测试响应。

CHAT-001 同时出现在聊天记录与 Word 批注中。解析器应识别 11 个原始反馈项，再去重为 10 个修改任务。

## 金标准

- expected/gold_tasks.json：系统应提取的 10 个任务及其来源、定位和风险。
- expected/gold_evidence.json：关键任务应召回的证据文件、页码和原文。
- manifest.json：文件哈希、结构数量和自动验证结果。

## 使用方式

运行 .venv/bin/python tools/generate_synthetic_fixtures.py 可重新生成并验证全部材料。生成器需要一个支持中日文的本机字体；可通过 KOTONOHA_CJK_FONT 指定路径。
""",
        encoding="utf-8",
    )


def create_reference_materials() -> None:
    create_text_pdf(
        REFERENCES / "ref_01_boundary_space_zh.pdf",
        title="边界空间与港口叙事：虚构文本的空间组织",
        author="李明川（虚构）",
        language="zh",
        pages=[
            [
                "摘要：本文梳理虚构港口叙事中的空间组织，并提出迁移、贸易记忆与城市边缘三个观察方向。",
                "关键词：港口；边界空间；迁移；合成测试",
                "本文全部内容由软件测试生成，不构成真实学术来源。",
            ],
            [
                "二、研究路径",
                "港口空间研究主要沿着迁移、贸易记忆与城市边缘三条路径展开。",
                "已有讨论常把港口视为出发点或背景，较少比较人物在车站、桥与港湾中的动作差异。",
                "因此，明确研究空白时，应先说明三个路径已有何种结论，再指出文本动作层面的不足。",
            ],
            [
                "三、分析建议",
                "研究者需要记录人物的移动方向、停顿位置、视线变化和相关叙述时态。",
                "空间功能只能在具体文本证据与对照材料支持下提出，不能从地名直接推导。",
            ],
        ],
    )
    create_text_pdf(
        REFERENCES / "ref_02_threshold_narrative_ja.pdf",
        title="境界空間としての霧港",
        author="加藤遥（架空）",
        language="ja",
        pages=[
            [
                "要旨　本稿は架空作品における港、橋、駅の機能を比較する。",
                "境界空間は、領域を接続するだけでなく、帰属判断を一時的に不確定にする。",
                "単なる通過点との違いは、人物が立ち止まり、選択を再検討する点にある。",
            ],
            [
                "二　移動と停滞",
                "橋の中央での停滞は、出発と帰還のどちらにも確定しない時間を作る。",
                "この判断には動詞、視線、音の反復を同時に確認する必要がある。",
            ],
            [
                "三　結論",
                "一つの作品から日本文学全体の法則を導くことはできない。",
                "結論は対象作品と比較範囲に限定されるべきである。",
            ],
        ],
    )
    create_text_pdf(
        REFERENCES / "ref_03_memory_return_zh.pdf",
        title="记忆装置与往返叙事",
        author="周岚（虚构）",
        language="zh",
        pages=[
            [
                "本文分析声音、道路和水面如何使过去事件重新进入当前叙述。",
                "重复出现的声音不是固定象征，其功能会随人物所处位置改变。",
            ],
            [
                "解释强度",
                "单一动作只能支持局部解释，不能独立证明人物已经完成身份转换。",
                "较稳妥的表述是“这一细节提示”或“与其他证据共同支持”。",
                "若要讨论身份协商，应比较人物此前与此后的选择。",
            ],
        ],
    )
    create_two_column_pdf(REFERENCES / "ref_04_evidence_cards_two_column.pdf")
    create_text_pdf(
        ORIGINAL / "kirikou_original_horizontal.pdf",
        title="霧港紀事（合成原作）",
        author="青山遥（架空）",
        language="ja",
        pages=[
            [
                "第一章　驛",
                "澪は夕方の列車を降りた。ホームには誰もいなかった。",
                "古い時計の音だけが、霧の中から聞こえていた。",
            ],
            [
                "第二章　橋",
                "霧の向こうで汽笛が一度だけ鳴り、澪は橋の中央で足を止めた。",
                "戻る道も港へ進む道も、同じ白さの中に消えていた。",
                "澪は欄干に触れ、次の汽笛を待たずに歩き始めた。",
            ],
            [
                "第三章　港",
                "港の燈は水面で細く揺れた。",
                "澪は汽笛が記憶ではなく、今ここで鳴っていることを知った。",
            ],
        ],
    )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inspect_docx(path: Path) -> dict[str, int]:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        document = etree.fromstring(archive.read("word/document.xml"))
        comments = (
            etree.fromstring(archive.read("word/comments.xml"))
            if "word/comments.xml" in names
            else None
        )
        return {
            "comments": len(comments.xpath(".//w:comment", namespaces={"w": W_NS}))
            if comments is not None
            else 0,
            "insertions": len(document.xpath(".//w:ins", namespaces={"w": W_NS})),
            "deletions": len(document.xpath(".//w:del", namespaces={"w": W_NS})),
            "tables": len(document.xpath(".//w:tbl", namespaces={"w": W_NS})),
            "text_boxes": len(
                document.xpath(".//w:txbxContent", namespaces={"w": W_NS})
            ),
            "citation_fields": len(
                document.xpath(".//w:fldSimple", namespaces={"w": W_NS})
            ),
            "footnotes": 1 if "word/footnotes.xml" in names else 0,
            "images": len([name for name in names if name.startswith("word/media/")]),
        }


def validate_and_write_manifest(font_path: Path) -> dict:
    feedback_doc = INPUT / "c_journal_with_feedback.docx"
    draft_doc = INPUT / "c_journal_draft.docx"
    feedback_counts = inspect_docx(feedback_doc)
    draft_counts = inspect_docx(draft_doc)
    expected_feedback = {
        "comments": 6,
        "insertions": 1,
        "deletions": 1,
        "tables": 1,
        "text_boxes": 1,
        "citation_fields": 1,
        "footnotes": 1,
        "images": 1,
    }
    if feedback_counts != expected_feedback:
        raise AssertionError(f"DOCX structure mismatch: {feedback_counts}")
    if (
        draft_counts["comments"] != 0
        or draft_counts["insertions"] != 0
        or draft_counts["deletions"] != 0
    ):
        raise AssertionError(
            f"Draft unexpectedly contains feedback markup: {draft_counts}"
        )

    pdf_checks = {}
    for pdf_path in sorted(DATASET.rglob("*.pdf")):
        reader = PdfReader(str(pdf_path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        pdf_checks[str(pdf_path.relative_to(DATASET))] = {
            "pages": len(reader.pages),
            "extractable_characters": len(text.strip()),
        }
    if (
        pdf_checks["input/original/kirikou_vertical_scan.pdf"]["extractable_characters"]
        != 0
    ):
        raise AssertionError("Vertical scan must remain image-only")
    for name, check in pdf_checks.items():
        if (
            name != "input/original/kirikou_vertical_scan.pdf"
            and check["extractable_characters"] < 20
        ):
            raise AssertionError(f"Expected selectable text in {name}: {check}")

    tasks = json.loads((EXPECTED / "gold_tasks.json").read_text(encoding="utf-8"))
    evidence = json.loads((EXPECTED / "gold_evidence.json").read_text(encoding="utf-8"))
    if len(tasks) != 10:
        raise AssertionError(f"Expected 10 gold tasks, found {len(tasks)}")
    if len(evidence) != 5:
        raise AssertionError(f"Expected 5 gold evidence records, found {len(evidence)}")
    evidence_checks = {}
    for item in evidence:
        reader = PdfReader(str(DATASET / item["file"]))
        page_text = reader.pages[item["page"] - 1].extract_text() or ""
        found = "".join(item["quote"].split()) in "".join(page_text.split())
        evidence_checks[item["evidence_id"]] = found
        if not found:
            raise AssertionError(
                f"Gold quote {item['evidence_id']} not found on page {item['page']}"
            )

    files = []
    for path in sorted(DATASET.rglob("*")):
        if not path.is_file() or path.name == "manifest.json":
            continue
        files.append(
            {
                "path": str(path.relative_to(DATASET)),
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
        )
    manifest = {
        "dataset_id": "kotonoha-synthetic-kirikou-v1",
        "generated_at": FIXED_TIME.isoformat(),
        "license": "CC0-1.0",
        "all_content_is_synthetic": True,
        "font_used_for_raster_assets": str(font_path),
        "expected": {
            "raw_feedback_items": 11,
            "gold_tasks": 10,
            "gold_evidence": 5,
            "feedback_docx_structure": expected_feedback,
        },
        "pdf_checks": pdf_checks,
        "evidence_checks": evidence_checks,
        "files": files,
    }
    (DATASET / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    ensure_dirs()
    font_path = find_cjk_font()
    register_pdf_fonts()
    write_text_inputs()
    write_zotero_fixture()
    create_reference_materials()
    create_vertical_scan(font_path)
    build_article(INPUT / "c_journal_draft.docx", font_path, feedback=False)
    build_article(INPUT / "c_journal_with_feedback.docx", font_path, feedback=True)
    write_gold_files()
    write_dataset_readme()
    manifest = validate_and_write_manifest(font_path)
    print(
        json.dumps(
            {
                "dataset": manifest["dataset_id"],
                "files": len(manifest["files"]) + 1,
                "gold_tasks": manifest["expected"]["gold_tasks"],
                "gold_evidence": manifest["expected"]["gold_evidence"],
                "feedback_docx": manifest["expected"]["feedback_docx_structure"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
