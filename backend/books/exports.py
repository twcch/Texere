"""作者稿件下載：只輸出章節正文，不帶創作提示與帳務資料。"""
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.api import api_error
from core.texts import site_text

from .manuscript_docx import DOCX_TYPE, docx_manuscript
from .models import Chapter
from .utils import own_book


def _heading(value):
    return " ".join(value.splitlines())


def _markdown_text(value):
    """正文是純文字；跳脫 Markdown 語法與 HTML，避免下載後變成連結或標記。"""
    value = re.sub(r"([\\`*_{}\[\]()#+\-.!|~=])", r"\\\1", value)
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _filename(title, extension):
    title = "".join(char for char in title if not unicodedata.category(char).startswith("C"))
    title = re.sub(r'[\\/:*?"<>|]', "_", title).strip(" .")[:100]
    return f"{title or 'manuscript'}-稿件.{extension}"


def _chapter_parts(chapter) -> tuple[str, str]:
    """一章的標題與正文；草稿在標題上註明，還沒有內容的章節以說明文字代替。"""
    heading = f"{_heading(chapter.display_no)}　{_heading(chapter.title)}"
    if chapter.status == Chapter.Status.DRAFT:
        heading += f"（{_heading(site_text('book.export_draft'))}）"
    return heading, chapter.content or site_text("book.export_empty")


def _plain_text(book, chapters) -> str:
    sections = [_heading(book.title)]
    sections += [heading + "\n\n" + content for heading, content in map(_chapter_parts, chapters)]
    return "\n\n".join(sections) + "\n"


def _markdown(book, chapters) -> str:
    sections = ["# " + _markdown_text(_heading(book.title))]
    sections += [
        "## " + _markdown_text(heading) + "\n\n" + _markdown_text(content)
        for heading, content in map(_chapter_parts, chapters)
    ]
    return "\n\n".join(sections) + "\n"


@dataclass(frozen=True)
class ExportFormat:
    """一種下載格式：回應的內容類型，以及把作品與章節轉成檔案內容的方法。"""

    content_type: str
    render: Callable


# 鍵同時是網址上的 format 參數與下載檔的副檔名。
FORMATS = {
    "txt": ExportFormat("text/plain; charset=utf-8", _plain_text),
    "md": ExportFormat("text/markdown; charset=utf-8", _markdown),
    "docx": ExportFormat(DOCX_TYPE, docx_manuscript),
}


@never_cache
@login_required
@require_GET
def export_book(request, book_id):
    """下載當下稿件快照；只有作者本人能匯出，閱讀權不等於匯出權限。"""
    file_format = request.GET.get("format", "txt")
    export = FORMATS.get(file_format)
    # 在同一筆交易重查權限並取齊書名、章名、狀態與正文。排版及壓縮前先釋放 SQLite 寫入權。
    with transaction.atomic():
        book = own_book(request, book_id)
        if export is None:
            return api_error("invalid_format", site_text("book.export_invalid_format"), 400)
        chapters = list(
            book.chapters.only("book", "order", "title", "content", "status").order_by("order")
        )
    if any(chapter.status == Chapter.Status.GENERATING for chapter in chapters):
        return api_error("generating", site_text("book.export_generating"), 409)
    response = HttpResponse(export.render(book, chapters), content_type=export.content_type)
    filename = _filename(book.title, file_format)
    response["Content-Disposition"] = content_disposition_header(True, filename)
    response["X-Content-Type-Options"] = "nosniff"
    return response
