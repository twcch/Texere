"""背景通知與匿名統計。成功送達即刪除傳送內容。"""
from django.db import models
from django.utils import timezone


class MailJob(models.Model):
    payload = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)
    due = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    failed = models.BooleanField(default=False)


class Snapshot(models.Model):
    """每五分鐘的站台統計，不含個人資料。"""

    measured_at = models.DateTimeField(primary_key=True)
    report = models.JSONField()
