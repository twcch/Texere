"""讀者收藏、閱讀書櫃及續讀端點；不經過作者專用的創作 API。"""
import math
from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import F, OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.api import api_error, clean_id, json_body
from core.redirects import redirect_back
from core.texts import site_text

from .age_access import enforce_book_access
from .catalog import BOOK_CARD_FIELDS
from .chapter_publication import PUBLISHED_METADATA_FIELDS, as_published_chapter, published_number
from .models import Book
from .reader_models import BookBookmark, ReadingActivity, ReadingProgress
from .reading_calendar import calendar_context


def _book(request, book_id):
    # 寫入端點進入 IMMEDIATE 交易後才讀作品與分類，先確認本人／公開，再檢查年齡。
    queryset = (
        Book.objects.readable_by(request.user).with_published_chapter()
        .select_related("genre").only("pk", "genre_id", "genre__name", "genre__is_age_restricted")
    )
    if "X-Reading-Version" in request.headers:
        # 與授權一併讀取最近一次同步時間，寫入交易內不會被另一台裝置插隊。
        version = _readable_progress(request.user).filter(book_id=OuterRef("pk")).order_by()
        queryset = queryset.annotate(progress_version=Subquery(version.values("updated_at")[:1]))
    book = get_object_or_404(queryset, pk=book_id)
    enforce_book_access(book, request.user)
    return book


def _version_conflict(request, book):
    """舊客戶端未帶版本時維持原有行為。前次沒有可讀進度時，新客戶端送 empty。"""
    expected = request.headers.get("X-Reading-Version")
    if expected is None:
        return False
    return expected != (book.progress_version.isoformat() if book.progress_version else "empty")


def _chapter_url(book_id, number, *, resume=False):
    url = reverse("books:reader_chapter", args=[book_id, number])
    return url + "?resume=1" if resume else url


def reader_context(book, user):
    """由正式 reader view 注入；匿名不查收藏，也不啟用會員同步。"""
    member = bool(user.is_authenticated)
    return {
        "is_bookmarked": member and BookBookmark.objects.filter(user=user, book=book).exists(),
        "reading_sync_enabled": member,
        "reading_progress_url": reverse("api:reading_progress", args=[book.pk]) if member else "",
    }


def _readable_progress(user):
    """先排除失效章節，讓分頁和續讀卡片共用相同資格。"""
    return ReadingProgress.objects.filter(
        user=user, chapter__published_at__isnull=False, chapter__book_id=F("book_id"),
    )


@login_required
@require_POST
@transaction.atomic
def set_bookmark(request, book_id):
    book = _book(request, book_id)
    state = request.POST.get("bookmarked")
    if state not in {"0", "1"}:
        return api_error("invalid_bookmark", site_text("reader_library.invalid_bookmark"), 400)
    if state == "1":
        BookBookmark.objects.get_or_create(user=request.user, book=book)
    else:
        BookBookmark.objects.filter(user=request.user, book=book).delete()
    messages.success(request, site_text("reader_library.bookmarked" if state == "1" else "reader_library.unbookmarked"))
    return redirect_back(request, reverse("books:reading_library"))


@login_required
@never_cache
@require_GET
def reading_library(request):
    if request.GET.get("tab") == "calendar":
        return render(request, "reading_library.html", calendar_context(request))
    tab = "recent" if request.GET.get("tab") == "recent" else "bookmarks"
    progress = _readable_progress(request.user)
    paginator = Paginator(_library_books(request.user, tab, progress), 12)
    page = paginator.get_page(request.GET.get("page"))
    cards = _reading_cards(list(page.object_list), progress)
    if tab == "recent":
        cards = [card for card in cards if card["has_progress"]]
    return render(request, "reading_library.html", {
        "reading_cards": cards, "reading_tab": tab, "page_obj": page,
        "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": "tab=" + tab,
    })


def _library_books(user, tab, progress):
    """書櫃兩個分頁各自要列的作品：最近閱讀照閱讀時間排，收藏照收藏時間排。"""
    books = (
        Book.objects.for_age(user).readable_by(user)
        .with_published_stats().select_related("owner", "genre").only(*BOOK_CARD_FIELDS)
    )
    if tab == "recent":
        # _readable_progress 已確認章節發布且屬於該書，每人每書唯一，沿用同一筆進度排序。
        return books.filter(reading_progresses__in=progress).order_by("-reading_progresses__updated_at", "-pk")
    return books.with_published_chapter().filter(reader_bookmarks__user=user).order_by(
        "-reader_bookmarks__created_at", "-pk",
    )


