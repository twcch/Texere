"""章節新增、編輯、刪除與維持唯一章次的排序操作。"""
from dataclasses import dataclass, replace

from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import ChapterPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..chapter_publication import draft_matches_publication
from ..field_versions import FieldPatch
from ..models import Chapter
from ..revision_models import ChapterRevision
from ..revisions import RevisionStorageError, clean_edit_session, content_version, save_revision
from ..utils import (
    MAX_CHAPTER_CONTENT_CHARS,
    MAX_CHAPTER_PROMPT_CHARS,
    clean_prompt_details,
    count_chars,
    own_book,
    own_chapter,
    replace_prompt_details,
)
from .common import (
    audit_target,
    chapter_busy,
    chapter_url,
    check_content,
    check_order,
    clean_order_ids,
    next_position,
    studio_url,
    update_order,
)

# 書末取號（最大章次加一）可能與併發的新增撞號，撞到就重新取號，最多試這麼多次。
APPEND_ATTEMPTS = 3


def _append_chapter(book) -> Chapter | None:
    """在書末補一章空白章節；章次一再被併發請求搶走時回 None。"""
    for _ in range(APPEND_ATTEMPTS):
        try:
            with transaction.atomic():
                return Chapter.objects.create(
                    book=book,
                    order=next_position(book.chapters, field="order"),
                    title=site_text("book.untitled"),
                )
        except IntegrityError:
            continue
    return None


