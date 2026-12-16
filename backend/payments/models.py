"""付款訂單：一次「按下購買 → 去綠界付款 → 回來入帳」的完整紀錄。

幾條規則：

* **一次結帳一張單、一組編號**。綠界的 MerchantTradeNo 用過就不能再用（連沒付款的也一樣，
  會回 10300028），所以每次按下購買都開新單，不回收舊單。
* **訂單保存下單當下的條款快照**（禮包名稱、credits 與現金金額）。
  付款成功後照快照入帳，後台之後調價也不影響已經下單的人。
* **錢是事實**：付款失敗的單之後若收到已驗證的付款成功，仍會轉成已付款；
  已付款卻無法入帳（例如同一個限購禮包付了兩次）就停在「待人工處理」，
  絕不重複入帳，也不假裝沒收到錢。
* 訂單只增不刪，狀態只由 payments.services 推進；後台唯讀。
"""
from __future__ import annotations

import secrets

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from core.texts import site_text


class PaymentOrder(models.Model):
    """credit 禮包的現金付款訂單；舊制儲值單只留作對帳紀錄。"""

    class Kind(models.TextChoices):
        """新訂單一律是 credit 禮包；舊制儲值單已停用，只保留當時的金額與綠界紀錄。"""

        SUPPORT_PACK = "support_pack", "credit 禮包"
        COIN_TOPUP = "coin_topup", "舊制儲值（已停用）"

    class Status(models.TextChoices):
        """訂單狀態。pending／failed 還可能收到付款；paid／needs_review 已經定案。"""

        PENDING = "pending", "等待付款"
        PAID = "paid", "已付款入帳"
        FAILED = "failed", "付款未完成"
        NEEDS_REVIEW = "needs_review", "已付款・待人工處理"

    # 還可能被一筆付款成功推進的狀態
    OPEN_STATUSES = (Status.PENDING, Status.FAILED)

    NO_PREFIX = "TX"
    NO_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    NO_RANDOM_LENGTH = 6
    NO_ATTEMPTS = 5

    # 編號同時是綠界的 MerchantTradeNo：最多 20 碼英數字。
    merchant_trade_no = models.CharField(
        "訂單編號", max_length=20, unique=True, editable=False,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="會員",
        on_delete=models.PROTECT,
        related_name="payment_orders",
    )
    kind = models.CharField(
        "訂單類型", max_length=20, choices=Kind.choices, default=Kind.SUPPORT_PACK,
    )
    support_pack = models.ForeignKey(
        "accounts.SupportPack",
        verbose_name="贊助禮包",
        on_delete=models.PROTECT,
        related_name="payment_orders",
        null=True,
        blank=True,
    )
    support_pack_name = models.CharField("禮包名稱快照", max_length=60, blank=True)
    credits = models.PositiveIntegerField("入帳 credits 快照", default=0)
    amount_twd = models.PositiveIntegerField("訂單金額（新台幣）")
    environment = models.CharField("綠界環境", max_length=20)
    merchant_id = models.CharField("特店編號", max_length=10)
    status = models.CharField(
        "狀態", max_length=20, choices=Status.choices, default=Status.PENDING,
    )
    failure_code = models.CharField(
        "未入帳原因", max_length=40, blank=True,
        help_text="待人工處理或付款未完成時的原因代碼，例如 already_purchased、amount_mismatch。",
    )
    ecpay_trade_no = models.CharField("綠界交易編號", max_length=20, blank=True)
    payment_type = models.CharField("付款方式", max_length=40, blank=True)
    payment_date = models.DateTimeField("綠界付款時間", null=True, blank=True)
    rtn_code = models.CharField("綠界回傳碼", max_length=20, blank=True)
    rtn_msg = models.CharField("綠界回傳訊息", max_length=200, blank=True)
    simulate_paid = models.BooleanField(
        "模擬付款", default=False,
        help_text="綠界後台按「模擬付款」送來的通知。不是真的付款，正式環境不會據此入帳。",
    )
    payment_info = models.JSONField(
        "繳費資訊", default=dict, blank=True,
        help_text="ATM 虛擬帳號、超商代碼或條碼等取號結果。",
    )
    return_task = models.CharField(
        "補值來源", max_length=2048, blank=True, default="", editable=False,
        help_text="有時效且綁定會員的簽章來源；只含資源 ID，不含稿件或提示。",
    )
    purchase = models.OneToOneField(
        "accounts.SupportPackPurchase",
        verbose_name="購買紀錄",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payment_order",
    )
    created_at = models.DateTimeField("建立時間", default=timezone.now, editable=False)
    updated_at = models.DateTimeField("更新時間", auto_now=True)
    paid_at = models.DateTimeField("入帳時間", null=True, blank=True)
    last_queried_at = models.DateTimeField("上次向綠界查詢", null=True, blank=True)

    class Meta:
        verbose_name = "付款訂單"
        verbose_name_plural = "付款訂單"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_twd__gt=0),
                name="payment_order_amount_positive",
            ),
            models.CheckConstraint(
                # 舊制儲值單當年入帳的金幣流水已隨金幣移除，只留付款事實。
                condition=(
                    ~models.Q(status="paid")
                    | models.Q(kind="support_pack", purchase__isnull=False)
                    | models.Q(kind="coin_topup")
                ),
                name="payment_order_paid_has_ledger",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="support_pack", support_pack__isnull=False)
                    | models.Q(kind="coin_topup", support_pack__isnull=True, credits=0, purchase__isnull=True)
                ),
                name="payment_order_kind_matches_payload",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="payment_order_user_time_idx"),
            models.Index(fields=["status", "created_at"], name="payment_order_status_idx"),
        ]

    def __str__(self):
        """編號就是訂單的身分，後面帶上買的是什麼。"""
        label = self.get_kind_display() if self.kind == self.Kind.COIN_TOPUP else self.support_pack_name
        return f"{self.merchant_trade_no}・{label}"

    @classmethod
    def generate_no(cls, at=None) -> str:
        """TX + 年月日時分秒（12 碼）+ 6 碼隨機英數，剛好 20 碼。

        不用流水號：綠界的公開測試特店是所有開發者共用的，流水號很容易撞到
        別人已經送過的單（綠界會回「訂單編號重覆」）。時間在前，排序與人工查帳都方便。
        """
        moment = timezone.localtime(at or timezone.now())
        suffix = "".join(
            secrets.choice(cls.NO_ALPHABET) for _ in range(cls.NO_RANDOM_LENGTH)
        )
        return f"{cls.NO_PREFIX}{moment:%y%m%d%H%M%S}{suffix}"

    def save(self, *args, **kwargs):
        """新訂單在寫入時配發編號；撞號（機率極低）就換一組重試。"""
        if self.merchant_trade_no:
            return super().save(*args, **kwargs)
        for _ in range(self.NO_ATTEMPTS):
            self.merchant_trade_no = self.generate_no(self.created_at)
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                if not type(self).objects.filter(
                    merchant_trade_no=self.merchant_trade_no
                ).exists():
                    raise
                self.merchant_trade_no = ""
        raise IntegrityError("連續產生的訂單編號都已存在，請再試一次。")

    def delete(self, *args, **kwargs):
        """訂單是金流的對帳依據，不刪。"""
        raise TypeError("付款訂單不可刪除。")

    @property
    def is_open(self) -> bool:
        """還可能被一筆付款成功推進（等待付款或付款未完成）。"""
        return self.status in self.OPEN_STATUSES

    @property
    def amount_display(self) -> str:
        """畫面上的金額。"""
        return site_text("common.amount_twd", n=f"{self.amount_twd:,}")

    def get_status_display(self) -> str:
        """狀態值是金流契約，顯示文案則由後台設定。"""
        if self.status not in self.Status.values:
            return self.status
        return site_text(f"payment.status_{self.status}")

    @property
    def is_stage(self) -> bool:
        """是不是在綠界測試環境成立的單（不會真的扣款）。"""
        return self.environment == "stage"
