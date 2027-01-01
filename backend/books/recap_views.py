"""作者限定的前情摘要頁：逐章產生／更新摘要，並設定生成後自動更新。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from audit.services import set_audit_context
from core.concurrency import RETRY_AFTER_SECONDS, SlotUnavailable, acquire_generation_slot
from core.models import SiteConfiguration
from core.texts import site_text

from .models import Book, Chapter
from .recap_models import ChapterRecap, ContentFingerprint
from .recaps import RecapError, generate_recap, recap_estimate_for
from .utils import own_book, own_chapter, suggest_model_for


def _recaps_context(book, model):
    chapters = list(
        book.chapters.filter(status=Chapter.Status.DONE).order_by("order")
        .only("pk", "book_id", "order", "title", "word_count", "status", "updated_at")
        .annotate(current_fingerprint=ContentFingerprint("content"))
    )
    recaps = {
        recap.chapter_id: recap
        for recap in ChapterRecap.objects.filter(chapter__in=[chapter.pk for chapter in chapters])
    }
    rows = []
    for chapter in chapters:
        recap = recaps.get(chapter.pk)
        rows.append({
            "chapter": chapter, "recap": recap,
            "stale": bool(recap and recap.source_fingerprint != chapter.current_fingerprint),
        })
    return {
        "book": book, "rows": rows, "model": model,
        "estimate": recap_estimate_for(model) if model else 0,
    }


@login_required
@never_cache
@require_GET
def book_recaps(request, book_id):
    book = own_book(request, book_id)
    return render(request, "books/recaps.html", _recaps_context(book, suggest_model_for(book)))


@login_required
@require_POST
def generate_chapter_recap(request, book_id, chapter_id):
    chapter = own_chapter(request, book_id, chapter_id)
    book = chapter.book
    destination = reverse("books:book_recaps", args=[book.pk]) + f"#chapter-{chapter.pk}"
    model = suggest_model_for(book)
    if model is None:
        messages.error(request, site_text("errors.no_model"))
        return redirect(destination)
    existing = ChapterRecap.objects.filter(chapter=chapter).first()
    if existing is not None and existing.is_current_for(chapter) and request.POST.get("force") != "1":
        messages.info(request, site_text("recap.unchanged"))
        return redirect(destination)
    # 自動摘要沿用章節生成持有的名額；只有手動入口另取名額。
    try:
        release_slot = acquire_generation_slot(request.user.pk, request)
    except SlotUnavailable as exc:
        return _busy_page(request, book, model, exc)
    try:
        recap = generate_recap(
            request=request, user=request.user, book=book, chapter=chapter, model=model,
            config=SiteConfiguration.get(),
        )
    except RecapError as exc:
        _audit_chapter(
            request, chapter, succeeded=False,
            details={"book_id": book.pk, "error_code": exc.code},
        )
        messages.error(request, exc.message())
        return redirect(destination)
    finally:
        release_slot()
    _audit_chapter(
        request, chapter, action="chapter.recap_generated",
        details={"book_id": book.pk, "model_id": model.pk, "charged_credits": recap.charged_credits},
    )
    messages.success(request, site_text(
        "recap.success", no=chapter.display_no, title=chapter.title, cost=recap.charged_credits,
    ))
    return redirect(destination)


def _busy_page(request, book, model, unavailable):
    """名額滿了：留在摘要頁說明原因，並告訴瀏覽器多久之後再試。"""
    key = "errors.ai_busy_user" if unavailable.scope == "user" else "errors.ai_busy"
    context = _recaps_context(book, model)
    if unavailable.ticket:
        context["queue"] = unavailable.ticket
        context["waiting_for"] = request.resolver_match.kwargs["chapter_id"]
    else:
        messages.error(request, site_text("queue.expired") if unavailable.scope == "expired" else site_text(key))
    response = render(request, "books/recaps.html", context, status=429)
    response["Retry-After"] = str(RETRY_AFTER_SECONDS)
    return response


def _audit_chapter(request, chapter, **event):
    set_audit_context(
        request, target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
        **event,
    )


@login_required
@require_POST
def set_auto_recap(request, book_id):
    book = own_book(request, book_id)
    enabled = request.POST.get("auto_recap") == "on"
    # 只改這個旗標，不整列寫回作品，也不更動作品的更新時間。
    Book.objects.filter(pk=book.pk, owner=request.user).update(auto_recap=enabled)
    set_audit_context(
        request, action="book.auto_recap_updated", target_type="book", target_id=book.pk,
        target_repr=f"作品 #{book.pk}", details={"auto_recap": enabled},
    )
    messages.success(request, site_text("recap.auto_saved_on" if enabled else "recap.auto_saved_off"))
    return redirect("books:book_recaps", book_id=book.pk)
