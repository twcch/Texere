"""人工核身申請不連結會員，避免把填寫的帳號或信箱當成身分證明。"""
import uuid

from django.db import models


class RecoveryRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待受理"
        REVIEWING = "reviewing", "處理中"
        CLOSED = "closed", "已結案"

    reference = models.UUIDField("案件編號", default=uuid.uuid4, unique=True, editable=False)
    request_key = models.UUIDField(unique=True, editable=False)
    owner_digest = models.CharField(max_length=64, editable=False)
    fingerprint = models.CharField(max_length=64, editable=False)
    account_name = models.CharField("申請人填寫的帳號", max_length=150)
    contact_email = models.EmailField("聯絡信箱（未驗證）")
    details = models.TextField("申請說明", max_length=2000, blank=True)
    status = models.CharField("受理狀態", max_length=12, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField("申請時間", auto_now_add=True)
    updated_at = models.DateTimeField("處理時間", auto_now=True)

    class Meta:
        verbose_name = "人工核身申請"
        verbose_name_plural = "人工核身申請"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return str(self.reference)
