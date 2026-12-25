"""章節新增、編輯、刪除與維持唯一章次的排序操作。"""
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import set_audit_context
from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import ChapterPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..chapter_publication import draft_matches_publication
from ..models import Chapter
from ..revision_models import ChapterRevision
from ..revisions import RevisionStorageError, clean_edit_session, save_revision
from ..utils import (
    MAX_CHAPTER_CONTENT_CHARS,
    MAX_CHAPTER_PROMPT_CHARS,
    clean_prompt_details,
    count_chars,
    own_book,
    own_chapter,
    replace_prompt_details,
)
from .common import _busy, _chapter_url, _clean_order_ids, _studio_url, _update_order


@login_required
@require_POST
def chapter_collection(request, book_id):
    """POST：在書末新增一章，回 201 與新章節的工作台網址。"""
    book = own_book(request, book_id)
    chapter = None
    for attempt in range(3):  # Max(order)+1 取號可能與併發請求撞號，撞到就重試
        try:
            with transaction.atomic():
                next_order = (book.chapters.aggregate(m=Max("order"))["m"] or 0) + 1
                chapter = Chapter.objects.create(
                    book=book, order=next_order, title=site_text("book.untitled")
                )
            break
        except IntegrityError:
            if attempt == 2:
                return _busy()
    url = _chapter_url(book.pk, chapter.pk)
    response = JsonResponse({"id": chapter.pk, "order": chapter.order, "url": url}, status=201)
    response["Location"] = url
    set_audit_context(
        request,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk}",
        details={"book_id": book.pk, "order": chapter.order},
    )
    return response

@login_required
@require_http_methods(["PATCH", "DELETE"])
def chapter_detail(request, book_id, chapter_id):
    """PATCH 修改章節（章名／提示／內文，送什麼改什麼）；DELETE 刪掉這一章。"""
    chapter = own_chapter(request, book_id, chapter_id)
    if request.method == "DELETE":
        return _delete_chapter(request, chapter)
    return _update_chapter(request, chapter)

def _update_chapter(request, chapter):
    """PATCH：章名／本章提示／內文，送什麼改什麼。"""
    data = json_body(request)
    changed_fields = []
    # 工作台每次載入一個工作階段；同一分頁的連續修改合併成一筆版本。
    edit_session = clean_edit_session(data.get("edit_session"))
    try:
        with transaction.atomic():
            # 不讓交易外的 ORM instance 把另一分頁的新稿寫回，更不能在刪除後 save() 復活。
            chapter = get_object_or_404(Chapter.objects.select_for_update(), pk=chapter.pk)
            values = {}
            if "content" in data:
                if chapter.status == Chapter.Status.GENERATING:
                    return _busy()
                content = str(data["content"])[:MAX_CHAPTER_CONTENT_CHARS]
                values.update(
                    content=content, word_count=count_chars(content),
                    status=Chapter.Status.DONE if content.strip() else Chapter.Status.DRAFT,
                )
                changed_fields.append("content")
            if "title" in data:
                title = str(data["title"]).strip()[:100]
                if title:
                    values["title"] = title
                    changed_fields.append("title")
            if "prompt" in data:
                values["prompt"] = str(data["prompt"])[:MAX_CHAPTER_PROMPT_CHARS]
                changed_fields.append("prompt")
            details = clean_prompt_details(data.get("prompt_details"))
            records_body = "content" in values or (
                "title" in values and chapter.status != Chapter.Status.GENERATING
            )
            baseline = save_revision(chapter, ChapterRevision.Source.MANUAL) if records_body else None
            if values or details is not None:
                values["updated_at"] = timezone.now()
                saved = Chapter.objects.filter(pk=chapter.pk, updated_at=chapter.updated_at).update(**values)
                if not saved:
                    return _busy()
                for field, value in values.items():
                    setattr(chapter, field, value)
            if details is not None:
                replace_prompt_details(chapter.prompt_details, details)
                changed_fields.append("prompt_details")
            if records_body:
                save_revision(
                    chapter, ChapterRevision.Source.MANUAL, edit_session=edit_session, baseline=baseline,
                )
    except RevisionStorageError:
        return api_error("revision_failed", site_text("revision.failed"), 503)
    set_audit_context(
        request,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk}",
        details={
            "book_id": chapter.book_id,
            "changed_fields": changed_fields,
            "word_count": chapter.word_count,
            "status": chapter.status,
        },
    )
    return JsonResponse(
        {
            "id": chapter.pk,
            "title": chapter.title,
            "word_count": chapter.word_count,
            "status": chapter.status,
            # 與發布預覽相同的判斷，讓工作台即時標示「有未發布的修改」。
            "published_at": chapter.published_at.isoformat() if chapter.published_at else None,
            "has_unpublished_changes": not draft_matches_publication(chapter),
        }
    )

