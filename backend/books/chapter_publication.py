"""作者預覽與發布：草稿和讀者快照分開，發布不觸動生成或計費。"""
import copy
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import DatabaseError, OperationalError, transaction
from django.db.models import BooleanField, Case, Count, F, OuterRef, Q, Subquery, Value, When
from django.shortcuts import get_object_or_404
from django.utils import timezone

from audit.models import ActivityLog
from audit.services import log_event
from core.db_errors import is_lock_conflict

from .age_access import enforce_book_access
from .catalog_cache import bump_catalog_version
from .models import Chapter

# 排程發布的時間範圍：至少一分鐘後（排程指令每兩分鐘跑一次）、最多一年內。
MIN_SCHEDULE_LEAD = timedelta(minutes=1)
MAX_SCHEDULE_AHEAD = timedelta(days=365)
CLEAR_SCHEDULE = {"scheduled_publish_at": None, "scheduled_token": "", "schedule_note": ""}

PUBLISHED_METADATA_FIELDS = (
    "published_at", "published_title", "published_word_count", "published_model_used_id",
)
PUBLISHED_CONTENT_FIELDS = (*PUBLISHED_METADATA_FIELDS, "published_content")


class PublicationError(Exception):
    MESSAGES = {
        "publication_conflict": "草稿已更新，請重新預覽後再發布。",
        "publication_busy": "章節正在生成，請完成後重新預覽。",
        "publication_empty": "請先寫入章節內容，再預覽並發布。",
        "publication_failed": "目前無法發布，草稿與原發布版本均已保留，請稍後重試。",
        "schedule_time_invalid": "排程時間必須在一分鐘之後、一年之內。",
        "schedule_missing": "這一章目前沒有排程。",
    }

    def __init__(self, code, status=409):
        self.code = code
        self.status = status
        super().__init__(self.MESSAGES[code])


@dataclass(frozen=True)
class PublicationResult:
    chapter: Chapter
    unchanged: bool


def draft_publication_token(chapter):
    """綁定預覽的完整草稿；直接 UPDATE 未更新時間時，內容比較仍能阻擋舊預覽。"""
    values = [chapter.pk, chapter.updated_at.isoformat(), chapter.title, chapter.content,
              chapter.word_count, chapter.model_used_id, chapter.status, chapter.generation_token]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def draft_matches_publication(chapter):
    return bool(chapter.published_at and (
        chapter.title, chapter.content, chapter.word_count, chapter.model_used_id,
    ) == (
        chapter.published_title, chapter.published_content,
        chapter.published_word_count, chapter.published_model_used_id,
    ))


def unpublished_changes_annotation():
    """與 draft_matches_publication 相同的判斷，在資料庫比對，不把任何正文傳回應用程式。

    模型兩邊都是 NULL（手寫章節或模型已刪除）時 SQL 的 = 不成立，需另外列出才與 Python 的 None == None 一致。
    """
    same_model = Q(model_used_id=F("published_model_used_id")) | Q(
        model_used_id__isnull=True, published_model_used_id__isnull=True,
    )
    matches = (
        Q(published_at__isnull=False) & Q(title=F("published_title")) & Q(content=F("published_content"))
        & Q(word_count=F("published_word_count")) & same_model
    )
    return Case(When(matches, then=Value(False)), default=Value(True), output_field=BooleanField())


def published_number(book="book_id", order="order"):
    """章次子查詢：同一作品中，順序不晚於指定章節的已發布章數。

    閱讀網址認的是這個數字，不是章節的 order；中間夾著未發布草稿時兩者不同。
    book、order 是外層查詢裡作品 ID 與章節順序的欄位路徑。
    """
    return Subquery(
        Chapter.objects.published().filter(book_id=OuterRef(book), order__lte=OuterRef(order))
        .order_by().values("book_id").annotate(number=Count("pk")).values("number"),
    )


