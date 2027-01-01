"""純文字稿件的 DOCX 封裝；使用標準函式庫，不解析作者文字為 HTML。"""
import re
from html import escape
from io import BufferedWriter, BytesIO
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZIP_DEFLATED, ZipFile

from .manuscript import heading_text, manuscript_chapters

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _word(parent, tag, **attrs):
    return SubElement(parent, f"{{{WORD_NS}}}{tag}", {
        f"{{{WORD_NS}}}{key}": str(value) for key, value in attrs.items()
    })


# XML 1.0 不接受 NUL、孤立 surrogate 等；明確替換，避免產生損毀的下載。
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _paragraph(text, style="Normal", page_break=False):
    # 樣式是固定值。作者及後台的文字一律先清理、跳脫，再插入 Word 的定位字元。
    safe = escape(_NOT_XML.sub("\ufffd", text), quote=False)
    runs = safe.replace("\t", '</w:t></w:r><w:r><w:tab/><w:t xml:space="preserve">')
    page = "<w:pageBreakBefore/>" if page_break else ""
    return (
        f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{page}</w:pPr>'
        f'<w:r><w:t xml:space="preserve">{runs}</w:t></w:r></w:p>'
    ).encode()


def _styles():
    styles = Element(f"{{{WORD_NS}}}styles")
    for name, size in (("Normal", 24), ("Title", 48), ("Heading1", 32)):
        style = _word(styles, "style", type="paragraph", styleId=name)
        if name == "Normal":
            style.set(f"{{{WORD_NS}}}default", "1")
        _word(style, "name", val="heading 1" if name == "Heading1" else name)
        if name != "Normal":
            _word(style, "basedOn", val="Normal")
            _word(style, "next", val="Normal")
        paragraph = _word(style, "pPr")
        _word(paragraph, "spacing", after=160 if name == "Normal" else 240, line=360, lineRule="auto")
        if name != "Normal":
            _word(paragraph, "keepNext")
            _word(paragraph, "keepLines")
        if name == "Heading1":
            _word(paragraph, "outlineLvl", val=0)
        run = _word(style, "rPr")
        _word(run, "rFonts", ascii="Times New Roman", hAnsi="Times New Roman", eastAsia="Songti TC")
        _word(run, "sz", val=size)
        _word(run, "szCs", val=size)
        _word(run, "color", val="000000")
        _word(run, "lang", val="en-US", eastAsia="zh-TW")
        if name != "Normal":
            _word(run, "b")
    return styles


def _document(book, chapters):
    """word/document.xml：書名、各章標題與逐行正文，第二章起每章另起一頁。"""
    yield f'<?xml version="1.0" encoding="utf-8"?><w:document xmlns:w="{WORD_NS}"><w:body>'.encode()
    yield _paragraph(heading_text(book.title), "Title")
    for index, (heading, content) in enumerate(manuscript_chapters(chapters)):
        yield _paragraph(heading, "Heading1", page_break=index > 0)
        for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            yield _paragraph(line)
    yield (
        b'<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
        b'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        b'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>'
    )


def _content_types():
    content_types = Element(f"{{{CONTENT_NS}}}Types")
    SubElement(
        content_types, f"{{{CONTENT_NS}}}Default",
        Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml",
    )
    SubElement(
        content_types, f"{{{CONTENT_NS}}}Default", Extension="xml", ContentType="application/xml",
    )
    word_type = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    for part, kind in (("document", "document.main"), ("styles", "styles")):
        SubElement(
            content_types, f"{{{CONTENT_NS}}}Override",
            PartName=f"/word/{part}.xml", ContentType=f"{word_type}.{kind}+xml",
        )
    return content_types


def _relationship(kind, target):
    """只指向一個檔案的 .rels。"""
    relationships = Element(f"{{{REL_NS}}}Relationships")
    SubElement(
        relationships, f"{{{REL_NS}}}Relationship",
        Id="rId1", Type=OFFICE_REL + kind, Target=target,
    )
    return relationships


def docx_manuscript(book, chapters):
    """以可編輯的 Title／Heading 1／Normal 樣式輸出有序章節快照。"""
    parts = {
        "[Content_Types].xml": _content_types(),
        "_rels/.rels": _relationship("officeDocument", "word/document.xml"),
        "word/_rels/document.xml.rels": _relationship("styles", "styles.xml"),
        "word/styles.xml": _styles(),
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        for path, tree in parts.items():
            package.writestr(path, tostring(tree, encoding="utf-8", xml_declaration=True))
        # 直接把段落送進壓縮器，只保留固定大小的寫入緩衝區。
        with package.open("word/document.xml", "w") as part, BufferedWriter(part, 65536) as stream:
            stream.writelines(_document(book, chapters))
    return output.getvalue()
