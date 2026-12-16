"""構想建議與預扣的持久化收據；不依賴可關閉的 AI 日誌或快取。"""
import uuid

from django.conf import settings
from django.db import models


class PromptIdeaBatch(models.Model):
    class Scope(models.TextChoices):
        GLOBAL = "global", "全局設定"
        CHAPTER = "chapter", "章節提示"
        CHARACTER = "character", "角色設定"
        PROP = "prop", "物件設定"

    class Status(models.TextChoices):
        PENDING = "pending", "取得中"
        SUCCEEDED = "succeeded", "已取得"
        FAILED = "failed", "未完成"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="prompt_idea_batches")
    # 作品刪除不能一起丟棄尚未結算的預扣；服務會拒絕套用並退回此批預扣。
    book = models.ForeignKey("books.Book", on_delete=models.SET_NULL, null=True, related_name="idea_batches")
    scope = models.CharField("補完範圍", max_length=12, choices=Scope.choices)
    resource_id = models.PositiveBigIntegerField("對象編號")
    context_hash = models.CharField("脈絡識別", max_length=64)
    request_key = models.CharField("取得識別", max_length=36, default="auto")
    status = models.CharField("狀態", max_length=12, choices=Status.choices, default=Status.PENDING)
    claim_token = models.UUIDField("本次生成識別", default=uuid.uuid4, editable=False)
    model_ref = models.CharField("模型代號快照", max_length=100)
    model_name = models.CharField("模型名稱快照", max_length=60)
    estimated_credits = models.PositiveIntegerField("預扣 credit")
    charged_credits = models.PositiveIntegerField("實扣 credit", default=0)
    ideas = models.JSONField("構想建議", default=list, blank=True)
    error_code = models.CharField("失敗代碼", max_length=40, blank=True)
    error_message = models.CharField("失敗說明", max_length=500, blank=True)
    error_status = models.PositiveSmallIntegerField("失敗 HTTP 狀態", default=502)
    started_at = models.DateTimeField("開始時間", auto_now_add=True)
    completed_at = models.DateTimeField("完成時間", null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "book", "scope", "resource_id", "context_hash", "request_key"],
                name="unique_prompt_idea_batch",
            ),
            models.UniqueConstraint(
                fields=["user", "book", "scope", "resource_id", "request_key"],
                condition=~models.Q(request_key="auto"), name="unique_explicit_idea_request",
            ),
        ]
        indexes = [models.Index(fields=["status", "started_at"], name="idea_batch_pending_idx")]


class PromptIdeaAttempt(models.Model):
    """HTTP 斷線後仍能找回原批次；不同開啟動作可共用同脈絡結果。"""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="prompt_idea_attempts")
    attempt_key = models.UUIDField("HTTP 取得識別")
    batch = models.ForeignKey(PromptIdeaBatch, on_delete=models.CASCADE, related_name="attempts")
    created_at = models.DateTimeField("綁定時間", auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "attempt_key"], name="unique_prompt_idea_attempt")]
