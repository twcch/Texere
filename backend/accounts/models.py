"""會員、點數流水、贊助禮包與邀請碼。

幾條貫穿整個模組的規則：

* **credits 永久有效**——入帳就是入帳，不因商品下架或設定變更而失效或刷新。
* **帳務不可竄改**——SupportPackPurchase 連 save 與 delete 都擋掉，
  商品日後改名改價也不影響已成立的交易（欄位是當時的快照）。
* **併發交給資料庫守門**——回購冷卻與邀請碼次數都用條件式 UPDATE（CAS）
  一次完成驗證與遞增，不靠應用層的先查再寫。
"""
from __future__ import annotations

import secrets
import uuid
from datetime import datetime, time, timedelta
from typing import TypedDict

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models import F, Q
from django.utils import timezone

from core.dates import current_time
from core.texts import site_text

from .validators import validate_birth_date


def next_eligible_after(at, interval_days: int):
    """回購冷卻的解鎖時刻：以**當地日曆日**為界，不是購買時間 + 24 小時。

    23:59 下單的人過了午夜就能再買，00:01 下單的也一樣等到那一天的 0 點——
    同一天買的人一律同一刻解鎖，不會因為晚幾分鐘下單就整整多等一天。
    間隔為 0（終身限購一次）時沒有解鎖時刻，回 None。
    """
    if not interval_days:
        return None
    tz = timezone.get_current_timezone()
    day = timezone.localtime(current_time(at), tz).date() + timedelta(days=interval_days)
    return timezone.make_aware(datetime.combine(day, time.min), tz)


class PurchaseStatus(TypedDict):
    """SupportPack.purchase_status() 的回傳格式；購買頁與入帳服務讀的是同一份。"""

    can_purchase: bool
    code: str
    next_eligible_at: datetime | None


def _purchase_status(code: str, next_eligible_at=None) -> PurchaseStatus:
    """只有 available 能買；其餘狀態碼都是不能買的原因，等得到的會帶上解鎖時刻。"""
    return {
        "can_purchase": code == "available",
        "code": code,
        "next_eligible_at": next_eligible_at,
    }


class SupportPackCodeSequence(models.Model):
    """贊助禮包編號的發號器：整張表只有一列，號碼只會往前走。

    刻意不從現有禮包推算下一號——未售出的禮包被刪掉後，它的號碼不會還回來重用，
    編號一旦配發就永遠代表那一個禮包，不會在日後指向別的東西。
    """

    last_serial = models.PositiveIntegerField("最後配發的序號", default=0)

    class Meta:
        verbose_name = "贊助禮包編號發號器"
        verbose_name_plural = "贊助禮包編號發號器"

    def __str__(self):
        """整張表只有一列，顯示目前配發到幾號就夠了。"""
        return f"已配發至 {self.last_serial}"

    @classmethod
    def issue(cls) -> int:
        """SQLite 以 BEGIN IMMEDIATE 讓發號交易依序執行，禮包編號另有唯一約束。"""
        with transaction.atomic():
            sequence, _ = cls.objects.get_or_create(pk=1)
            sequence.last_serial += 1
            sequence.save(update_fields=["last_serial"])
            return sequence.last_serial


