"""把月費方案制整個換成一次性的贊助禮包。

不是砍掉重建：舊的方案與點數包先搬進 SupportPack（同名的自動加序號避開衝突），
會員身上的方案欄位再一併移除。已經入帳的 credits 與流水完全不受影響——
credits 一旦入帳就永久有效，不因商品下架而失效。
"""

from datetime import timedelta

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models
from django.db.models import F, Q, Sum


def _unique_pack_name(SupportPack, raw_name):
    """替搬過來的禮包取一個不撞名的名字。

    方案與點數包可能同名，但 SupportPack.name 是唯一的；撞到就在後面加「（2）」、
    「（3）」直到空出來為止，順便把長度壓在 60 字內。
    """
    base = (str(raw_name or "贊助禮包").strip() or "贊助禮包")[:60]
    if not SupportPack.objects.filter(name=base).exists():
        return base
    number = 2
    while True:
        suffix = f"（{number}）"
        candidate = f"{base[:60 - len(suffix)]}{suffix}"
        if not SupportPack.objects.filter(name=candidate).exists():
            return candidate
        number += 1


def migrate_support_catalog(apps, schema_editor):
    """把舊的方案與點數包搬進 SupportPack，並替既有會員補上購買狀態。

    搬而不是重建：站上賣過的東西要留得下歷史，會員的購買紀錄才對得起來。
    """
    Plan = apps.get_model("accounts", "Plan")
    CreditPack = apps.get_model("accounts", "CreditPack")
    CreditTransaction = apps.get_model("accounts", "CreditTransaction")
    SupportPack = apps.get_model("accounts", "SupportPack")
    SupportPackPurchase = apps.get_model("accounts", "SupportPackPurchase")
    SupportPackPurchaseState = apps.get_model("accounts", "SupportPackPurchaseState")
    User = apps.get_model("accounts", "User")
    SiteConfiguration = apps.get_model("core", "SiteConfiguration")

    default_plan = (
        Plan.objects.filter(is_default=True).order_by("sort_order", "price_twd", "pk").first()
        or Plan.objects.filter(price_twd=0).order_by("sort_order", "pk").first()
    )
    if default_plan is not None:
        config, _ = SiteConfiguration.objects.get_or_create(pk=1)
        config.registration_credits = default_plan.monthly_credits
        config.save(update_fields=["registration_credits"])

    paid_plans = Plan.objects.filter(price_twd__gt=0).order_by("sort_order", "pk")
    if default_plan is not None:
        paid_plans = paid_plans.exclude(pk=default_plan.pk)
    plan_to_pack = {}
    for plan in paid_plans:
        credits_text = f"{plan.monthly_credits:,}"
        support_pack = SupportPack.objects.create(
            name=_unique_pack_name(SupportPack, plan.name),
            credits=plan.monthly_credits,
            price_twd=plan.price_twd,
            brief=f"一次入帳 {credits_text} credits，點數永久有效。",
            features=(
                f"一次入帳 {credits_text} credits\n"
                "credits 永久有效\n"
                "購買成功後 30 天可再次購買"
            ),
            is_popular=plan.is_popular,
            is_active=plan.is_active,
            sort_order=plan.sort_order,
            # 舊付費方案原本每 30 天才可再次取得額度；轉成從上次購買起算 30 天。
            purchase_interval_days=30,
        )
        plan_to_pack[plan.pk] = support_pack

    for pack in CreditPack.objects.all().order_by("sort_order", "pk"):
        credits_text = f"{pack.credits:,}"
        SupportPack.objects.create(
            name=_unique_pack_name(SupportPack, f"{pack.credits:,} credits 贊助禮包"),
            credits=pack.credits,
            price_twd=pack.price_twd,
            brief=f"一次入帳 {credits_text} credits，點數永久有效。",
            features=(
                f"一次入帳 {credits_text} credits\n"
                "credits 永久有效\n"
                "購買成功後 30 天可再次購買"
            ),
            is_active=pack.is_active,
            sort_order=pack.sort_order,
            purchase_interval_days=30,
        )

    # 舊付費方案已入帳的會員，必須連同當期資格一併遷移，否則遷移後會立刻
    # 再買同名禮包並重複取得 credits。這裡只引用原有入帳流水，不動餘額。
    paid_plan_users = User.objects.exclude(plan_id__isnull=True).order_by("pk")
    for user in paid_plan_users.iterator():
        support_pack = plan_to_pack.get(user.plan_id)
        if support_pack is None:
            continue
        plan = Plan.objects.get(pk=user.plan_id)
        purchased_at = (
            user.plan_started_at
            or user.plan_credits_granted_at
            or user.date_joined
            or django.utils.timezone.now()
        )
        next_eligible_at = user.plan_expires_at or (purchased_at + timedelta(days=30))
        credits_granted = user.plan_credits_granted or plan.monthly_credits

        candidates = CreditTransaction.objects.filter(
            user_id=user.pk,
            delta=credits_granted,
        )
        if plan.name:
            named = candidates.filter(action__contains=plan.name)
            if named.exists():
                candidates = named
        transaction_row = None
        granted_at = user.plan_credits_granted_at or purchased_at
        if granted_at is not None:
            transaction_row = candidates.filter(
                created_at__gte=granted_at - timedelta(minutes=5),
                created_at__lte=granted_at + timedelta(minutes=5),
            ).order_by("-created_at", "-pk").first()
        if transaction_row is None:
            transaction_row = candidates.order_by("-created_at", "-pk").first()
        if transaction_row is None:
            # 極舊資料可能只有餘額、沒有流水；建立 0 額遷移標記，避免偽造第二次入帳。
            transaction_row = CreditTransaction.objects.create(
                user_id=user.pk,
                action=f"舊方案資格遷移：{plan.name}（原 credits 不重複入帳）",
                model_name="—",
                delta=0,
            )

        balance_after = CreditTransaction.objects.filter(user_id=user.pk).filter(
            Q(created_at__lt=transaction_row.created_at)
            | Q(created_at=transaction_row.created_at, pk__lte=transaction_row.pk)
        ).aggregate(total=Sum("delta"))["total"]
        if balance_after is None:
            balance_after = user.credits

        SupportPackPurchase.objects.create(
            user_id=user.pk,
            support_pack_id=support_pack.pk,
            purchase_sequence=1,
            period_key="legacy-plan",
            period_started_at=purchased_at,
            period_ends_at=next_eligible_at,
            purchased_at=purchased_at,
            support_pack_name=support_pack.name,
            credits_granted=credits_granted,
            price_twd_snapshot=plan.price_twd,
            balance_after=balance_after,
            transaction_id=transaction_row.pk,
        )
        SupportPackPurchaseState.objects.create(
            user_id=user.pk,
            support_pack_id=support_pack.pk,
            last_purchased_at=purchased_at,
            next_eligible_at=next_eligible_at,
            purchase_count=1,
        )

    # 既有餘額與流水完全不動，也不追溯補發；標記 0 表示遷移前帳號已處理。
    User.objects.filter(registration_credits_granted_at__isnull=True).update(
        registration_credits_granted_at=F("date_joined"),
        registration_credits_granted_amount=0,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0004_user_plan_expires_at_user_plan_started_at_and_more"),
        ("core", "0003_registration_credits"),
    ]

    operations = [
        migrations.CreateModel(
            name="SupportPack",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=60, unique=True, verbose_name="禮包名稱")),
                ("credits", models.PositiveIntegerField(verbose_name="一次性 credits")),
                ("price_twd", models.PositiveIntegerField(verbose_name="售價（新台幣）")),
                ("brief", models.CharField(blank=True, max_length=100, verbose_name="一句話簡介")),
                ("features", models.TextField(blank=True, help_text="一行一項，會依序顯示在禮包卡片。", verbose_name="內容說明")),
                ("is_popular", models.BooleanField(default=False, verbose_name="標示為推薦")),
                ("is_active", models.BooleanField(default=True, verbose_name="啟用")),
                ("sort_order", models.PositiveIntegerField(default=0, verbose_name="排序")),
                ("purchase_interval_days", models.PositiveIntegerField(default=0, help_text="0 表示每個帳號終身只能購買一次；大於 0 時，從上次成功購買時間起算。", verbose_name="再次購買間隔（天）")),
                ("available_from", models.DateTimeField(blank=True, help_text="留空表示立即開始販售。", null=True, verbose_name="開始販售時間")),
                ("available_until", models.DateTimeField(blank=True, help_text="留空表示不設定結束時間；填寫時此時間點起即不可購買。", null=True, verbose_name="結束販售時間")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="建立時間")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新時間")),
            ],
            options={
                "verbose_name": "贊助禮包",
                "verbose_name_plural": "贊助禮包",
                "ordering": ["sort_order", "price_twd", "pk"],
                "constraints": [
                    models.CheckConstraint(condition=Q(("credits__gt", 0)), name="support_pack_credits_positive"),
                    models.CheckConstraint(condition=Q(("available_from__isnull", True), ("available_until__isnull", True), ("available_until__gt", F("available_from")), _connector="OR"), name="support_pack_valid_sale_window"),
                ],
            },
        ),
        migrations.AddField(
            model_name="user",
            name="registration_credits_granted_amount",
            field=models.PositiveIntegerField(default=0, editable=False, verbose_name="基礎 credits 發放數"),
        ),
        migrations.AddField(
            model_name="user",
            name="registration_credits_granted_at",
            field=models.DateTimeField(blank=True, editable=False, help_text="有值即代表這個帳號已處理過一次性註冊贈額，永遠不會重新發放。", null=True, verbose_name="基礎 credits 發放時間"),
        ),
        migrations.CreateModel(
            name="SupportPackPurchaseState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("last_purchased_at", models.DateTimeField(blank=True, null=True, verbose_name="上次成功購買時間")),
                ("next_eligible_at", models.DateTimeField(blank=True, null=True, verbose_name="下次可購買時間")),
                ("purchase_count", models.PositiveIntegerField(default=0, verbose_name="成功購買次數")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新時間")),
                ("support_pack", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="purchase_states", to="accounts.supportpack", verbose_name="贊助禮包")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="support_pack_purchase_states", to=settings.AUTH_USER_MODEL, verbose_name="會員")),
            ],
            options={
                "verbose_name": "贊助禮包購買資格",
                "verbose_name_plural": "贊助禮包購買資格",
                "constraints": [
                    models.UniqueConstraint(fields=("user", "support_pack"), name="unique_support_pack_purchase_state"),
                ],
            },
        ),
        migrations.CreateModel(
            name="SupportPackPurchase",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("purchase_sequence", models.PositiveIntegerField(verbose_name="購買序號")),
                ("period_key", models.CharField(max_length=64, verbose_name="購買期間鍵")),
                ("period_started_at", models.DateTimeField(verbose_name="本次購買期間開始")),
                ("period_ends_at", models.DateTimeField(blank=True, null=True, verbose_name="下次可購買時間")),
                ("purchased_at", models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name="購買時間")),
                ("support_pack_name", models.CharField(max_length=60, verbose_name="禮包名稱快照")),
                ("credits_granted", models.PositiveIntegerField(verbose_name="入帳 credits")),
                ("price_twd_snapshot", models.PositiveIntegerField(verbose_name="售價快照（新台幣）")),
                ("balance_after", models.IntegerField(verbose_name="入帳後餘額")),
                ("support_pack", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="purchases", to="accounts.supportpack", verbose_name="贊助禮包")),
                ("transaction", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="support_pack_purchase", to="accounts.credittransaction", verbose_name="點數流水")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="support_pack_purchases", to=settings.AUTH_USER_MODEL, verbose_name="會員")),
            ],
            options={
                "verbose_name": "贊助禮包購買紀錄",
                "verbose_name_plural": "贊助禮包購買紀錄",
                "ordering": ["-purchased_at", "-pk"],
                "indexes": [
                    models.Index(fields=["user", "-purchased_at"], name="support_buy_user_time_idx"),
                    models.Index(fields=["support_pack", "-purchased_at"], name="support_buy_pack_time_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(fields=("user", "support_pack", "purchase_sequence"), name="unique_support_pack_purchase_sequence"),
                    models.UniqueConstraint(fields=("user", "support_pack", "period_key"), name="unique_support_pack_purchase_period"),
                ],
            },
        ),
        # 刪除舊方案欄位後無法可靠重建帳務事實；不提供 reverse_code，讓 Django
        # 在任何反向 DDL 執行前明確拒絕，復原只能使用遷移前資料庫備份。
        migrations.RunPython(migrate_support_catalog),
        migrations.RemoveField(model_name="user", name="plan"),
        migrations.RemoveField(model_name="user", name="plan_credits_granted"),
        migrations.RemoveField(model_name="user", name="plan_credits_granted_at"),
        migrations.RemoveField(model_name="user", name="plan_expires_at"),
        migrations.RemoveField(model_name="user", name="plan_started_at"),
        migrations.DeleteModel(name="CreditPack"),
        migrations.DeleteModel(name="Plan"),
    ]
