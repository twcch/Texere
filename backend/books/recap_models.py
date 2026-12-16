"""章節前情摘要與故事狀態：供後續章節生成的長篇記憶，不是正文也不是發布內容。"""
import hashlib

from django.db import models
from django.db.models.functions import SHA256

MAX_RECAP_SUMMARY_CHARS = 1_500
MAX_RECAP_STATE_CHARS = 2_500


def content_fingerprint(text: str) -> str:
    """正文的 SHA-256；摘要綁定產生當下的正文，正文一改就看得出摘要過期。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class ContentFingerprint(SHA256):
    """資料庫端的 content_fingerprint：比對指紋時不必把正文載入 Python。

    Django 的 SHA256 在 PostgreSQL 靠 pgcrypto 擴充的 digest()；這裡改用內建的 sha256()，
    換資料庫時不必另外安裝擴充，結果與 content_fingerprint 相同。
    """

    def as_postgresql(self, compiler, connection, **extra_context):
        return self.as_sql(
            compiler, connection,
            template="ENCODE(SHA256(CONVERT_TO(%(expressions)s, 'UTF8')), 'hex')",
            **extra_context,
        )


class ChapterRecap(models.Model):
    """一章一份：這章實際發生了什麼（summary），以及截至這章結束的故事狀態（state）。"""

    chapter = models.OneToOneField(
        "books.Chapter", verbose_name="章節", on_delete=models.CASCADE, related_name="recap",
    )
    summary = models.TextField("本章摘要", max_length=MAX_RECAP_SUMMARY_CHARS)
    state = models.TextField("故事狀態", blank=True, max_length=MAX_RECAP_STATE_CHARS)
    source_fingerprint = models.CharField("正文指紋", max_length=64, editable=False)
    source_word_count = models.PositiveIntegerField("正文字數", default=0, editable=False)
    model_used = models.ForeignKey(
        "books.LlmModel", verbose_name="模型", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    model_name = models.CharField("模型名稱快照", max_length=60, blank=True)
    charged_credits = models.PositiveIntegerField("實扣 credit", default=0)
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "前情摘要"
        verbose_name_plural = "前情摘要"

    def __str__(self):
        return f"{self.chapter} 的前情摘要"

    def is_current_for(self, chapter) -> bool:
        """摘要是否對應這一份正文；正文改過就不是。"""
        return self.source_fingerprint == content_fingerprint(chapter.content)
