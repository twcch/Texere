"""章節的生成權：同一章同時只有一個請求能寫，寫壞了要能把章節放回原樣。"""
import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.utils import timezone

from ...models import Chapter, LlmModel
from ...revision_models import ChapterRevision
from ...revisions import save_revision, write_generated_chapter

logger = logging.getLogger(__name__)

# 生成中的章節每隔這麼久更新一次時間；必須遠短於 reset_stale_generating 判定中斷的 10 分鐘。
CLAIM_REFRESH = timedelta(minutes=1)


def surviving_model(model):
    """串流途中後台刪掉模型時，還原與保存改記「未記錄」，不能寫入已不存在的外鍵。

    搶佔後的寫入要等串流結束才發生；那段時間模型可能已被刪除。只有還原與保存失敗的路徑
    會用到（成功路徑重新讀取章節，拿到的已是資料庫清空後的值），所以多一次主鍵查詢不影響正常生成。
    """
    return LlmModel.objects.filter(pk=model.pk).first() if model is not None else None


@dataclass(frozen=True)
class ChapterSnapshot:
    """搶佔前的章節：失敗時「已完成的章節」完整還原，不讓重新生成毀掉舊稿。"""

    content: str
    word_count: int
    status: str
    model_used: LlmModel | None

    @classmethod
    def of(cls, chapter: Chapter) -> "ChapterSnapshot":
        return cls(chapter.content, chapter.word_count, chapter.status, chapter.model_used)

    @property
    def was_done(self) -> bool:
        return self.status == Chapter.Status.DONE


class ChapterClaim:
    """一個請求對一章的生成權；所有寫入都以 token 守門，被回收或刪除後不會生效。"""

    def __init__(self, chapter: Chapter, original: ChapterSnapshot, token: str):
        self.chapter = chapter
        self.original = original
        self.token = token
        self._refreshed_at = timezone.now()

    @classmethod
    def acquire(cls, chapter: Chapter, model: LlmModel) -> "ChapterClaim | None":
        """原子搶佔：同章併發只有一個請求能把狀態改成「生成中」，搶不到回 None。

        搶佔與保存原稿一起提交；版本寫入失敗（RevisionStorageError）時連搶佔一起回滾。
        """
        original = ChapterSnapshot.of(chapter)
        token = str(uuid4())
        with transaction.atomic():
            claimed = (
                Chapter.objects.filter(pk=chapter.pk, updated_at=chapter.updated_at)
                .exclude(status=Chapter.Status.GENERATING)
                .update(
                    status=Chapter.Status.GENERATING,
                    prior_status=original.status,
                    generation_token=token,
                    model_used=model,
                    updated_at=timezone.now(),
                )
            )
            if claimed:
                save_revision(chapter, ChapterRevision.Source.AI)
        return cls(chapter, original, token) if claimed else None

    def _held(self):
        return Chapter.objects.filter(
            pk=self.chapter.pk, status=Chapter.Status.GENERATING, generation_token=self.token,
        )

    def release(self) -> None:
        """還沒開始寫就放棄（餘額不足、開始前斷線）：狀態與模型都要還原。

        搶佔時已經順手把 model_used 換成這一次選的模型，沒生成就要一併放回去。
        """
        self._held().update(
            status=self.original.status,
            model_used=surviving_model(self.original.model_used),
            generation_token="",
            updated_at=timezone.now(),
        )

    def restore(self) -> None:
        """把正文、字數、狀態與模型寫回搶佔前的樣子；記憶體裡的章節也一併改回。"""
        chapter, original = self.chapter, self.original
        chapter.content = original.content
        chapter.word_count = original.word_count
        chapter.status = original.status
        chapter.model_used = surviving_model(original.model_used)
        self._held().update(
            content=chapter.content, word_count=chapter.word_count, status=chapter.status,
            model_used=chapter.model_used, generation_token="", updated_at=timezone.now(),
        )

    def write(self, values: dict, source: str) -> None:
        """寫入本次生成的結果並留下版本；寫入後生成權即結束。"""
        write_generated_chapter(self.chapter, values, source, self.token)

    def keep_alive(self) -> None:
        """還在收字就定時更新時間，別的分頁開啟工作台時才不會把這一章當成中斷的殭屍收回。"""
        now = timezone.now()
        if now - self._refreshed_at < CLAIM_REFRESH:
            return
        self._refreshed_at = now
        try:
            # 包在交易裡，連線斷了（例如資料庫重啟）Django 才會丟掉它；死連線留著，之後每分鐘的更新都會失敗，
            # 寫超過十分鐘又會被別的分頁當成中斷收回。
            with transaction.atomic():
                self._held().update(updated_at=now)
        except DatabaseError:
            # 只是延長佔用；這一次沒更新到，下一分鐘再試，不該打斷還在寫的正文。
            logger.warning("Unable to refresh the claim of chapter %s", self.chapter.pk, exc_info=True)
