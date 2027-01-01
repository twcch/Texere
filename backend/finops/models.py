"""供應商成本以十億分之一美元的整數保存，防止 SQLite 浮點加總影響預算放行。"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

SCALE = 1_000_000_000


def money(value):
    return format(Decimal(value) / SCALE, ".9f") if value is not None else None


def optional_rate(label, help_text=""):
    return models.DecimalField(
        label, decimal_places=6, max_digits=14, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.000001"))], help_text=help_text,
    )


class Policy(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    daily_usd = optional_rate("全站每日預算（USD）", "留白停用。啟用時未設定單次保留額的模型暫停送出。")
    daily_calls = models.PositiveIntegerField(
        "每人每日上游請求上限", default=0, help_text="含自動續寫與重試。0 表示不限制。",
    )
    credit_twd = optional_rate("每點估值（NT$）", "計算模型估算收入。留白不試算收入與毛利。")
    usd_twd = optional_rate("每美元折合新台幣", "換算成本與估算毛利。留白不試算毛利。")
    low_balance_usd = optional_rate("供應商餘額低於此金額時通知（USD）", "需另設專用查詢金鑰。")
    failure_limit = models.PositiveIntegerField("連續失敗暫停門檻", default=5, help_text="0 停用自動暫停。")
    cooldown_minutes = models.PositiveIntegerField(
        "暫停分鐘數", default=15, validators=[MinValueValidator(1), MaxValueValidator(1440)],
    )
    volume_warning = models.PositiveIntegerField("每人每日請求達幾次提醒", default=100, help_text="0 停用。")
    free_warning = models.PositiveIntegerField("每人每日免費禮包達幾筆提醒", default=5, help_text="0 停用。")
    network_warning = models.PositiveIntegerField(
        "同網段一天獲得免費點數人數達幾人提醒", default=10, help_text="需啟用活動紀錄。0 停用。",
    )

    class Meta:
        verbose_name = verbose_name_plural = "每日預算與風控設定"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="finops_single_policy")]

    @classmethod
    def current(cls):
        return cls.objects.filter(pk=1).first() or cls()

    def __str__(self):
        return "全站預算與警示"


class ModelGuard(models.Model):
    model_ref = models.CharField("OpenRouter 模型 ID", max_length=100, unique=True)
    reserve_usd = optional_rate("單次保留額（USD）", "涵蓋最大輸入及輸出。供應商回報超過此額會鎖定模型。")
    disabled = models.BooleanField("手動停用", default=False)
    overspent = models.BooleanField("超額鎖定", default=False, editable=False)
    failures = models.PositiveIntegerField("連續失敗", default=0, editable=False)
    paused_until = models.DateTimeField("暫停至", null=True, editable=False)

    class Meta:
        verbose_name = verbose_name_plural = "模型預算及暫停狀態"

    def __str__(self):
        return self.model_ref


class ProviderUse(models.Model):
    class State(models.TextChoices):
        RUNNING = "running", "呼叫中"
        SUCCESS = "success", "完成"
        FAILURE = "failure", "失敗"
        DISCONNECT = "disconnect", "中斷"
        RETRY = "retry", "格式不支援，結束本次嘗試"

    day = models.DateField("預算日期")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="會員", on_delete=models.SET_NULL, null=True)
    model_ref = models.CharField("模型 ID", max_length=100)
    state = models.CharField("結果", max_length=12, choices=State, default=State.RUNNING)
    reserved = models.PositiveBigIntegerField("預留（奈美元）")
    cost = models.PositiveBigIntegerField("實際成本（奈美元）", null=True)
    credits = models.PositiveIntegerField("實扣點數", null=True)
    credit_twd = optional_rate("呼叫時每點估值")
    usd_twd = optional_rate("呼叫時匯率")
    started_at = models.DateTimeField("開始", default=timezone.now)
    finished_at = models.DateTimeField("結束", null=True)

    class Meta:
        verbose_name = verbose_name_plural = "供應商成本明細"
        indexes = [
            models.Index(fields=["day", "user"], name="finops_day_user"),
            models.Index(fields=["day", "model_ref"], name="finops_day_model"),
            models.Index(
                fields=["day"], condition=models.Q(reserved=0, cost__isnull=True), name="finops_unknown_no_hold",
            ),
        ]

    def __str__(self):
        return f"{self.day} · {self.model_ref} · #{self.pk}"


class DailyReport(models.Model):
    day = models.DateField("日期", primary_key=True)
    exposure = models.PositiveBigIntegerField("已占用預算（奈美元）", default=0)
    snapshot = models.JSONField("統計快照", default=dict)
    updated_at = models.DateTimeField("統計時間", null=True)
    checked_at = models.DateTimeField("帳本核對時間", null=True)
    mismatches = models.PositiveIntegerField("帳本異常人數", null=True)
    notice_log = models.JSONField("上次警示通知時間", default=dict)

    class Meta:
        verbose_name = verbose_name_plural = "每日成本與對帳"

    def __str__(self):
        return str(self.day)
