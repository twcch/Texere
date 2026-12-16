"""作者自己的章節快照；讀者與正文 API 不接版本資料。"""
from django.db import models


class ChapterRevision(models.Model):
    class Source(models.TextChoices):
        MANUAL = "manual", "人工編輯"
        AI = "ai", "AI 生成"
        AI_PARTIAL = "ai_partial", "AI 保留片段"
        RESTORE = "restore", "還原前後"

    chapter = models.ForeignKey(
        "books.Chapter", on_delete=models.CASCADE, related_name="revisions", verbose_name="章節",
    )
    title = models.CharField("章名", max_length=100)
    content = models.TextField("正文")
    status = models.CharField("狀態", max_length=12)
    word_count = models.PositiveIntegerField("字數", default=0)
    model_used = models.ForeignKey(
        "books.LlmModel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    source = models.CharField("保存來源", max_length=12, choices=Source.choices)
    chapter_updated_at = models.DateTimeField("原稿更新時間")
    created_at = models.DateTimeField("版本保存時間", auto_now_add=True)
    fingerprint = models.CharField("快照識別", max_length=64, editable=False)
    # 同一分頁的連續手動編修共用一筆版本，期限內就地更新；其他來源與舊資料都是空值。
    # db_default：部署失敗自動切回舊版時，舊程式不認得這個欄位也能寫入版本。
    edit_session = models.CharField("編修工作階段", max_length=36, blank=True, default="", db_default="",
                                    editable=False)
    coalesce_until = models.DateTimeField("合併期限", null=True, blank=True, editable=False)

    class Meta:
        app_label = "books"
        ordering = ["-created_at", "-pk"]
        verbose_name = "章節版本"
        verbose_name_plural = "章節版本"
        constraints = [
            models.UniqueConstraint(fields=["chapter", "fingerprint"], name="unique_chapter_revision"),
        ]

