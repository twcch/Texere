"""作品更新的站內收件匣；每次查詢／開啟重查來源資格，不存正文副本。"""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.emailing import email_enabled
from core.db_errors import is_lock_conflict
from core.texts import site_text

from .experience_models import InboxPreference
from .following import _advance_seen, _update_books
from .models import Chapter

# 開啟網址仍帶來源種類，舊的或已退役的種類一律 404。
KINDS = {"updates"}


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
    entries = [
        {
            "kind": kind, "id": row.pk, "title": row.title,
            "label": site_text("inbox." + kind), "at": row.latest_done_at,
        }
        for kind, query in rows.items()
        for row in query.filter(has_unseen_update=True)[:20]
    ]
    entries.sort(key=lambda row: (row["at"], row["kind"], row["id"]), reverse=True)
    return render(request, "books/inbox.html", {
        "entries": entries, "inbox_preferences": pref,
        "digest_available": email_enabled() and bool(request.user.email_verified_at),
    })


@login_required
@require_POST
def inbox_preferences(request):
    InboxPreference.objects.update_or_create(user=request.user, defaults={
        key: request.POST.get(key) == "on" for key in ("updates", "email_digest")
    })
    messages.success(request, site_text("inbox.saved"))
    return redirect("books:inbox")


@transaction.atomic
def _open_entry(user, kind, source_id):
    """把這一筆標成已看過，回傳要帶讀者去的章節網址；來源關掉了或已經讀不到就是 404。"""
    # 先以不改值的 UPDATE 鎖住會員列；不改會員欄位或即時餘額。
    get_user_model().objects.filter(pk=user.pk, is_active=True).update(last_login=F("last_login"))
    rows, _ = sources(user)
    if kind not in rows:
        raise Http404
    row = get_object_or_404(rows[kind], pk=source_id)
    _advance_seen(user, row.pk, row.latest_done_at)
    number = Chapter.objects.published().filter(
        book_id=row.pk, order__lte=row.latest_chapter_order,
    ).count()
    return reverse("books:reader_chapter", args=[row.pk, number]) + "?return_to=/my/inbox/"


@login_required
@require_POST
def inbox_open(request, kind, source_id):
    if kind not in KINDS:
        raise Http404
    try:
        destination = _open_entry(request.user, kind, source_id)
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        messages.error(request, site_text("inbox.busy"))
        return redirect("books:inbox")
    return redirect(destination)