def as_published_chapter(chapter, *, include_content=True):
    """回傳供閱讀程式使用的獨立快照；未發布回 None，不修改原 Chapter。

    目錄與 SEO 傳 include_content=False；副本正文會清空，且不取出發布正文。
    使用 only() 時須載入必要 published_* 欄位；缺欄位就明確失敗，避免惰性讀正文與逐章查詢。
    副本只供顯示，不能傳入作者保存或生成服務。
    """
    required = set(PUBLISHED_CONTENT_FIELDS if include_content else PUBLISHED_METADATA_FIELDS)
    missing = required & chapter.get_deferred_fields()
    if missing:
        raise ValueError("發布快照缺少預先載入欄位：" + ", ".join(sorted(missing)))
    if chapter.published_at is None:
        return None
    snapshot = copy.copy(chapter)
    snapshot._state = copy.copy(chapter._state)
    snapshot._state.fields_cache = chapter._state.fields_cache.copy()
    snapshot.title = chapter.published_title
    snapshot.content = chapter.published_content if include_content else ""
    # 公開 context 只保留一份正文，草稿與提示欄位清空，不從另一個欄位外洩未發布內容。
    snapshot.published_content = ""
    snapshot.prompt = ""
    snapshot.word_count = chapter.published_word_count
    snapshot.model_used_id = chapter.published_model_used_id
    snapshot._state.fields_cache.pop("model_used", None)
    if "published_model_used" in chapter._state.fields_cache:
        snapshot._state.fields_cache["model_used"] = chapter._state.fields_cache["published_model_used"]
    snapshot.updated_at = chapter.published_at
    snapshot.status = Chapter.Status.DONE
    snapshot._publication_snapshot = True
    return snapshot


def _publication_values(chapter, published_at=None) -> dict:
    """把目前草稿寫成讀者快照的欄位值；排程發布與立即發布共用。"""
    return {
        "published_at": published_at or timezone.now(), "published_title": chapter.title,
        "published_content": chapter.content, "published_word_count": chapter.word_count,
        "published_model_used_id": chapter.model_used_id, **CLEAR_SCHEDULE,
    }


def _draft_filter(chapter):
    """CAS：只有草稿仍與讀到的完全相同時才寫入。"""
    return Chapter.objects.filter(
        pk=chapter.pk, updated_at=chapter.updated_at, title=chapter.title, content=chapter.content,
        word_count=chapter.word_count, model_used_id=chapter.model_used_id,
        status=chapter.status, generation_token=chapter.generation_token,
    )


def _wrap_database_errors(operation):
    try:
        return operation()
    except OperationalError as error:
        if is_lock_conflict(error):
            raise PublicationError("publication_conflict") from error
        raise PublicationError("publication_failed", 503) from error
    except DatabaseError as error:
        raise PublicationError("publication_failed", 503) from error


def _locked_own_chapter(user, book_id, chapter_id):
    chapter = get_object_or_404(
        # 只鎖章節列：PostgreSQL 不允許 FOR UPDATE 套用在可為空的分類這一側的外連接。
        Chapter.objects.select_related("book__genre").select_for_update(of=("self",)),
        pk=chapter_id, book_id=book_id, book__owner=user, book__owner__is_active=True,
    )
    enforce_book_access(chapter.book, user)
    return chapter


def _check_publishable(chapter, expected_token):
    if chapter.status == Chapter.Status.GENERATING:
        raise PublicationError("publication_busy")
    if not isinstance(expected_token, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_token):
        raise PublicationError("publication_conflict", 400)
    if draft_publication_token(chapter) != expected_token:
        raise PublicationError("publication_conflict")
    if not chapter.content.strip():
        raise PublicationError("publication_empty", 400)


