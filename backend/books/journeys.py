"""以穩定章節 ID 接續作者工作及已授權的會員閱讀位置。"""
from django.contrib.auth.decorators import login_required
from django.db.models import Exists, F, OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.api import api_error, clean_id, json_body

from .chapter_publication import published_number
from .experience_models import WorkspaceVisit
from .models import Book
from .reader_models import ReadingProgress
from .utils import own_book

TABS = {"write", "settings", "characters", "props", "book"}


def workspace_position(book):
    """作者上次停留的章節與分頁；沒有紀錄或那一章已經不在，就回最近改過的一章。"""
    visit = WorkspaceVisit.objects.filter(book=book).values("chapter_id", "chapter__book_id", "tab").first()
    tab = visit["tab"] if visit and visit["tab"] in TABS else "write"
    if visit and visit["chapter__book_id"] == book.pk:
        return visit["chapter_id"], tab
    latest_id = book.chapters.order_by("-updated_at", "-pk").values_list("pk", flat=True).first()
    return latest_id, tab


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
    # 只對本人的閱讀紀錄檢查權限。先選出最近一筆，避免排序時逐本統計章次。
    visible = Book.objects.for_age(user).readable_by(user).filter(pk=OuterRef("book_id"))
    latest = ReadingProgress.objects.filter(
        Exists(visible), user=user, chapter__book_id=F("book_id"), chapter__published_at__isnull=False,
    ).order_by("-updated_at", "-pk")
    progress = (
        ReadingProgress.objects.filter(pk=Subquery(latest.values("pk")[:1]))
        .annotate(number=published_number("book_id", "chapter__order"))
        .values("book_id", "book__title", "ratio", "number").first()
    )
    if not progress or not progress["number"]:
        return None
    url = reverse("books:reader_chapter", args=[progress["book_id"], progress["number"]]) + "?resume=1"
    return {
        "title": progress["book__title"], "url": url, "number": progress["number"],
        "ratio": round(progress["ratio"] * 100),
    }


def home_journeys(user):
    """首頁的兩個接續入口：上次寫的那本書，與上次讀到的地方。"""
    if not user.is_authenticated:
        return {"resume_book": None, "resume_studio_url": "", "resume_reading": None}
    books = user.books.for_age(user)
    visited = (
        WorkspaceVisit.objects.filter(book__in=books).select_related("book", "chapter")
        .only("book__title", "chapter__book_id", "chapter__title", "chapter__order")
        .order_by("-visited_at", "-pk").first()
    )
    book = visited.book if visited else books.only("title").order_by("-updated_at", "-pk").first()
    chapter = visited.chapter if visited and visited.chapter_id and visited.chapter.book_id == book.pk else None
    return {
        "resume_book": book,
        "resume_chapter": chapter,
        "resume_studio_url": reverse("books:studio", args=[book.pk]) if book else "",
        "resume_reading": resume_reading(user),
    }
