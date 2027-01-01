"""各種稿件格式共用的純文字章節快照。"""
from functools import partial

from core.models import SiteText
from core.texts import format_site_text

from .models import Chapter


def heading_text(value):
    return " ".join(value.splitlines())


def manuscript_chapters(chapters):
    """同一次匯出的章次、草稿標記與空章說明用同一版文案。"""
    site_text = partial(format_site_text, SiteText.all_texts())
    draft = heading_text(site_text("book.export_draft"))
    empty = site_text("book.export_empty")
    for chapter in chapters:
        number = heading_text(chapter.format_number(site_text))
        heading = f"{number}　{heading_text(chapter.title)}"
        if chapter.status == Chapter.Status.DRAFT:
            heading += f"（{draft}）"
        yield heading, chapter.content or empty