def _delete_chapter(request, chapter):
    """DELETE：任何一章都可以刪，之後的章節自動往前遞補章次。"""
    book = chapter.book
    with transaction.atomic():
        # 擁有權查核後可能已有另一個請求重排章次，補洞必須依交易內的最新位置。
        # 同時鎖住此章，讓生成或排序不能在本次刪除途中換掉它的狀態／位置。
        chapter = book.chapters.select_for_update().only("book", "order", "status").filter(pk=chapter.pk).first()
        if chapter is None or chapter.status == Chapter.Status.GENERATING:
            return _busy()
        deleted_id = chapter.pk
        deleted_order = chapter.order
        # 條件式 DELETE 讓資料庫原子性守門：生成搶佔（同樣是條件式 UPDATE）
        # 先到就刪不掉、後到就搶不到，不必信任交易外讀好的 status。
        deleted, _ = (
            book.chapters.filter(pk=chapter.pk, order=deleted_order)
            .exclude(status=Chapter.Status.GENERATING)
            .delete()
        )
        if not deleted:
            return _busy()
        # 補洞只改章次，不載入其他章節的長正文，也不逐章寫入。
        # 先移到既有最大章次之外，再一起往前一格；兩次 UPDATE 的來源與目的區間
        # 都不重疊，PostgreSQL 逐列檢查唯一約束時也不會撞號。
        followers = book.chapters.filter(order__gt=deleted_order)
        last_order = followers.aggregate(m=Max("order"))["m"]
        if last_order is not None:
            offset = last_order + 1
            followers.update(order=F("order") + offset)
            followers.update(order=F("order") - offset - 1)
        # 刪的通常是眼前這章，要有地方去：優先退回前一章；刪的是第一章就前進到遞補上來的那章
        neighbor = (
            book.chapters.filter(order__lt=deleted_order).only("book").order_by("-order").first()
            or book.chapters.only("book").order_by("order").first()
        )
        # 唯一的一章也可以刪；刪完整本沒有章節，退回工作台入口由它補一章空白的第一章
        next_url = _chapter_url(book.pk, neighbor.pk) if neighbor else _studio_url(book.pk)
    set_audit_context(
        request,
        target_type="chapter",
        target_id=deleted_id,
        target_repr=f"章節 #{deleted_id}",
        details={"book_id": book.pk, "order": deleted_order},
    )
    return JsonResponse({"next": next_url})

@login_required
@require_http_methods(["PUT"])
def chapter_order(request, book_id):
    """PUT：整批調整章節順序；ids 必須恰好是這本書的全部章節，章次照新順序重編。"""
    book = own_book(request, book_id)
    ids = _clean_order_ids(json_body(request).get("ids"))
    with transaction.atomic():
        existing = dict(book.chapters.values_list("pk", "order"))
        if ids is None or set(ids) != existing.keys():
            return api_error("invalid_order", site_text("errors.invalid_order"), 400)
        # 兩段式換序：先整批位移到不會相撞的區間，再依新順序落回 1..n，
        # 避免踩到 (book, order) 的唯一約束（PostgreSQL 逐列檢查）。
        # 位移量須超過現有最大章次及新章次上界，稀疏章次也不能撞到舊位置。
        if ids:
            offset = max(max(existing.values()), len(ids)) + 1
            book.chapters.update(order=F("order") + offset)
            _update_order(book.chapters.all(), ids, field="order")
    chapters = book.chapters.only("book", "order").order_by("order")
    set_audit_context(
        request,
        target_type="book",
        target_id=book.pk,
        target_repr=f"作品 #{book.pk}",
        details={"chapter_ids": ids},
    )
    return JsonResponse(
        {"chapters": [{"id": c.pk, "display_no": c.display_no} for c in chapters]}
    )


@login_required
@require_POST
def prompt_suggestions(request, book_id, chapter_id):
    """依作者指示補完本章提示，回傳 201 與已儲存結果。"""
    chapter = own_chapter(request, book_id, chapter_id)
    return run_prompt_fill(request, ChapterPromptFill(chapter))