def publish_chapter(*, user, book_id, chapter_id, expected_token):
    """核對擁有者、年齡與預覽 token 後原子發布；相同稿件重送不改發布時間。立即發布會清掉排程。"""

    def operation():
        with transaction.atomic():
            chapter = _locked_own_chapter(user, book_id, chapter_id)
            _check_publishable(chapter, expected_token)
            if draft_matches_publication(chapter):
                if chapter.scheduled_publish_at is not None:
                    Chapter.objects.filter(pk=chapter.pk).update(**CLEAR_SCHEDULE)
                return PublicationResult(chapter, unchanged=True)
            values = _publication_values(chapter)
            if not _draft_filter(chapter).update(**values):
                raise PublicationError("publication_conflict")
            for field, value in values.items():
                setattr(chapter, field, value)
            bump_catalog_version()  # 發布走 UPDATE，不發訊號；首頁要看到新章
            return PublicationResult(chapter, unchanged=False)

    return _wrap_database_errors(operation)


def schedule_publication(*, user, book_id, chapter_id, expected_token, publish_at):
    """把目前預覽的草稿排定在 publish_at 發布；之後草稿一改，到期就不發布並留下原因。"""
    now = timezone.now()
    if publish_at is None or not (now + MIN_SCHEDULE_LEAD <= publish_at <= now + MAX_SCHEDULE_AHEAD):
        raise PublicationError("schedule_time_invalid", 400)

    def operation():
        with transaction.atomic():
            chapter = _locked_own_chapter(user, book_id, chapter_id)
            _check_publishable(chapter, expected_token)
            values = {"scheduled_publish_at": publish_at, "scheduled_token": expected_token, "schedule_note": ""}
            if not _draft_filter(chapter).update(**values):
                raise PublicationError("publication_conflict")
            for field, value in values.items():
                setattr(chapter, field, value)
            return chapter

    return _wrap_database_errors(operation)


def cancel_schedule(*, user, book_id, chapter_id):
    def operation():
        with transaction.atomic():
            chapter = _locked_own_chapter(user, book_id, chapter_id)
            if chapter.scheduled_publish_at is None:
                raise PublicationError("schedule_missing")
            Chapter.objects.filter(pk=chapter.pk).update(**CLEAR_SCHEDULE)
            for field, value in CLEAR_SCHEDULE.items():
                setattr(chapter, field, value)
            return chapter

    return _wrap_database_errors(operation)


def publish_due_chapters(now=None) -> dict:
    """排程指令的本體：到期章節逐一上鎖檢查，草稿仍是排程時那份才發布；否則清掉排程並留下原因。"""
    now = now or timezone.now()
    counts = {"published": 0, "skipped": 0}
    due_ids = list(
        Chapter.objects.filter(scheduled_publish_at__lte=now).order_by("scheduled_publish_at", "pk")
        .values_list("pk", flat=True)
    )
    for chapter_id in due_ids:
        with transaction.atomic():
            chapter = Chapter.objects.select_related("book").select_for_update().filter(pk=chapter_id).first()
            if chapter is None or chapter.scheduled_publish_at is None or chapter.scheduled_publish_at > now:
                continue
            note = ""
            if chapter.status == Chapter.Status.GENERATING:
                note = "busy"
            elif not chapter.content.strip():
                note = "empty"
            elif draft_publication_token(chapter) != chapter.scheduled_token:
                note = "conflict"
            if note:
                Chapter.objects.filter(pk=chapter.pk).update(
                    scheduled_publish_at=None, scheduled_token="", schedule_note=note,
                )
                counts["skipped"] += 1
                outcome = ("chapter.schedule_skipped", "排程發布未執行：" + note, False)
            else:
                values = _publication_values(chapter, published_at=now)
                if not _draft_filter(chapter).update(**values):
                    Chapter.objects.filter(pk=chapter.pk).update(
                        scheduled_publish_at=None, scheduled_token="", schedule_note="conflict",
                    )
                    counts["skipped"] += 1
                    outcome = ("chapter.schedule_skipped", "排程發布未執行：conflict", False)
                else:
                    bump_catalog_version()
                    counts["published"] += 1
                    outcome = ("chapter.schedule_published", "依排程發布章節", True)
            action, description, succeeded = outcome
            log_event(
                actor=chapter.book.owner, source=ActivityLog.Source.SYSTEM, category="chapter",
                action=action, description=description, succeeded=succeeded,
                target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
                details={"book_id": chapter.book_id, "schedule_note": note},
            )
    return counts
