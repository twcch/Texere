"""讀者收藏、閱讀書櫃及續讀端點；不經過作者專用的創作 API。"""
import math

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.api import api_error, clean_id, json_body
from core.texts import site_text

from .age_access import enforce_book_access
from .chapter_publication import PUBLISHED_METADATA_FIELDS, as_published_chapter
from .models import Book, Chapter
from .reader_models import BookBookmark, ReadingProgress


def _visible_books(user):
    return Book.objects.for_age(user).filter(owner__is_active=True).filter(
        Q(is_public=True) | Q(owner_id=user.pk),
    ).filter(Exists(Chapter.objects.published().filter(book_id=OuterRef("pk"))))


def _book(request, book_id, *, lock=False):
    # 私人作品先判擁有者，避免透過年齡錯誤得知別人的私人作品存在。
    # 先查本人／公開，再檢查年齡；年齡錯誤契約由 enforce_book_access 保持。
    queryset = Book.objects.select_related("owner", "genre").filter(owner__is_active=True).filter(
        Exists(Chapter.objects.published().filter(book_id=OuterRef("pk"))),
    )
    if lock:
        # 只鎖作品列：分類可為空，PostgreSQL 不允許 FOR UPDATE 套用在外連接可為空的一側。
        queryset = queryset.select_for_update(of=("self",))
    book = get_object_or_404(queryset.filter(Q(is_public=True) | Q(owner_id=request.user.pk)), pk=book_id)
    enforce_book_access(book, request.user)
    return book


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
    destination = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        destination, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        destination = reverse("books:reading_library")
    return redirect(destination)


@login_required
@never_cache
@require_GET
def reading_library(request):
    tab = "recent" if request.GET.get("tab") == "recent" else "bookmarks"
    books = _visible_books(request.user).with_published_stats().select_related("owner", "genre").defer("global_prompt")
    valid = _readable_progress(request.user)
    if tab == "recent":
        books = books.filter(pk__in=valid.values("book_id")).annotate(
            _read_at=Subquery(valid.filter(book_id=OuterRef("pk")).values("updated_at")[:1]),
        ).order_by("-_read_at", "-pk")
    else:
        books = books.filter(reader_bookmarks__user=request.user).order_by("-reader_bookmarks__created_at", "-pk")
    paginator = Paginator(books, 12)
    page = paginator.get_page(request.GET.get("page"))
    books = list(page.object_list)
    ids = [book.pk for book in books]
    # 每部作品只載入實際續讀的章節；章次由所有發布章節計數。
    # 資料回傳量隨本頁作品數有界，不隨各作品的章節總數增加。
    chapter_number = Chapter.objects.published().filter(
        book_id=OuterRef("book_id"), order__lte=OuterRef("chapter__order"),
    ).order_by().values("book_id").annotate(number=Count("pk")).values("number")
    progresses = {row.book_id: row for row in valid.filter(book_id__in=ids).annotate(
        _chapter_number=Subquery(chapter_number),
    ).select_related("chapter").only(
        "book_id", "chapter_id", "ratio", "updated_at", "chapter__book_id", "chapter__order",
        *("chapter__" + field for field in PUBLISHED_METADATA_FIELDS),
    )}
    cards = []
    for book in books:
        progress = progresses.get(book.pk)
        progress_chapter = as_published_chapter(progress.chapter, include_content=False) if progress else None
        number = progress._chapter_number if progress else None
        if tab == "recent" and not progress_chapter:
            continue
        cards.append({
            "book": book, "chapter": progress_chapter,
            "ratio_percent": round(progress.ratio * 100) if progress_chapter else None,
            "read_at": progress.updated_at if progress_chapter else None,
            "read_url": _chapter_url(book.pk, number, resume=True) if number else reverse("books:reader", args=[book.pk]),
            "has_progress": bool(progress_chapter),
        })
    return render(request, "reading_library.html", {
        "reading_cards": cards, "reading_tab": tab, "page_obj": page,
        "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": "tab=" + tab,
    })


def _snapshot(book, progress):
    """以目前完成章次重解進度；不讀取任何章節正文。"""
    chapters = list(Chapter.objects.published().filter(book=book).only("pk", "order").order_by("order"))
    readable = []
    result = None
    for number, chapter in enumerate(chapters, start=1):
        readable.append(str(chapter.pk))
        if progress and progress.chapter_id == chapter.pk:
            result = {
                "chapterId": str(chapter.pk), "ratio": progress.ratio,
                "updatedAt": progress.updated_at.isoformat(), "url": _chapter_url(book.pk, number),
            }
    return {"progress": result, "chapterIds": readable}


@never_cache
def reading_progress(request, book_id):
    if not request.user.is_authenticated:
        return api_error("login_required", site_text("reader_library.login_required"), 401)
    if request.method not in {"GET", "PUT", "DELETE"}:
        return api_error("method_not_allowed", site_text("reader_library.method_not_allowed"), 405)
    if request.method == "GET":
        book = _book(request, book_id)
        progress = ReadingProgress.objects.filter(user=request.user, book=book).first()
        return JsonResponse(_snapshot(book, progress))
    with transaction.atomic():
        book = _book(request, book_id, lock=True)
        if request.method == "DELETE":
            ReadingProgress.objects.filter(user=request.user, book=book).delete()
            return JsonResponse({"progress": None})
        body = json_body(request)
        chapter_id, ratio = clean_id(body.get("chapterId")), body.get("ratio")
        if (
            set(body) != {"chapterId", "ratio"} or not chapter_id or chapter_id < 0
            or isinstance(ratio, bool) or not isinstance(ratio, (int, float))
            or not 0 <= ratio <= 1 or not math.isfinite(ratio)
        ):
            return api_error("invalid_reading_progress", site_text("reader_library.invalid_progress"), 400)
        chapter = get_object_or_404(
            Chapter.objects.published().filter(book=book).only("pk", "order"),
            pk=chapter_id,
        )
        progress, _ = ReadingProgress.objects.update_or_create(
            user=request.user, book=book, defaults={"chapter": chapter, "ratio": float(ratio)},
        )
        return JsonResponse(_snapshot(book, progress))
