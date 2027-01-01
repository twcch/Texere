"""作品更新的站內收件匣；每次查詢／開啟重查來源資格，不存正文副本。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.emailing import email_enabled
from core.api import clean_id
from core.db_errors import is_lock_conflict
from core.texts import site_text

from .experience_models import InboxPreference
from .follow_models import BookUpdateSeen
from .following import _advance_seen, _current_reader, _update_books
from .models import Chapter

# 開啟網址仍帶來源種類，舊的或已退役的種類一律 404。
KINDS = {"updates"}
PAGE_SIZE = 20


def preferences(user):
    return InboxPreference.objects.filter(user=user).first() or InboxPreference(user=user)


def sources(user):
    pref = preferences(user)
    results = {}
    if pref.updates:
        results["updates"] = _update_books(user).only("pk", "title").order_by("-latest_done_at", "-pk")
    return results, pref


def unread_count(user):
    if not user.is_authenticated or not user.is_active:
        return 0
    rows, _ = sources(user)
    return sum(query.filter(has_unseen_update=True).count() for query in rows.values())


@login_required
@never_cache
@require_GET
def inbox_summary(request):
    return JsonResponse({"unread": unread_count(request.user)})


@login_required
@never_cache
@require_GET
def inbox(request):
    rows, pref = sources(request.user)
    unread = rows["updates"].filter(has_unseen_update=True) if pref.updates else []
    paginator = Paginator(unread, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    # 一次取得本頁各作品新發布或重新發布的章數，略過草稿及尚未到期的排程。
    targets = Q(pk__in=[])
    for book in page:
        targets |= Q(book_id=book.pk, published_at__gt=book.update_threshold)
    counts = dict(
        Chapter.objects.published().filter(targets).order_by().values_list("book_id").annotate(n=Count("pk")),
    )
    entries = [
        {
            "kind": "updates", "id": row.pk, "title": row.title,
            "chapter_count": counts.get(row.pk, 1), "latest": row.latest_chapter_title,
            "at": row.latest_done_at, "snapshot": f"{row.pk}:{row.latest_done_at.isoformat()}",
        }
        for row in page
    ]
    return render(request, "books/inbox.html", {
        "entries": entries, "inbox_preferences": pref,
        "page_obj": page, "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "digest_available": email_enabled() and bool(request.user.email_verified_at),
    })


@transaction.atomic
def _mark_displayed(user, snapshots):
    # 重新授權，不信任表單內的時間。若載入後又有新章，這部作品整筆留在未讀清單。
    user = _current_reader(user)
    rows, pref = sources(user)
    if not pref.updates:
        return 0
    selected = {}
    for item in snapshots[:PAGE_SIZE]:
        key, _, stamp = item.partition(":")
        book_id = clean_id(key)
        if book_id:
            selected[book_id] = stamp
    books = rows["updates"].filter(pk__in=selected, has_unseen_update=True)
    seen = [
        BookUpdateSeen(user=user, book_id=book.pk, checked_at=book.latest_done_at)
        for book in books if selected[book.pk] == book.latest_done_at.isoformat()
    ]
    BookUpdateSeen.objects.bulk_create(
        seen, update_conflicts=True, unique_fields=["user", "book"], update_fields=["checked_at"],
    )
    return len(seen)


@login_required
@require_POST
def inbox_seen(request):
    try:
        count = _mark_displayed(request.user, request.POST.getlist("item"))
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        messages.error(request, site_text("inbox.busy"))
    else:
        messages.success(request, site_text("inbox.seen_result", n=count))
    return redirect("books:inbox")


@login_required
@require_POST
def inbox_preferences(request):
    InboxPreference.objects.update_or_create(user=request.user, defaults={
        key: request.POST.get(key) == "on" for key in ("updates", "email_digest")
    })
    messages.success(request, site_text("inbox.saved"))
    return redirect("books:inbox")


@transaction.atomic
def _open_entry(user, kind, source_id, *, first=False):
    """把這一筆標成已看過，回傳要帶讀者去的章節網址；來源關掉了或已經讀不到就是 404。"""
    user = _current_reader(user)
    rows, _ = sources(user)
    if kind not in rows:
        raise Http404
    row = get_object_or_404(rows[kind], pk=source_id)
    _advance_seen(user, row.pk, row.latest_done_at)
    order = row.latest_chapter_order
    if first:
        order = Chapter.objects.published().filter(
            book_id=row.pk, published_at__gt=row.update_threshold,
        ).order_by("order").values_list("order", flat=True).first() or order
    number = Chapter.objects.published().filter(
        book_id=row.pk, order__lte=order,
    ).count()
    return reverse("books:reader_chapter", args=[row.pk, number]) + "?return_to=/my/inbox/"


@login_required
@require_POST
def inbox_open(request, kind, source_id):
    if kind not in KINDS:
        raise Http404
    try:
        destination = _open_entry(request.user, kind, source_id, first=request.POST.get("from") == "first")
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        messages.error(request, site_text("inbox.busy"))
        return redirect("books:inbox")
    return redirect(destination)
