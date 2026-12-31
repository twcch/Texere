"""可供匿名閱讀與搜尋引擎發現的作品介紹，不載入章節正文。"""

from urllib.parse import urlencode

from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .chapter_publication import PUBLISHED_METADATA_FIELDS, as_published_chapter
from .models import Book, Genre
from .navigation import append_journey, journey_context, reader_return_url
from .reader_models import BookBookmark


def table_of_contents(book):
    """已發布章節的目錄：只有章名、章次與字數，不取正文。

    順手把章數與總字數記在作品上，書卡與標題列要顯示統計時不必再查一次章節。
    """
    chapters = [
        as_published_chapter(chapter, include_content=False)
        for chapter in book.published_chapters().only(
            "pk", "book_id", "order", *PUBLISHED_METADATA_FIELDS,
        )
    ]
    book._done_count = len(chapters)
    book._total_words = sum(chapter.word_count for chapter in chapters)
    book._publication_stats = True
    return chapters


def publication_context(book_id):
    """只取公開作品、署名與完成章節的目錄，固定兩次查詢。

    此頁是匿名可見的出版資料，作者及 staff 也不能用此入口公開私人、
    年齡限制或尚無完成章節的作品。正文、提示、會員私人資料都不讀取。
    """
    book = get_object_or_404(
        Book.objects.filter(is_public=True, owner__is_active=True)
        .exclude(genre__in=Genre.objects.age_restricted())
        .select_related("owner", "genre")
        .only(
            "pk", "title", "blurb", "owner_id", "genre_id", "is_public",
            "is_finished", "created_at", "updated_at",
            "cover_key", "default_cover_key", "cover_image",
            "owner__id", "owner__username", "owner__pen_name", "owner__is_active",
            "genre__id", "genre__name", "genre__is_age_restricted",
        ),
        pk=book_id,
    )
    chapters = table_of_contents(book)
    if not chapters:
        raise Http404
    chapter_entries = [
        {
            "chapter": chapter,
            "index": index,
            "url": reverse("books:reader_chapter", args=[book.pk, index]),
        }
        for index, chapter in enumerate(chapters, start=1)
    ]
    return {
        "book": book,
        "chapters": chapters,
        "chapter_entries": chapter_entries,
        "first_chapter_url": chapter_entries[0]["url"],
        "publication_updated_at": max(
            book.updated_at, *(chapter.updated_at for chapter in chapters),
        ),
    }


@require_safe
@never_cache
def book_detail(request, book_id):
    """作品介紹與完成章節目錄，正文授權仍由既有閱讀器處理。"""
    context = publication_context(book_id)
    book = context["book"]
    return_url = reader_return_url(request.GET.get("return_to", ""))
    context["reader_return_url"] = return_url
    context.update(journey_context(request, seed_book=book))
    # 章節連結帶著訪客的來源走：讀完能回到原本的清單，或接回先前在讀的作品。
    journey_query = context["journey_query"] if request.GET.get("return_book") else ""
    for entry in context["chapter_entries"]:
        if return_url:
            entry["url"] += "?" + urlencode({"return_to": return_url})
        entry["url"] = append_journey(entry["url"], journey_query)
    context["first_chapter_url"] = context["chapter_entries"][0]["url"]
    context["publication_tags"] = list(book.tag_links.filter(book__owner__is_active=True).select_related("tag"))
    context["is_bookmarked"] = request.user.is_authenticated and BookBookmark.objects.filter(
        user=request.user, book=book,
    ).exists()
    return render(request, "books/detail.html", context)