class SupportPack(models.Model):
    """可一次入帳 credits 的贊助禮包，由營運端控制販售窗與回購間隔。"""

    LOCKED_AFTER_PURCHASE_FIELDS = (
        "credits",
        "price_twd",
    )

    CODE_PREFIX = "SP-"
    CODE_DIGITS = 6

    # 禮包賣出後就不能刪，名稱又可能在不同檔期重複（例如每年的「限時回饋禮包」），
    # 所以身分一律靠這組建立時配發、之後永不變動的流水編號。
    code = models.CharField("禮包編號", max_length=20, unique=True, editable=False)
    name = models.CharField("禮包名稱", max_length=60)
    credits = models.PositiveIntegerField("一次性 credits")
    price_twd = models.PositiveIntegerField(
        "售價（新台幣）",
        help_text="0 表示免費，會員按下即領取；大於 0 時透過綠界付款，付款確認後才入帳 credits。",
    )
    brief = models.CharField("一句話簡介", max_length=100, blank=True)
    features = models.TextField("內容說明", blank=True, help_text="一行一項，會依序顯示在禮包卡片。")
    is_popular = models.BooleanField("標示為推薦", default=False)
    is_active = models.BooleanField("啟用", default=True)
    sort_order = models.PositiveIntegerField("排序", default=0)
    purchase_interval_days = models.PositiveIntegerField(
        "再次購買間隔（天）",
        default=0,
        help_text=(
            "0 表示每個帳號終身只能購買一次；大於 0 時，從上次成功購買的**當天**起算，"
            "於第 N 天的 0 點（網站時區）解鎖，而不是購買時間加 N×24 小時。"
        ),
    )
    available_from = models.DateTimeField(
        "開始販售時間",
        null=True,
        blank=True,
        help_text="留空表示立即開始販售。",
    )
    available_until = models.DateTimeField(
        "結束販售時間",
        null=True,
        blank=True,
        help_text="留空表示不設定結束時間；填寫時此時間點起即不可購買。",
    )
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "贊助禮包"
        verbose_name_plural = "贊助禮包"
        ordering = ["sort_order", "price_twd", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(credits__gt=0),
                name="support_pack_credits_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(available_from__isnull=True)
                    | Q(available_until__isnull=True)
                    | Q(available_until__gt=F("available_from"))
                ),
                name="support_pack_valid_sale_window",
            ),
        ]

    def __str__(self):
        """編號才是禮包的身分：名稱可以重複、也可以隨時改。"""
        return f"{self.code}・{self.name}"

    @classmethod
    def next_code(cls) -> str:
        """向發號器取下一個編號。零填充後字串排序等同數字排序。"""
        serial = SupportPackCodeSequence.issue()
        return f"{cls.CODE_PREFIX}{serial:0{cls.CODE_DIGITS}d}"

    @property
    def price_display(self) -> str:
        """以新台幣標價；0 元顯示免費。"""
        return (
            site_text("plans.price_free") if self.price_twd == 0
            else site_text("common.amount_twd", n=f"{self.price_twd:,}")
        )

    @property
    def feature_list(self) -> list[str]:
        """特色清單：後台一行一項，空行略過。"""
        return [line.strip() for line in self.features.splitlines() if line.strip()]

    @property
    def period_label(self) -> str:
        """把冷卻天數翻成人話。

        重點在「0 點重置」四個字——間隔以當地日曆日為界，不是購買時間 + 24 小時
        （見 next_eligible_after）。
        """
        if self.purchase_interval_days == 0:
            return site_text("plans.period_once")
        if self.purchase_interval_days == 1:
            return site_text("plans.period_daily")
        return site_text("plans.period_days", n=self.purchase_interval_days)

    def availability_code(self, at=None) -> str:
        """販售狀態的機器碼：inactive／not_started／ended／available。

        與 availability_label 拆開，是為了讓程式判斷與畫面文字各走各的——
        文字改了不會弄壞判斷。
        """
        at = current_time(at)
        if not self.is_active:
            return "inactive"
        if self.available_from and at < self.available_from:
            return "not_started"
        if self.available_until and at >= self.available_until:
            return "ended"
        return "available"

    def availability_label(self, at=None) -> str:
        """販售狀態的人話版本，直接顯示在卡片上。"""
        code = self.availability_code(at)
        if code == "inactive":
            return site_text("plans.sale_inactive")
        if code == "not_started":
            return site_text("plans.sale_not_started", at=f"{timezone.localtime(self.available_from):%Y/%m/%d %H:%M}")
        if code == "ended":
            return site_text("plans.sale_ended")
        if self.available_until:
            return site_text("plans.sale_until", at=f"{timezone.localtime(self.available_until):%Y/%m/%d %H:%M}")
        return site_text("plans.sale_available")

    def purchase_status(self, user=None, at=None, *, check_sale_window=True) -> PurchaseStatus:
        """回傳前台與服務共用的可購買狀態，不信任畫面結果作為最終授權。

        check_sale_window=False 只看個人資格（限購一次、回購冷卻），給已付款的訂單入帳用：
        販售窗在下單當下已經檢查過，23:59 下單、00:01 才付完款的人不能因此變成
        「收了錢卻不給點數」。
        """
        at = current_time(at)
        availability = self.availability_code(at) if check_sale_window else "available"
        if availability != "available":
            opens_at = self.available_from if availability == "not_started" else None
            return _purchase_status(availability, opens_at)
        if user is None or not getattr(user, "is_authenticated", False) or not user.pk:
            return _purchase_status("authentication_required")

        state = SupportPackPurchaseState.objects.filter(
            user_id=user.pk,
            support_pack_id=self.pk,
        ).first()
        if state is None or state.purchase_count == 0:
            return _purchase_status("available")
        if self.purchase_interval_days == 0:
            return _purchase_status("already_purchased")
        unlocks_at = self._cooldown_ends_at(state, user)
        if unlocks_at is not None and at < unlocks_at:
            return _purchase_status("purchase_cooldown", unlocks_at)
        return _purchase_status("available")

    def _cooldown_ends_at(self, state, user):
        """這位會員的回購冷卻到什麼時候；查不到上次購買時間就當作沒有冷卻，回 None。"""
        last_purchased_at = state.last_purchased_at
        if last_purchased_at is None:
            last_purchase = self.purchases.filter(user_id=user.pk).first()
            last_purchased_at = last_purchase.purchased_at if last_purchase else None
        if last_purchased_at is None:
            return None
        return state.next_eligible_at or next_eligible_after(
            last_purchased_at, self.purchase_interval_days
        )

    def locked_field_changes(self) -> set[str]:
        """已有購買紀錄後，會改變交易含義的欄位不可再修改。"""
        if not self.pk or not self.purchases.exists():
            return set()
        original = type(self).objects.filter(pk=self.pk).values(
            *self.LOCKED_AFTER_PURCHASE_FIELDS
        ).first()
        if original is None:
            return set()
        return {
            field
            for field in self.LOCKED_AFTER_PURCHASE_FIELDS
            if original[field] != getattr(self, field)
        }

    def clean(self):
        """後台存檔前的把關：販售期間要合理，交易欄位賣出後不可再改。

        已經有人買過之後還能改 credits 或價格的話，舊交易的帳就再也對不起來；
        要調整就開一個新的禮包。
        """
        super().clean()
        errors = {}
        if (
            self.available_from
            and self.available_until
            and self.available_until <= self.available_from
        ):
            errors["available_until"] = "結束販售時間必須晚於開始販售時間。"
        locked = self.locked_field_changes()
        for field in locked:
            errors[field] = "已有購買紀錄，這個交易欄位不可再修改；請建立新的贊助禮包。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        """新禮包在寫入時配發編號；既有禮包的編號不再變動。"""
        if not self.code:
            self.code = self.next_code()
        self.full_clean()
        return super().save(*args, **kwargs)


class User(AbstractUser):
    """綴章會員。credits 供 AI 使用，以現金購買 credit 禮包取得。"""

    pen_name = models.CharField("筆名", max_length=50, blank=True, help_text="對外顯示的作者名，未填時顯示帳號。")
    avatar = models.ImageField(
        "頭像", upload_to="avatars/%Y/%m/", blank=True, db_default="",
        help_text="會員上傳並經系統裁成 256×256 WebP 的頭像；未上傳時顯示署名首字。",
    )
    # 舊會員尚未提供生日時保留 NULL；所有會員建立表單與管理指令都要求填寫。
    birth_date = models.DateField("生日", null=True, validators=[validate_birth_date])
    credits = models.IntegerField("credits 餘額", default=0)
    email_verified_at = models.DateTimeField(
        "信箱驗證時間", null=True, blank=True, editable=False,
        help_text="點過驗證信連結的時間；改信箱會清空。未驗證的信箱不作為找回帳號的憑證。",
    )
    registration_credits_granted_at = models.DateTimeField(
        "基礎 credits 發放時間",
        null=True,
        blank=True,
        editable=False,
        help_text="有值即代表這個帳號已處理過一次性註冊贈額，永遠不會重新發放。",
    )
    registration_credits_granted_amount = models.PositiveIntegerField(
        "基礎 credits 發放數",
        default=0,
        editable=False,
    )

    REQUIRED_FIELDS = [*AbstractUser.REQUIRED_FIELDS, "birth_date"]

    class Meta(AbstractUser.Meta):
        verbose_name = "會員"
        verbose_name_plural = "會員"

    @property
    def author_name(self) -> str:
        """對外顯示的署名：有筆名用筆名，沒有就退回帳號。"""
        return self.pen_name or self.username

    def is_at_least(self, age: int, on_date=None) -> bool:
        """依網站時區的日曆生日計算足歲；未知或未來生日不授權。"""
        today = timezone.localdate() if on_date is None else on_date
        try:
            birthday = self._meta.get_field("birth_date").to_python(self.birth_date)
        except (ValidationError, TypeError, ValueError):
            return False
        if birthday is None or birthday > today:
            return False
        years = today.year - birthday.year
        years -= (today.month, today.day) < (birthday.month, birthday.day)
        return years >= age

    # 帳務規則寫在 services 與 billing；兩者都匯入本模組，所以下面幾個方法到呼叫時才匯入。

    def grant_registration_credits(self, amount=None, action=None) -> int:
        """發放一次性的註冊 credits，回傳這次實際入帳的數量；已經發過的帳號回 0。"""
        from .services import grant_registration_credits

        return grant_registration_credits(self, amount=amount, action=action)

    def add_credits(self, amount: int, action: str, model_name: str = "—"):
        """入帳（amount 為負則是扣帳）並留下一筆用量紀錄。"""
        from .billing import add_credits

        return add_credits(self, amount, action, model_name)

    def reserve_credits(self, amount: int) -> bool:
        """原子預扣：餘額足夠才扣並回 True；不足時帳本不變，回 False。"""
        from .billing import reserve_credits

        return reserve_credits(self, amount)

    def settle_credits(self, reserved: int, actual_cost: int, action: str, model_name: str = "—"):
        """結算先前的預扣：多退少補，只留下實際收費的那一筆用量紀錄。"""
        from .billing import settle_credits

        return settle_credits(self, reserved, actual_cost, action, model_name)


class CreditTransaction(models.Model):
    """credits 進出的用量紀錄，顯示於「我的書櫃」。"""

    user = models.ForeignKey(User, verbose_name="會員", on_delete=models.CASCADE, related_name="transactions")
    created_at = models.DateTimeField("時間", auto_now_add=True)
    action = models.CharField("項目", max_length=200)
    model_name = models.CharField("模型", max_length=100, default="—")
    delta = models.IntegerField("credits 增減")

    class Meta:
        verbose_name = "用量紀錄"
        verbose_name_plural = "用量紀錄"
        ordering = ["-created_at"]

    def __str__(self):
        """流水上一眼看出是進是出。"""
        sign = "+" if self.delta >= 0 else "−"
        return f"{self.user} {self.action} {sign}{abs(self.delta)}"


class CreditReservation(models.Model):
    """跨 AI 呼叫的預扣。每個步驟獨立結算，不保存作品內容或提示詞。"""

    class Status(models.TextChoices):
        PENDING = "pending", "待結算"
        SETTLED = "settled", "已結算"
        REFUNDED = "refunded", "已退回"
        EXPIRED = "expired", "逾時退回"

    class Purpose(models.TextChoices):
        CHAPTER = "chapter", "章節生成"
        NOTES = "notes", "角色註記"
        RECAP = "recap", "前情摘要"
        CHAT = "chat", "對話"
        PROMPT_FILL = "prompt_fill", "提示詞補完"

    operation_id = models.UUIDField("作業識別碼", default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="credit_reservations")
    purpose = models.CharField("用途", max_length=20, choices=Purpose.choices)
    target_id = models.PositiveBigIntegerField("目標編號", null=True, blank=True)
    amount = models.PositiveIntegerField("預扣點數")
    charged_credits = models.PositiveIntegerField("實收點數", default=0)
    status = models.CharField("狀態", max_length=12, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField("預扣時間", default=timezone.now)
    expires_at = models.DateTimeField("預扣期限")
    completed_at = models.DateTimeField("結案時間", null=True, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = "點數預扣"
        indexes = [
            models.Index(fields=["expires_at"], condition=Q(status="pending"), name="credits_due"),
            models.Index(fields=["user", "expires_at"], condition=Q(status="pending"), name="user_credits_due"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["operation_id", "purpose"], name="one_hold_per_step"),
            models.CheckConstraint(
                condition=Q(amount__gt=0, charged_credits__lte=F("amount")), name="valid_held_amount",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status="pending", completed_at__isnull=True, charged_credits=0)
                    | Q(status="settled", completed_at__isnull=False)
                    | Q(status__in=["refunded", "expired"], completed_at__isnull=False, charged_credits=0)
                ),
                name="valid_hold_result",
            ),
        ]


class ImmutablePurchaseQuerySet(models.QuerySet):
    """擋掉批次的 update 與 delete。

    Model.save()／delete() 已經各擋一次，但 QuerySet 那兩個方法**不會**經過
    model，後台的批次動作與一行 `.update()` 都能繞過去——所以這裡再擋一次。
    """

    def update(self, **kwargs):
        """帳務紀錄不可修改，連批次也不行。"""
        raise TypeError("贊助禮包購買紀錄不可修改。")

    def delete(self):
        """帳務紀錄不可刪除，連批次也不行。"""
        raise TypeError("贊助禮包購買紀錄不可刪除。")


class SupportPackPurchase(models.Model):
    """成功購買的不可竄改帳務紀錄；商品異動後仍保留當時快照。"""

    user = models.ForeignKey(
        User,
        verbose_name="會員",
        on_delete=models.PROTECT,
        related_name="support_pack_purchases",
    )
    support_pack = models.ForeignKey(
        SupportPack,
        verbose_name="贊助禮包",
        on_delete=models.PROTECT,
        related_name="purchases",
    )
    purchase_sequence = models.PositiveIntegerField("購買序號")
    period_key = models.CharField("購買期間鍵", max_length=64)
    period_started_at = models.DateTimeField("本次購買期間開始")
    period_ends_at = models.DateTimeField("下次可購買時間", null=True, blank=True)
    purchased_at = models.DateTimeField("購買時間", default=timezone.now, editable=False)
    support_pack_name = models.CharField("禮包名稱快照", max_length=60)
    credits_granted = models.PositiveIntegerField("入帳 credits")
    price_twd_snapshot = models.PositiveIntegerField("售價快照（新台幣）", default=0)
    request_key = models.UUIDField("購買請求識別碼", null=True, blank=True, editable=False)
    balance_after = models.IntegerField("入帳後餘額")
    transaction = models.OneToOneField(
        CreditTransaction,
        verbose_name="點數流水",
        on_delete=models.PROTECT,
        related_name="support_pack_purchase",
    )

    objects = ImmutablePurchaseQuerySet.as_manager()

    class Meta:
        verbose_name = "贊助禮包購買紀錄"
        verbose_name_plural = "贊助禮包購買紀錄"
        ordering = ["-purchased_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "support_pack", "purchase_sequence"],
                name="unique_support_pack_purchase_sequence",
            ),
            models.UniqueConstraint(
                fields=["user", "support_pack", "period_key"],
                name="unique_support_pack_purchase_period",
            ),
            models.UniqueConstraint(
                fields=["user", "request_key"],
                name="unique_support_purchase_request",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "-purchased_at"],
                name="support_buy_user_time_idx",
            ),
            models.Index(
                fields=["support_pack", "-purchased_at"],
                name="support_buy_pack_time_idx",
            ),
        ]

    def __str__(self):
        """顯示的是當時的商品名稱快照，商品後來改名也不影響這筆帳。"""
        return f"{self.user} · {self.support_pack_name} · #{self.purchase_sequence}"

    def save(self, *args, **kwargs):
        """只允許新增。已經成立的交易不可再改，否則帳就不是帳了。"""
        if not self._state.adding:
            raise ValidationError("贊助禮包購買紀錄不可修改。")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """帳務紀錄不可刪除；要退款請另外記一筆，不要把歷史抹掉。"""
        raise ValidationError("贊助禮包購買紀錄不可刪除。")


class SupportPackPurchaseState(models.Model):
    """每位會員／禮包唯一的可購買狀態；CAS 更新用來阻擋併發重複入帳。"""

    user = models.ForeignKey(
        User,
        verbose_name="會員",
        on_delete=models.PROTECT,
        related_name="support_pack_purchase_states",
    )
    support_pack = models.ForeignKey(
        SupportPack,
        verbose_name="贊助禮包",
        on_delete=models.PROTECT,
        related_name="purchase_states",
    )
    last_purchased_at = models.DateTimeField("上次成功購買時間", null=True, blank=True)
    next_eligible_at = models.DateTimeField("下次可購買時間", null=True, blank=True)
    purchase_count = models.PositiveIntegerField("成功購買次數", default=0)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "贊助禮包購買資格"
        verbose_name_plural = "贊助禮包購買資格"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "support_pack"],
                name="unique_support_pack_purchase_state",
            ),
        ]

    def __str__(self):
        """誰、哪個禮包、買過幾次。"""
        return f"{self.user} · {self.support_pack} · {self.purchase_count}"


class InviteCode(models.Model):
    """邀請碼。全站設定切到「僅限邀請註冊」時，註冊必須填一組有效的邀請碼。

    有效與否由三件事共同決定：啟用中、在有效期間內、還沒用完次數。
    """

    ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # 去掉易混淆的 I/L/O/0/1
    SEGMENT = 4
    SEGMENTS = 2
    CODE_ATTEMPTS = 5

    code = models.CharField("邀請碼", max_length=20, unique=True, editable=False)
    note = models.CharField(
        "備註", max_length=100, blank=True, help_text="給誰用的、什麼場合發的，只有後台看得到。",
    )
    max_uses = models.PositiveIntegerField(
        "可使用次數", default=1, help_text="0 表示不限次數。",
    )
    used_count = models.PositiveIntegerField("已使用次數", default=0, editable=False)
    valid_from = models.DateTimeField(
        "開始生效時間", null=True, blank=True, help_text="留空表示立即生效。",
    )
    valid_until = models.DateTimeField(
        "失效時間", null=True, blank=True,
        help_text="留空表示不設定失效時間；填寫時此時間點起即不可使用。",
    )
    is_active = models.BooleanField(
        "啟用", default=True, help_text="停用後即使還在有效期間、次數也沒用完，一樣不能用。",
    )
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "邀請碼"
        verbose_name_plural = "邀請碼"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(valid_from__isnull=True)
                    | Q(valid_until__isnull=True)
                    | Q(valid_until__gt=F("valid_from"))
                ),
                name="invite_code_valid_window",
            ),
        ]

    def __str__(self):
        """邀請碼本身就是它的名字。"""
        return self.code

    @classmethod
    def generate_code(cls) -> str:
        """隨機而非流水號：邀請碼要猜不到才有意義。"""
        raw = "".join(
            secrets.choice(cls.ALPHABET) for _ in range(cls.SEGMENT * cls.SEGMENTS)
        )
        return "-".join(
            raw[i : i + cls.SEGMENT] for i in range(0, len(raw), cls.SEGMENT)
        )

    def save(self, *args, **kwargs):
        """新邀請碼在寫入時配發代碼；既有的不再變動。"""
        if self.code:
            return super().save(*args, **kwargs)
        for _ in range(self.CODE_ATTEMPTS):
            self.code = self.generate_code()
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                # 只有撞碼才重試；其他約束（有效期間）照原樣往外拋
                if not type(self).objects.filter(code=self.code).exists():
                    raise
                self.code = ""
        raise IntegrityError("連續產生的邀請碼都已存在，請再試一次。")

    def unusable_reason(self, at=None) -> str:
        """不能用的話回傳原因代碼，可以用則回空字串。"""
        at = current_time(at)
        if not self.is_active:
            return "inactive"
        if self.valid_from and at < self.valid_from:
            return "not_started"
        if self.valid_until and at >= self.valid_until:
            return "expired"
        if self.max_uses and self.used_count >= self.max_uses:
            return "exhausted"
        return ""

    def status_label(self, at=None) -> str:
        """後台清單上的狀態文字：可使用／已停用／尚未生效／已過期／已用完。"""
        reason = self.unusable_reason(at)
        return {
            "": "可使用",
            "inactive": "已停用",
            "not_started": "尚未生效",
            "expired": "已過期",
            "exhausted": "已用完",
        }[reason]

    def claim(self, at=None) -> bool:
        """佔用一次使用額度。

        以單一條件式 UPDATE 同時驗證與遞增：兩個人同時拿同一組碼註冊，
        也不會超過設定的次數。回傳有沒有搶到。
        """
        at = current_time(at)
        query = type(self).objects.filter(pk=self.pk, is_active=True)
        query = query.filter(Q(valid_from__isnull=True) | Q(valid_from__lte=at))
        query = query.filter(Q(valid_until__isnull=True) | Q(valid_until__gt=at))
        # 表單驗證後後台仍可能調整上限；條件須比較資料庫當前值，不能沿用舊實例。
        query = query.filter(Q(max_uses=0) | Q(used_count__lt=F("max_uses")))
        claimed = query.update(used_count=F("used_count") + 1, updated_at=at)
        return bool(claimed)


class InviteRedemption(models.Model):
    """邀請碼的使用紀錄：誰用哪一組碼進來的。"""

    invite_code = models.ForeignKey(
        InviteCode, verbose_name="邀請碼", on_delete=models.CASCADE, related_name="redemptions",
    )
    user = models.OneToOneField(
        User, verbose_name="會員", on_delete=models.CASCADE, related_name="invite_redemption",
    )
    code_snapshot = models.CharField("邀請碼快照", max_length=20)
    redeemed_at = models.DateTimeField("使用時間", default=timezone.now, editable=False)

    class Meta:
        verbose_name = "邀請碼使用紀錄"
        verbose_name_plural = "邀請碼使用紀錄"
        ordering = ["-redeemed_at", "-pk"]

    def __str__(self):
        """碼是快照：邀請碼日後被刪掉，也還看得出當初是用哪一組進來的。"""
        return f"{self.code_snapshot} · {self.user}"


class UserRecoveryCode(models.Model):
    """只有登入會員明確設定才建立；碼為高熵亂數，只保存不可逆摘要。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recovery_codes")
    digest = models.CharField(max_length=64, unique=True, editable=False)
    password_fingerprint = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, editable=False)


