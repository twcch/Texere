"""公開作品介紹連結；沿用書列預載的分類與完成章數。"""

from urllib.parse import quote, urlencode

from django import template
from django.urls import reverse

from books.age_access import genre_is_restricted
from books.navigation import append_journey, reader_return_url

register = template.Library()


@register.filter
def public_overview_url(book, chapters=None):
    """私人、限制級與無正文作品不產生會回 404 的介紹頁連結。"""
    if not book or not book.is_public or genre_is_restricted(book.genre):
        return ""
    count = len(chapters) if chapters is not None else (
        book.done_count if getattr(book, "_publication_stats", False) else book.published_chapters().count()
    )
    if not count:
        return ""
    return reverse("books:book_detail", args=[book.pk])


@register.simple_tag(takes_context=True)
def catalog_book_url(context, book, overview=False):
    """所有卡片入口帶相同的已知站內來源，不把任意網址延續到閱讀器。"""
    url = public_overview_url(book) if overview else ""
    url = url or reverse("books:reader", args=[book.pk])
    request = context.get("request")
    source = reader_return_url(request.get_full_path()) if request else ""
    url += "?" + urlencode({"return_to": source}) if source else ""
    return append_journey(url, context.get("journey_query", ""))


@register.simple_tag(takes_context=True)
def reader_links(context):
    """目錄、跳章選單與前後章共用的網址；長篇作品只算一次，不在每處各解一次。

    from 與 return_to 沿用閱讀 view 已驗證的來源，欄位順序與跳脫方式維持原本的連結。
    """
    chapters, current = context.get("chapters") or [], context.get("current")
    query = "?from=mine" if context.get("from_mine") else ""
    if context.get("reader_return_url"):
        query += ("&" if query else "?") + "return_to=" + quote(context["reader_return_url"])
    urls = [
        reverse("books:reader_chapter", args=[context["book"].pk, number]) + query
        for number in range(1, len(chapters) + 1)
    ]
    return {
        "chapters": list(zip(chapters, urls)),
        "previous": urls[current - 2] if urls and current > 1 else "",
        "next": urls[current] if urls and current < len(urls) else "",
    }