def _reading_cards(books, progress):
    """每部作品一張卡片，附上讀到哪一章。

    每部作品只載入實際續讀的章節；章次由所有發布章節計數。
    資料回傳量隨本頁作品數有界，不隨各作品的章節總數增加。
    """
    latest = {
        row.book_id: row
        for row in progress.filter(book_id__in=[book.pk for book in books]).annotate(
            _chapter_number=published_number("book_id", "chapter__order"),
        ).select_related("chapter").only(
            "book_id", "chapter_id", "ratio", "updated_at", "chapter__book_id", "chapter__order",
            *("chapter__" + field for field in PUBLISHED_METADATA_FIELDS),
        )
    }
    return [_reading_card(book, latest.get(book.pk)) for book in books]


def _reading_card(book, progress):
    chapter = as_published_chapter(progress.chapter, include_content=False) if progress else None
    number = progress._chapter_number if progress else None
    return {
        "book": book,
        "chapter": chapter,
        "ratio_percent": round(progress.ratio * 100) if chapter else None,
        "read_at": progress.updated_at if chapter else None,
        "read_url": (
            _chapter_url(book.pk, number, resume=True) if number
            else reverse("books:reader", args=[book.pk])
        ),
        "has_progress": bool(chapter),
    }


@dataclass(frozen=True)
class _ReadingPosition:
    """閱讀器回報的位置：讀到哪一章的幾成。"""

    chapter_id: int
    ratio: float

    @classmethod
    def parse(cls, body):
        """只收剛好這兩個欄位；比例要是 0 到 1 之間的有限數字，布林不算數字。不合格回 None。"""
        chapter_id, ratio = clean_id(body.get("chapterId")), body.get("ratio")
        if set(body) != {"chapterId", "ratio"} or not chapter_id or chapter_id < 0:
            return None
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
            return None
        if not 0 <= ratio <= 1 or not math.isfinite(ratio):
            return None
        return cls(chapter_id, float(ratio))


def _progress_data(progress, number):
    return {
        "chapterId": str(progress.chapter_id), "ratio": progress.ratio,
        "updatedAt": progress.updated_at.isoformat(), "url": _chapter_url(progress.book_id, number),
    }


def _load_progress(request, book_id):
    """首次同步才回傳全部可讀章節 ID，讓瀏覽器剔除已失效的本機位置。"""
    book = _book(request, book_id)
    progress = ReadingProgress.objects.filter(user=request.user, book=book).first()
    readable = []
    result = None
    ids = book.published_chapters().values_list("pk", flat=True)
    for number, chapter_id in enumerate(ids.iterator(), start=1):
        readable.append(str(chapter_id))
        if progress and progress.chapter_id == chapter_id:
            result = _progress_data(progress, number)
    return JsonResponse({"progress": result, "chapterIds": readable})


def _save_progress(request, book_id):
    position = _ReadingPosition.parse(json_body(request))
    with transaction.atomic():
        book = _book(request, book_id)
        if position is None:
            return api_error(
                "invalid_reading_progress", site_text("reader_library.invalid_progress"), 400,
            )
        # 只取當前章節的公開章次，略過中間的草稿，不把全書目錄帶回應用程式。
        chapter = get_object_or_404(
            book.published_chapters().only("pk", "book_id").annotate(number=published_number()),
            pk=position.chapter_id,
        )
        if _version_conflict(request, book):
            return api_error("reading_progress_conflict", site_text("reader.sync_conflict"), 409)
        # 依會員與作品的唯一限制一次新增或更新，頻繁同步時省去每次先查舊進度的往返。
        progress = ReadingProgress(user=request.user, book=book, chapter=chapter, ratio=position.ratio)
        ReadingProgress.objects.bulk_create(
            [progress], update_conflicts=True, unique_fields=["user", "book"],
            update_fields=["chapter", "ratio", "updated_at"],
        )
        if position.ratio > 0:
            ReadingActivity.objects.bulk_create([
                ReadingActivity(user=request.user, chapter=chapter, day=timezone.localdate(progress.updated_at)),
            ], ignore_conflicts=True)
    return JsonResponse({"progress": _progress_data(progress, chapter.number)})


@transaction.atomic
def _clear_progress(request, book_id):
    book = _book(request, book_id)
    if _version_conflict(request, book):
        return api_error("reading_progress_conflict", site_text("reader.sync_conflict"), 409)
    ReadingProgress.objects.filter(user=request.user, book=book).delete()
    ReadingActivity.objects.filter(user=request.user, chapter__book=book).delete()
    return JsonResponse({"progress": None})


_PROGRESS_HANDLERS = {"GET": _load_progress, "PUT": _save_progress, "DELETE": _clear_progress}


@never_cache
def reading_progress(request, book_id):
    if not request.user.is_authenticated:
        return api_error("login_required", site_text("reader_library.login_required"), 401)
    handler = _PROGRESS_HANDLERS.get(request.method)
    if handler is None:
        return api_error("method_not_allowed", site_text("reader_library.method_not_allowed"), 405)
    return handler(request, book_id)
