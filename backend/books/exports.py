"""作者稿件下載：只輸出章節正文，不帶創作提示與帳務資料。"""
import re
import unicodedata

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


def _manuscript(book, chapters, file_format):
    markdown = file_format == "md"
    title = _heading(book.title)
    sections = ["# " + _markdown_text(title) if markdown else title]
    for chapter in chapters:
        heading = f"{_heading(chapter.display_no)}　{_heading(chapter.title)}"
        if chapter.status == Chapter.Status.DRAFT:
            heading += f"（{_heading(site_text('book.export_draft'))}）"
        content = chapter.content or site_text("book.export_empty")
        if markdown:
            sections.append("## " + _markdown_text(heading) + "\n\n" + _markdown_text(content))
        else:
            sections.append(heading + "\n\n" + content)
    return "\n\n".join(sections) + "\n"


@never_cache
@login_required
@require_GET
@transaction.atomic
def export_book(request, book_id):
    """下載當下稿件快照；只有作者本人能匯出，閱讀權不等於匯出權限。"""
    book = own_book(request, book_id)
    file_format = request.GET.get("format", "txt")
    if file_format not in ("txt", "md", "docx"):
        return api_error("invalid_format", site_text("book.export_invalid_format"), 400)
    # 一次取回狀態與正文，以同一份查詢快照驗證；不先查狀態再取可能變動的正文。
    chapters = list(book.chapters.only("book", "order", "title", "content", "status").order_by("order"))
    if any(chapter.status == Chapter.Status.GENERATING for chapter in chapters):
        return api_error("generating", site_text("book.export_generating"), 409)
    if file_format == "docx":
        response = HttpResponse(docx_manuscript(book, chapters), content_type=DOCX_TYPE)
    else:
        content_type = "text/markdown" if file_format == "md" else "text/plain"
        response = HttpResponse(
            _manuscript(book, chapters, file_format), content_type=f"{content_type}; charset=utf-8",
        )
    response["Content-Disposition"] = content_disposition_header(True, _filename(book.title, file_format))
    response["X-Content-Type-Options"] = "nosniff"
    return response
