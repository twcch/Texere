"""以穩定章節 ID 接續作者工作及已授權的會員閱讀位置。"""
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db.models import Count, F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.api import api_error, clean_id, json_body

from .experience_models import WorkspaceVisit
from .models import Book, Chapter
from .reader_models import ReadingProgress
from .utils import own_book

TABS = {"write", "settings", "characters", "props", "book"}


def workspace_destination(book, chapters=None):
    """作者上次停留的章節與分頁；沒有紀錄或那一章已經不在，就回最近改過的一章。"""
    visit = WorkspaceVisit.objects.filter(book=book).first()
    chapters = chapters if chapters is not None else book.chapters.only("book", "updated_at")
    by_id = {row.pk: row for row in chapters}
    chapter = by_id.get(visit.chapter_id) if visit else None
    if chapter is None:
        chapter = max(by_id.values(), key=lambda row: (row.updated_at, row.pk), default=None)
    if chapter is None:
        url = reverse("books:studio", args=[book.pk])
    else:
        url = reverse("books:studio_chapter", args=[book.pk, chapter.pk])
    if visit and visit.tab in TABS and visit.tab != "write":
        url += "?" + urlencode({"tab": visit.tab})
    return url


@login_required
@require_POST
def workspace_visit(request, book_id):
    book = own_book(request, book_id)
    data = json_body(request)
    chapter_id = clean_id(data.get("chapter_id"))
    tab = data.get("tab")
    if chapter_id is None or not isinstance(tab, str) or tab not in TABS:
        return api_error("invalid_visit", "無法保存續寫位置。", 400)
    chapter = get_object_or_404(book.chapters.only("book"), pk=chapter_id)
    WorkspaceVisit.objects.update_or_create(book=book, defaults={"chapter": chapter, "tab": tab})
    return JsonResponse({"saved": True})


def resume_reading(user):
    """最近一筆仍然讀得到的閱讀進度：書名，以及接著讀的網址。沒有就回 None。"""
    if not user.is_authenticated or not user.is_active:
        return None
    visible = Book.objects.for_age(user).readable_by(user)
    progress = (
        ReadingProgress.objects.filter(
            user=user, book__in=visible, chapter__book_id=F("book_id"),
            chapter__published_at__isnull=False,
        )
        .select_related("book").only("book__title", "book_id", "chapter_id")
        .order_by("-updated_at", "-pk").first()
    )
    if not progress:
        return None
    chapter = Chapter.objects.filter(
        pk=progress.chapter_id, book_id=progress.book_id, published_at__isnull=False,
    ).only("order").first()
    if chapter is None:
        return None
    position = Chapter.objects.published().filter(
        book_id=progress.book_id, order__lte=chapter.order,
    ).aggregate(n=Count("pk"))["n"]
    if not position:
        return None
    url = reverse("books:reader_chapter", args=[progress.book_id, position]) + "?resume=1"
    return {"title": progress.book.title, "url": url}


def home_journeys(user):
    """首頁的兩個接續入口：上次寫的那本書，與上次讀到的地方。"""
    if not user.is_authenticated:
        return {"resume_book": None, "resume_studio_url": "", "resume_reading": None}
    books = user.books.for_age(user)
    visited = WorkspaceVisit.objects.filter(book__in=books).order_by("-visited_at", "-pk").first()
    if visited:
        book = books.filter(pk=visited.book_id).first()
    else:
        book = books.order_by("-updated_at", "-pk").first()
    return {
        "resume_book": book,
        "resume_studio_url": reverse("books:studio", args=[book.pk]) if book else "",
        "resume_reading": resume_reading(user),
    }
