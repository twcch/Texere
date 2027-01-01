"""章節版本的保存與 CAS 還原。每章保留最近 50 個不同快照，不使用 model signals。"""
import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import timedelta
from functools import cached_property

from django.db import DatabaseError, IntegrityError, OperationalError, transaction
from django.http import Http404
from django.utils import timezone

from core.db_errors import is_lock_conflict

from .models import Chapter
from .revision_models import ChapterRevision

MAX_REVISIONS = 50
# 同一分頁連續手動編修合併成一筆的時間窗；不因後續合併延長，長時間修稿約每十分鐘留一個檢查點。
COALESCE_WINDOW = timedelta(minutes=10)
_EDIT_SESSION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class RevisionConflict(Exception):
    """讀取預覽後，章節已被更新或刪除。"""


class RevisionBusy(Exception):
    """生成中的章節不能被手動還原。"""


class RevisionStorageError(Exception):
    """保存版本失敗時，外層交易必須連同正文一起回滾。"""


def _digest(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def chapter_version_token(chapter):
    """不傳正文的樂觀鎖 token；提示、章名與正文的更新也會讓 token 失效。"""
    return _digest([chapter.pk, chapter.updated_at.isoformat(), chapter.title, chapter.content,
                    chapter.status, chapter.word_count, chapter.model_used_id])


def content_version(chapter):
    """工作台正文專用。改章名、分卷或提示不會讓另一個欄位的寫入誤判衝突。"""
    return _digest([chapter.pk, chapter.content])


def clean_edit_session(value):
    """工作台每次載入產生的 UUID；格式不符就當成沒有工作階段，維持逐筆保存。"""
    if not isinstance(value, str):
        return ""
    value = value.strip().lower()
    return value if _EDIT_SESSION.fullmatch(value) else ""


@dataclass(frozen=True)
class _Snapshot:
    """章節此刻要留進版本的內容；指紋相同就是同一份稿，不另存一列。"""

    title: str
    content: str
    status: str
    word_count: int
    model_used_id: int | None

    @classmethod
    def of(cls, chapter) -> "_Snapshot":
        status = chapter.status
        if status == Chapter.Status.GENERATING:
            status = chapter.prior_status or Chapter.Status.DRAFT
        return cls(
            chapter.title, chapter.content, status, chapter.word_count, chapter.model_used_id,
        )

    @cached_property
    def fingerprint(self) -> str:
        return _digest([self.title, self.content, self.status, self.word_count, self.model_used_id])


@contextmanager
def _storage_transaction():
    """版本與正文在同一筆交易裡寫；資料庫出錯時整筆回滾，換成呼叫端認得的例外。"""
    try:
        with transaction.atomic():
            yield
    except DatabaseError as exc:
        raise RevisionStorageError from exc


def _open_checkpoint(baseline, edit_session, now) -> bool:
    """編修前快照是不是這個工作階段還在期限內的那一筆。

    AI 原稿、舊資料或其他分頁建立的列，工作階段不同，不會被覆寫。
    """
    if not edit_session or baseline is None or baseline.edit_session != edit_session:
        return False
    if baseline.source != ChapterRevision.Source.MANUAL:
        return False
    return baseline.coalesce_until is not None and baseline.coalesce_until > now


def _merge_into_session(chapter, snapshot, edit_session, baseline, now):
    """同一工作階段、期限內且仍是最新一筆時，就地更新編修前快照；任何條件不符就回 None。

    指紋與其他列相同（改回某個舊版本）時保留那一列，不合併也不報錯。
    """
    if not _open_checkpoint(baseline, edit_session, now):
        return None
    if baseline.fingerprint == snapshot.fingerprint:
        return baseline
    newest = chapter.revisions.order_by("-created_at", "-pk").values_list("pk", flat=True).first()
    if newest != baseline.pk:
        return None
    same_content = ChapterRevision.objects.filter(
        chapter_id=chapter.pk, fingerprint=snapshot.fingerprint,
    )
    if same_content.exists():
        return None
    try:
        with transaction.atomic():
            updated = ChapterRevision.objects.filter(
                pk=baseline.pk, fingerprint=baseline.fingerprint,
            ).update(
                **asdict(snapshot), fingerprint=snapshot.fingerprint,
                chapter_updated_at=chapter.updated_at, created_at=now,
            )
    except IntegrityError:
        return None
    if not updated:
        return None
    baseline.refresh_from_db()
    return baseline


def _drop_oldest(chapter) -> None:
    """每章只留最近 MAX_REVISIONS 筆，超出的從最舊的刪起。"""
    old_ids = list(chapter.revisions.values_list("pk", flat=True)[MAX_REVISIONS:])
    if old_ids:
        ChapterRevision.objects.filter(pk__in=old_ids).delete()


def save_revision(chapter, source, *, edit_session="", baseline=None):
    """保存已存在的正文；重複快照不另建資料列，不會對空白草稿建立版本。

    手動編修帶工作階段時，傳入同一次寫入的編修前快照（baseline），
    期限內的連續修改就地更新同一筆，避免自動儲存把 AI 原稿擠出 50 筆上限。
    """
    if not chapter.content.strip():
        return None
    snapshot = _Snapshot.of(chapter)
    session = edit_session if source == ChapterRevision.Source.MANUAL else ""
    with _storage_transaction():
        now = timezone.now()
        merged = _merge_into_session(chapter, snapshot, session, baseline, now)
        if merged is not None:
            return merged
        revision, _ = ChapterRevision.objects.get_or_create(
            chapter_id=chapter.pk, fingerprint=snapshot.fingerprint,
            defaults={
                **asdict(snapshot),
                "source": source, "chapter_updated_at": chapter.updated_at,
                "edit_session": session,
                "coalesce_until": now + COALESCE_WINDOW if session else None,
            },
        )
        _drop_oldest(chapter)
        return revision


def _chapter_for_restore(chapter_id, expected_version):
    """重查要還原的章節；生成中不能動，預覽之後又被改過（版本 token 對不上）也不能。"""
    chapter = Chapter.objects.filter(pk=chapter_id).first()
    if chapter is None:
        raise Http404
    if chapter.status == Chapter.Status.GENERATING:
        raise RevisionBusy
    if chapter_version_token(chapter) != expected_version:
        raise RevisionConflict
    return chapter


def _overwrite(chapter, revision) -> None:
    """把章節改回某一版的內容並清掉生成狀態；寫入前章節又變了就是衝突。"""
    values = {
        "title": revision.title, "content": revision.content, "status": revision.status,
        "word_count": revision.word_count, "model_used_id": revision.model_used_id,
        "prior_status": "", "generation_token": "", "updated_at": timezone.now(),
    }
    changed = Chapter.objects.filter(
        pk=chapter.pk, updated_at=chapter.updated_at,
    ).exclude(status=Chapter.Status.GENERATING).update(**values)
    if not changed:
        raise RevisionConflict
    for field, value in values.items():
        setattr(chapter, field, value)


def restore_revision(chapter_id, revision_id, expected_version):
    """在同一交易保存現稿並還原，CAS 守住其他分頁的新稿及生成權。"""
    try:
        with transaction.atomic():
            chapter = _chapter_for_restore(chapter_id, expected_version)
            revision = ChapterRevision.objects.filter(pk=revision_id, chapter_id=chapter_id).first()
            if revision is None:
                raise Http404
            save_revision(chapter, ChapterRevision.Source.RESTORE)
            _overwrite(chapter, revision)
            save_revision(chapter, ChapterRevision.Source.RESTORE)
            return chapter
    except OperationalError as exc:
        if is_lock_conflict(exc):
            raise RevisionConflict from exc
        raise RevisionStorageError from exc
    except DatabaseError as exc:
        raise RevisionStorageError from exc


def write_generated_chapter(chapter, values, source, claim_token):
    """只由持有此生成權的串流寫入；版本失敗或刪除都不會 save() 復活章節。"""
    with _storage_transaction():
        changed = Chapter.objects.filter(
            pk=chapter.pk, status=Chapter.Status.GENERATING, generation_token=claim_token,
        ).update(**values, generation_token="", updated_at=timezone.now())
        if not changed:
            raise RevisionConflict
        chapter.refresh_from_db()
        save_revision(chapter, source)
        return chapter