@login_required
@require_POST
def chapter_collection(request, book_id):
    """POST：在書末新增一章，回 201 與新章節的工作台網址。"""
    book = own_book(request, book_id)
    chapter = _append_chapter(book)
    if chapter is None:
        return chapter_busy()
    url = chapter_url(book.pk, chapter.pk)
    response = JsonResponse({"id": chapter.pk, "order": chapter.order, "url": url}, status=201)
    response["Location"] = url
    audit_target(
        request, "chapter", chapter.pk, details={"book_id": book.pk, "order": chapter.order},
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


@dataclass(frozen=True)
class ChapterEdit:
    """一次 PATCH 送來、清理過的章節修改；沒送或不採用的欄位是 None。"""

    content: str | None
    title: str | None
    prompt: str | None
    details: list | None
    edit_session: str

    @classmethod
    def from_payload(cls, data: dict) -> "ChapterEdit":
        title = str(data["title"]).strip()[:100] if "title" in data else ""
        return cls(
            content=str(data["content"])[:MAX_CHAPTER_CONTENT_CHARS] if "content" in data else None,
            title=title or None,  # 章名不能清空，留白就當作沒改
            prompt=str(data["prompt"])[:MAX_CHAPTER_PROMPT_CHARS] if "prompt" in data else None,
            details=clean_prompt_details(data.get("prompt_details")),
            # 工作台每次載入一個工作階段；同一分頁的連續修改合併成一筆版本。
            edit_session=clean_edit_session(data.get("edit_session")),
        )

    @property
    def changed_fields(self) -> list[str]:
        sent = {
            "content": self.content,
            "title": self.title,
            "prompt": self.prompt,
            "prompt_details": self.details,
        }
        return [name for name, value in sent.items() if value is not None]

    @property
    def touches_manuscript(self) -> bool:
        """版本只記正文與章名；單改提示或細項不必留版本。"""
        return self.content is not None or self.title is not None

    def column_values(self) -> dict:
        """要寫回章節這一列的欄位；正文一改，字數與完稿狀態跟著重算。"""
        values = {}
        if self.content is not None:
            values.update(
                content=self.content,
                word_count=count_chars(self.content),
                status=Chapter.Status.DONE if self.content.strip() else Chapter.Status.DRAFT,
            )
        if self.title is not None:
            values["title"] = self.title
        if self.prompt is not None:
            values["prompt"] = self.prompt
        return values


def _write_columns(chapter, values: dict) -> bool:
    """這一列自讀出後沒被別人改過才寫入；寫成功再把新值補回手上的物件。

    細項存在另一張表，所以沒有欄位要改時，更新時間也照樣往前推。
    """
    values = {**values, "updated_at": timezone.now()}
    saved = Chapter.objects.filter(pk=chapter.pk, updated_at=chapter.updated_at).update(**values)
    if not saved:
        return False
    for field, value in values.items():
        setattr(chapter, field, value)
    return True


def _apply_edit(chapter, edit: ChapterEdit) -> bool:
    """把修改寫進章節，改之前與改之後各留一筆版本；章節正忙時回 False。

    呼叫端負責交易。版本存不下來會擲出 RevisionStorageError，整筆修改應隨之回滾。
    """
    generating = chapter.status == Chapter.Status.GENERATING
    previous_count = chapter.word_count
    if generating and edit.content is not None:
        return False
    keeps_revision = edit.touches_manuscript and not generating
    baseline = save_revision(chapter, ChapterRevision.Source.MANUAL) if keeps_revision else None
    if edit.changed_fields and not _write_columns(chapter, edit.column_values()):
        return False
    if edit.details is not None:
        replace_prompt_details(chapter.prompt_details, edit.details)
    if keeps_revision:
        save_revision(
            chapter,
            ChapterRevision.Source.MANUAL,
            edit_session=edit.edit_session,
            baseline=baseline,
        )
    if edit.content is not None:
        from ..story_models import WritingDay
        WritingDay.record(chapter, previous_count)
    return True


def _saved_json(chapter) -> dict:
    """存檔後工作台要更新的章節狀態。"""
    return {
        "id": chapter.pk,
        "title": chapter.title,
        "word_count": chapter.word_count,
        "status": chapter.status,
        # 與發布預覽相同的判斷，讓工作台即時標示「有未發布的修改」。
        "published_at": chapter.published_at.isoformat() if chapter.published_at else None,
        "has_unpublished_changes": not draft_matches_publication(chapter),
    }


def _update_chapter(request, chapter):
    """PATCH：章名／本章提示／內文，送什麼改什麼。"""
    data = json_body(request)
    guarded = "content" in data and ("expected_content_version" in data or "expected_content" in data)
    try:
        with transaction.atomic():
            # 不讓交易外的 ORM instance 把另一分頁的新稿寫回，更不能在刪除後 save() 復活。
            chapter = own_chapter(request, chapter.book_id, chapter.pk)
            patch = FieldPatch(chapter, data)
            if patch.conflict:
                return patch.conflict
            edit = ChapterEdit.from_payload(patch.data)
            if guarded:
                if chapter.status == Chapter.Status.GENERATING:
                    return chapter_busy()
                # 重試已成功的請求或明確改用伺服器稿，不再新增歷史紀錄。
                if edit.content == chapter.content:
                    edit = replace(edit, content=None)
                elif conflict := check_content(chapter, data):
                    return conflict
            if not _apply_edit(chapter, edit):
                return chapter_busy()
            payload = patch.result(_saved_json(chapter))
    except RevisionStorageError:
        return api_error("revision_failed", site_text("revision.failed"), 503)
    audit_target(
        request,
        "chapter",
        chapter.pk,
        details={
            "book_id": chapter.book_id,
            "changed_fields": edit.changed_fields,
            "word_count": chapter.word_count,
            "status": chapter.status,
        },
    )
    response = JsonResponse(payload)
    if guarded:
        response.headers["X-Content-Version"] = content_version(chapter)
    return response


@login_required
@require_POST
def chapter_volumes(request, book_id):
    """作者批次歸卷。卷名為空即移出分卷，不更動章次、正文與已排定的發布。"""
    data = json_body(request)
    ids = clean_order_ids(data.get("chapter_ids"))
    name = data.get("volume")
    if not ids or not isinstance(name, str) or len(name.strip()) > 60 or len(name.strip().splitlines()) > 1:
        return api_error("invalid_volume", site_text("studio.volume_invalid"), 400)
    volume = name.strip()
    with transaction.atomic():
        book = own_book(request, book_id)
        chapters = book.chapters.filter(pk__in=ids)
        current = dict(chapters.values_list("pk", "volume"))
        if len(current) != len(ids):
            return api_error("invalid_volume", site_text("studio.volume_invalid"), 400)
        if "expected_volumes" in data:
            expected = data["expected_volumes"]
            if not isinstance(expected, dict) or any(
                old != volume and expected.get(str(pk)) != old for pk, old in current.items()
            ):
                return api_error("volume_conflict", site_text("studio.field_volume_changed"), 409)
        chapters.exclude(volume=volume).update(volume=volume)
    audit_target(request, "book", book.pk, details={"chapter_ids": ids, "changed_fields": ["volume"]})
    return JsonResponse({"chapter_ids": ids, "volume": volume})


def _close_order_gap(book, deleted_order: int) -> None:
    """刪掉一章後，後面的章節往前遞補一格。

    只改章次，不載入其他章節的長正文，也不逐章寫入。
    先移到既有最大章次之外，再一起往前一格；兩次 UPDATE 的來源與目的區間
    都不重疊，SQLite 逐列檢查唯一約束時也不會撞號。
    """
    followers = book.chapters.filter(order__gt=deleted_order)
    last_order = followers.aggregate(m=Max("order"))["m"]
    if last_order is None:
        return
    offset = last_order + 1
    followers.update(order=F("order") + offset)
    followers.update(order=F("order") - offset - 1)


def _url_after_delete(book, deleted_order: int) -> str:
    """刪的通常是眼前這章，要有地方去：優先退回前一章；刪的是第一章就前進到遞補上來的那章。

    唯一的一章也可以刪；刪完整本沒有章節，退回工作台入口由它補一章空白的第一章。
    """
    neighbor = (
        book.chapters.filter(order__lt=deleted_order).only("book").order_by("-order").first()
        or book.chapters.only("book").order_by("order").first()
    )
    return chapter_url(book.pk, neighbor.pk) if neighbor else studio_url(book.pk)


def _delete_chapter(request, chapter):
    """DELETE：任何一章都可以刪，之後的章節自動往前遞補章次。"""
    book = chapter.book
    with transaction.atomic():
        # 擁有權查核後可能已有另一個請求重排章次，補洞必須依交易內的最新位置。
        chapter = book.chapters.only("book", "order", "status").filter(pk=chapter.pk).first()
        if chapter is None or chapter.status == Chapter.Status.GENERATING:
            return chapter_busy()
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
            return chapter_busy()
        _close_order_gap(book, deleted_order)
        next_url = _url_after_delete(book, deleted_order)
    audit_target(
        request, "chapter", deleted_id, details={"book_id": book.pk, "order": deleted_order},
    )
    return JsonResponse({"next": next_url})


@login_required
@require_http_methods(["PUT"])
def chapter_order(request, book_id):
    """PUT：整批調整章節順序；ids 必須恰好是這本書的全部章節，章次照新順序重編。"""
    data = json_body(request)
    ids = clean_order_ids(data.get("ids"))
    with transaction.atomic():
        book = own_book(request, book_id)
        existing = dict(book.chapters.values_list("pk", "order"))
        if error := check_order(data, ids, list(existing)):
            return error
        # 兩段式換序：先整批位移到不會相撞的區間，再依新順序落回 1..n，
        # 避免踩到 (book, order) 的唯一約束（SQLite 逐列檢查）。
        # 位移量須超過現有最大章次及新章次上界，稀疏章次也不能撞到舊位置。
        if ids:
            offset = max(max(existing.values()), len(ids)) + 1
            book.chapters.update(order=F("order") + offset)
            update_order(book.chapters.all(), ids, field="order")
        chapters = list(book.chapters.only("book", "order").order_by("order"))
    audit_target(request, "book", book.pk, details={"chapter_ids": ids})
    return JsonResponse(
        {"chapters": [{"id": c.pk, "display_no": c.display_no} for c in chapters]}
    )


@login_required
@require_POST
def prompt_suggestions(request, book_id, chapter_id):
    """依作者指示補完本章提示，回傳 201 與已儲存結果。"""
    chapter = own_chapter(request, book_id, chapter_id)
    return run_prompt_fill(request, ChapterPromptFill(chapter))