class AdminAuthenticator(models.Model):
    """只允許維運指令佈建，輪替 revision 使所有舊驗證狀態失效。"""

    user = models.OneToOneField(User, primary_key=True, on_delete=models.CASCADE)
    secret_ciphertext = models.BinaryField(editable=False)
    revision = models.UUIDField(default=uuid.uuid4, editable=False)
    last_counter = models.PositiveBigIntegerField(editable=False)
    enrolled_at = models.DateTimeField(auto_now=True)


class LoginDevice(models.Model):
    """登入中的工作階段。前端只收到獨立 UUID，工作階段到期清理時一起移除。"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    session = models.OneToOneField("sessions.Session", on_delete=models.CASCADE, editable=False)
    device = models.CharField(max_length=48)
    network = models.CharField(max_length=48, blank=True)
    signed_in_at = models.DateTimeField(default=timezone.now, null=True)


class SecurityNotice(models.Model):
    """即使信箱未驗證或郵件服務停用，會員也能查閱最近幾次安全提醒。"""

    class Kind(models.TextChoices):
        FIRST_SEEN = "first_seen", "新裝置登入"
        DIFFERENT_NETWORK = "network", "不同網段登入"
        FAILED_LOGINS = "failed_logins", "多次登入失敗"
        FAILED_MFA = "failed_mfa", "多次後台驗證失敗"

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    kind = models.CharField(choices=Kind.choices, max_length=24)
    created_at = models.DateTimeField(default=timezone.now)


from .support_models import RecoveryRequest  # noqa: E402, F401
