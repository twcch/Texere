"""續寫位置、站內通知偏好與 AI 設定歷史；不保存或變更帳務。"""
from django.conf import settings
from django.db import models


class WorkspaceVisit(models.Model):
    book = models.OneToOneField("books.Book", on_delete=models.CASCADE, related_name="workspace_visit")
    chapter = models.ForeignKey("books.Chapter", on_delete=models.SET_NULL, null=True)
    tab = models.CharField(max_length=16, default="write")
    visited_at = models.DateTimeField(auto_now=True)


class InboxPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    updates = models.BooleanField(default=True)
    # 每日 email 摘要：只寄未讀筆數與收件匣連結，不複製任何內容；須已驗證信箱。
    email_digest = models.BooleanField(default=False, db_default=False)
    digest_sent_at = models.DateTimeField(null=True, blank=True)


class SettingChange(models.Model):
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="setting_changes")
    scope = models.CharField(max_length=16)
    resource_id = models.PositiveBigIntegerField()
    before = models.JSONField()
    after = models.JSONField()
    charged_credits = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
