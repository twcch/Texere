"""會員與計費：一次性發放、購買限制、不可竄改的帳，以及邀請碼。

這一組測試守的是**錢**與**入場資格**，所以特別在意邊界與併發：

* 基礎 credits 每個帳號只發一次，不論從哪個入口建立帳號；
* 免費禮包直接領取；付費禮包只在付款確認後，依訂單快照（PurchaseTerms）入帳；
* 回購冷卻以**當地日曆日**為界（不是 +24 小時），所以每一則都指定台北時區；
* 帳一旦成立就改不動、刪不掉，商品日後改名改價也不影響舊帳；
* 邀請碼的次數上限由條件式 UPDATE 守門，兩個人同時用同一組碼也不會超額。
"""
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.contrib import admin as django_admin
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import ActivityLog
from books.views import _support_pack_card
from core.models import SiteConfiguration
from core.texts import site_text
from payments.models import PaymentOrder

from .models import (
    CreditTransaction,
    InviteCode,
    InviteRedemption,
    SupportPack,
    SupportPackPurchase,
    SupportPackPurchaseState,
    User,
)
from .services import PurchaseTerms, SupportPackPurchaseError, purchase_support_pack

TAIPEI = ZoneInfo("Asia/Taipei")


def at(year, month, day, hour=0, minute=0):
    """組一個台北時區的時刻。回購冷卻以當地日曆日為界，測試必須指定時區。"""
    return datetime(year, month, day, hour, minute, tzinfo=TAIPEI)


def settle(user, pack, at=None, **terms):
    """付費禮包付款確認後，金流帶著下單快照入帳的方式（同 payments.services._grant）。"""
    snapshot = {
        "name": pack.name,
        "credits": pack.credits,
        "price_twd": pack.price_twd,
        "action": site_text("tx.payment_purchase", pack=pack.name, order="TX-TEST"),
    }
    snapshot.update(terms)
    return purchase_support_pack(user=user, support_pack=pack, at=at, terms=PurchaseTerms(**snapshot))


class RegistrationCreditTests(TestCase):
    """註冊時發放的一次性基礎 credits：發得準、只發一次、失敗就整筆回滾。"""

    def setUp(self):
        """把註冊 credits 調成固定值，測試才有可預期的數字。"""
        cache.clear()
        config = SiteConfiguration.get()
        config.registration_credits = 425
        config.save(update_fields=["registration_credits"])

    def test_registration_grants_configured_credits_exactly_once(self):
        """基礎 credits 每個帳號只發一次，重複呼叫不會再入帳。"""
        response = self.client.post(
            reverse("accounts:register"),
            {
                "username": "new-writer",
                "email": "new-writer@example.com",
                "birth_date": "1990-01-01",
                "password1": "Safe-Registration-Password-2026!",
                "password2": "Safe-Registration-Password-2026!",
            },
        )

        self.assertRedirects(
            response,
            reverse("books:home"),
            fetch_redirect_response=False,
        )
        user = User.objects.get(username="new-writer")
        self.assertEqual(user.credits, 425)
        self.assertEqual(user.registration_credits_granted_amount, 425)
        self.assertIsNotNone(user.registration_credits_granted_at)
        self.assertEqual(
            list(user.transactions.values_list("delta", flat=True)),
            [425],
        )

        granted_again = user.grant_registration_credits(999, "不可再次入帳")
        user.refresh_from_db()
        self.assertEqual(granted_again, 0)
        self.assertEqual(user.credits, 425)
        self.assertEqual(user.registration_credits_granted_amount, 425)
        self.assertEqual(user.transactions.count(), 1)

    def test_zero_registration_credit_is_still_marked_as_processed(self):
        """設定成 0 也算「發過了」，之後把數字調大也不會補發給舊帳號。"""
        user = User.objects.create_user(username="zero-grant", birth_date="1990-01-01")

        granted = user.grant_registration_credits(0, "零額度")

        user.refresh_from_db()
        self.assertEqual(granted, 0)
        self.assertIsNotNone(user.registration_credits_granted_at)
        self.assertEqual(user.registration_credits_granted_amount, 0)
        self.assertEqual(user.credits, 0)
        self.assertFalse(user.transactions.exists())

    def test_admin_created_account_gets_the_same_one_time_grant(self):
        """從後台建立的帳號走同一套冪等流程，不會漏發也不會多發。"""
        administrator = User.objects.create_superuser(
            username="grant-administrator",
            password="Safe-Admin-Password-2026!",
            email="grant-admin@example.com",
            birth_date="1990-01-01",
        )
        self.client.force_login(administrator)

        response = self.client.post(
            reverse("admin:accounts_user_add"),
            {
                "username": "admin-created-writer",
                "password1": "Safe-Admin-Created-Password-2026!",
                "password2": "Safe-Admin-Created-Password-2026!",
                "email": "admin-created@example.com",
                "pen_name": "後台建立會員",
                "birth_date": "1990-01-01",
            },
        )

        user = User.objects.get(username="admin-created-writer")
        self.assertRedirects(
            response,
            reverse("admin:accounts_user_change", args=[user.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(user.credits, 425)
        self.assertEqual(user.registration_credits_granted_amount, 425)
        self.assertIsNotNone(user.registration_credits_granted_at)
        self.assertEqual(user.transactions.count(), 1)

    def test_registration_credit_rolls_back_if_ledger_write_fails(self):
        """流水寫不進去就整筆回滾：不會出現「餘額加了但沒有帳」的狀態。"""
        user = User.objects.create_user(username="rollback-grant", birth_date="1990-01-01")

        with patch(
            "accounts.services.CreditTransaction.objects.create",
            side_effect=RuntimeError("ledger unavailable"),
        ), self.assertRaises(RuntimeError):
            user.grant_registration_credits(425, "一次性基礎 credit")

        user.refresh_from_db()
        self.assertEqual(user.credits, 0)
        self.assertIsNone(user.registration_credits_granted_at)
        self.assertEqual(user.registration_credits_granted_amount, 0)
        self.assertFalse(user.transactions.exists())


class SupportPackPurchaseTests(TestCase):
    """贊助禮包的購買規則：免費直接領取、付費依付款快照入帳；販售期間、回購冷卻、不可竄改的帳與重送防護。"""

    def setUp(self):
        """建一個可購買的會員。"""
        self.user = User.objects.create_user(username="supporter", birth_date="1990-01-01")

    def pack(self, **overrides):
        """建一個測試用的贊助禮包，只帶這一則測試在意的欄位；預設免費（直接領取）。"""
        spec = {
            "name": f"測試禮包 {SupportPack.objects.count() + 1}",
            "credits": 500,
            "price_twd": 0,
            "purchase_interval_days": 30,
        }
        spec.update(overrides)
        return SupportPack.objects.create(**spec)

    def test_sale_window_is_start_inclusive_and_end_exclusive(self):
        """販售期間是「含開始、不含結束」，邊界那一秒的行為要明確。"""
        start = at(2026, 8, 1, 9)
        end = at(2026, 8, 31, 23, 59)
        pack = self.pack(available_from=start, available_until=end)

        with self.assertRaises(SupportPackPurchaseError) as before_start:
            purchase_support_pack(
                user=self.user,
                support_pack=pack,
                at=start - timedelta(microseconds=1),
            )
        self.assertEqual(before_start.exception.code, "not_started")

        purchase = purchase_support_pack(
            user=self.user,
            support_pack=pack,
            at=start,
        )
        self.assertEqual(purchase.purchased_at, start)

        another = self.pack(
            name="結束邊界禮包",
            available_from=start,
            available_until=end,
        )
        with self.assertRaises(SupportPackPurchaseError) as at_end:
            purchase_support_pack(user=self.user, support_pack=another, at=end)
        self.assertEqual(at_end.exception.code, "ended")

    def test_rolling_interval_unlocks_at_midnight_n_days_after_the_purchase_day(self):
        """冷卻從購買的那一天起算，在第 N 天的 0 點解鎖。"""
        pack = self.pack(credits=700, purchase_interval_days=30)
        first_at = at(2026, 1, 10, 14, 30)
        unlock = at(2026, 2, 9)   # 購買當天 + 30 天的 0 點，不是 +30×24 小時

        first = purchase_support_pack(
            user=self.user,
            support_pack=pack,
            at=first_at,
        )
        self.assertEqual(first.period_ends_at, unlock)

        with self.assertRaises(SupportPackPurchaseError) as too_early:
            purchase_support_pack(
                user=self.user,
                support_pack=pack,
                at=unlock - timedelta(microseconds=1),
            )
        self.assertEqual(too_early.exception.code, "purchase_cooldown")
        self.assertEqual(too_early.exception.next_eligible_at, unlock)

        second = purchase_support_pack(
            user=self.user,
            support_pack=pack,
            at=unlock,
        )
        self.user.refresh_from_db()
        self.assertEqual(second.purchase_sequence, 2)
        self.assertEqual(second.period_ends_at, at(2026, 3, 11))
        self.assertEqual(self.user.credits, 1400)
        self.assertEqual(pack.purchases.count(), 2)
        self.assertEqual(self.user.transactions.count(), 2)

    def test_buying_just_before_midnight_unlocks_right_after_it(self):
        """一天一次的禮包：23:59 買完，過了 0:00 就能再買，不是隔天 23:59。"""
        pack = self.pack(purchase_interval_days=1)
        purchase_support_pack(user=self.user, support_pack=pack, at=at(2026, 8, 25, 23, 59))

        midnight = at(2026, 8, 26)
        blocked = pack.purchase_status(self.user, at=midnight - timedelta(microseconds=1))
        self.assertFalse(blocked["can_purchase"])
        self.assertEqual(blocked["next_eligible_at"], midnight)

        self.assertTrue(pack.purchase_status(self.user, at=midnight)["can_purchase"])
        second = purchase_support_pack(user=self.user, support_pack=pack, at=midnight)
        self.assertEqual(second.purchase_sequence, 2)

    def test_everyone_who_bought_on_the_same_day_unlocks_at_the_same_moment(self):
        """早買晚買不影響解鎖時刻：同一天下單就是同一刻重置。"""
        pack = self.pack(purchase_interval_days=1)
        early = User.objects.create_user(username="early-bird", birth_date="1990-01-01")
        late = User.objects.create_user(username="night-owl", birth_date="1990-01-01")

        purchase_support_pack(user=early, support_pack=pack, at=at(2026, 8, 25, 0, 1))
        purchase_support_pack(user=late, support_pack=pack, at=at(2026, 8, 25, 23, 59))

        midnight = at(2026, 8, 26)
        for user in (early, late):
            with self.subTest(user=user.username):
                blocked = pack.purchase_status(
                    user, at=midnight - timedelta(microseconds=1)
                )
                self.assertEqual(blocked["next_eligible_at"], midnight)
                self.assertTrue(pack.purchase_status(user, at=midnight)["can_purchase"])

    def test_the_boundary_follows_taipei_time_not_utc(self):
        """台灣時間 08:00 已是新的一天，UTC 那時還停在前一天。"""
        pack = self.pack(purchase_interval_days=1)
        purchase_support_pack(user=self.user, support_pack=pack, at=at(2026, 8, 25, 23, 59))

        taipei_midnight = at(2026, 8, 26)
        self.assertEqual(
            timezone.localtime(taipei_midnight).strftime("%Y/%m/%d %H:%M"),
            "2026/08/26 00:00",
        )
        # 台灣午夜當下就解鎖；UTC 的 00:00（台灣 08:00）已經是解鎖之後
        self.assertTrue(pack.purchase_status(self.user, at=taipei_midnight)["can_purchase"])
        self.assertFalse(
            pack.purchase_status(
                self.user, at=taipei_midnight - timedelta(microseconds=1)
            )["can_purchase"]
        )

    def test_interval_change_is_not_retroactive_and_applies_after_next_purchase(self):
        """改冷卻天數不追溯既有的冷卻，從下一次購買才開始適用。"""
        pack = self.pack(purchase_interval_days=30)
        first_at = at(2026, 1, 1, 9)
        purchase_support_pack(user=self.user, support_pack=pack, at=first_at)

        pack.purchase_interval_days = 60
        pack.save()

        # 首購時已算好的 30 天資格不追溯延後；第二次成功購買後才採用新設定 60 天。
        second_at = at(2026, 1, 31)          # 首購當天（1/1）+ 30 天的 0 點
        second = purchase_support_pack(
            user=self.user,
            support_pack=pack,
            at=second_at,
        )
        third_unlock = at(2026, 4, 1)        # 1/31 + 60 天的 0 點
        self.assertEqual(second.period_ends_at, third_unlock)
        status = pack.purchase_status(
            self.user,
            at=third_unlock - timedelta(microseconds=1),
        )
        self.assertFalse(status["can_purchase"])
        self.assertEqual(status["next_eligible_at"], third_unlock)

    def test_the_card_says_when_the_interval_resets(self):
        """卡片上的規則要寫明「0 點重置」，不然會被理解成 24 小時。"""
        self.assertEqual(self.pack(purchase_interval_days=0).period_label, "每個帳號限購一次")
        self.assertEqual(
            self.pack(purchase_interval_days=1).period_label, "每天可購買一次（隔日 0 點重置）"
        )
        self.assertEqual(
            self.pack(purchase_interval_days=30).period_label, "每 30 天可購買一次（0 點重置）"
        )

    def test_the_card_shows_the_unlock_moment_as_midnight(self):
        """卡片顯示的解鎖時刻就是午夜那一刻。"""
        pack = self.pack(purchase_interval_days=1)
        purchase_support_pack(user=self.user, support_pack=pack, at=at(2026, 8, 25, 23, 59))

        card = _support_pack_card(pack, self.user, at(2026, 8, 25, 23, 59), True)

        self.assertEqual(card["status"], "purchase_cooldown")
        self.assertEqual(card["next_eligible_label"], site_text("plans.next_eligible", date="2026/08/26 00:00"))

    def test_the_card_disables_paid_packs_only_when_payment_is_unavailable(self):
        """金流未啟用時只有付費禮包不能按；免費禮包照常可領，個人冷卻仍優先顯示冷卻。"""
        now = timezone.now()
        paid = self.pack(name="付費禮包", price_twd=120)
        free = self.pack(name="免費禮包")
        for payable in (True, False):
            with self.subTest(payable=payable):
                card = _support_pack_card(paid, self.user, now, payable)
                self.assertEqual(
                    (card["can_purchase"], card["status"]),
                    (True, "available") if payable else (False, "payment_unavailable"),
                )
                self.assertTrue(_support_pack_card(free, self.user, now, payable)["can_purchase"])
        visitor = _support_pack_card(paid, AnonymousUser(), now, False)
        self.assertEqual((visitor["can_purchase"], visitor["status"]), (False, "payment_unavailable"))
        self.assertTrue(_support_pack_card(paid, AnonymousUser(), now, True)["can_purchase"])

        settle(self.user, paid, at=now)
        cooling = _support_pack_card(paid, self.user, now, False)
        self.assertEqual((cooling["can_purchase"], cooling["status"]), (False, "purchase_cooldown"))

    def test_zero_interval_means_one_purchase_per_account_forever(self):
        """間隔 0 是終身限購一次，不是「沒有限制」。"""
        pack = self.pack(purchase_interval_days=0)
        purchase_support_pack(user=self.user, support_pack=pack, at=at(2026, 1, 1))

        with self.assertRaises(SupportPackPurchaseError) as repeat:
            purchase_support_pack(user=self.user, support_pack=pack, at=at(2036, 1, 1))

        self.user.refresh_from_db()
        self.assertEqual(repeat.exception.code, "already_purchased")
        self.assertEqual(self.user.credits, 500)
        self.assertEqual(pack.purchases.count(), 1)

    def test_users_and_products_have_independent_purchase_limits(self):
        """冷卻是「每人每商品」各自算，別人買過不影響我，別的商品也不影響。"""
        other_user = User.objects.create_user(username="other-supporter", birth_date="1990-01-01")
        first_pack = self.pack(purchase_interval_days=0)
        second_pack = self.pack(name="另一個禮包", purchase_interval_days=0)
        purchase_time = at(2026, 5, 1)

        purchase_support_pack(user=self.user, support_pack=first_pack, at=purchase_time)
        purchase_support_pack(user=self.user, support_pack=second_pack, at=purchase_time)
        purchase_support_pack(user=other_user, support_pack=first_pack, at=purchase_time)

        self.user.refresh_from_db()
        other_user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertEqual(other_user.credits, 500)
        self.assertEqual(SupportPackPurchase.objects.count(), 3)

    def test_purchase_snapshot_is_immutable_and_financial_fields_lock(self):
        """購買紀錄改不動也刪不掉（連批次也不行），商品的交易欄位賣出後跟著鎖住。"""
        pack = self.pack(name="原始禮包", credits=900, price_twd=260)
        purchase = settle(self.user, pack, at=at(2026, 4, 2))

        pack.name = "新顯示名稱"
        pack.save()
        purchase.refresh_from_db()
        self.assertEqual(purchase.support_pack_name, "原始禮包")
        self.assertEqual(purchase.credits_granted, 900)
        self.assertEqual(purchase.price_twd_snapshot, 260)

        for field, value in (("credits", 999), ("price_twd", 300)):
            with self.subTest(field=field):
                locked = SupportPack.objects.get(pk=pack.pk)
                setattr(locked, field, value)
                with self.assertRaises(ValidationError):
                    locked.save()

        purchase.balance_after = 0
        with self.assertRaises(ValidationError):
            purchase.save()
        with self.assertRaises(ValidationError):
            purchase.delete()
        with self.assertRaises(TypeError):
            SupportPackPurchase.objects.filter(pk=purchase.pk).update(balance_after=0)
        with self.assertRaises(TypeError):
            SupportPackPurchase.objects.filter(pk=purchase.pk).delete()
        purchase.refresh_from_db()
        self.assertEqual(purchase.balance_after, 900)

    def test_purchase_is_fully_rolled_back_if_ledger_creation_fails(self):
        """流水或購買紀錄寫不進去就整筆回滾：免費領取與付款入帳都一樣，餘額、狀態與紀錄一起退回去。"""
        free = self.pack()
        paid = self.pack(name="付費禮包", price_twd=120)
        attempts = {
            "free": lambda: purchase_support_pack(user=self.user, support_pack=free, at=at(2026, 6, 1)),
            "paid": lambda: settle(self.user, paid, at=at(2026, 6, 1)),
        }
        for target in (
            "accounts.services.CreditTransaction.objects.create",
            "accounts.services.SupportPackPurchase.objects.create",
        ):
            for path, attempt in attempts.items():
                with self.subTest(target=target, path=path):
                    with patch(target, side_effect=RuntimeError("purchase ledger unavailable")), self.assertRaises(RuntimeError):
                        attempt()
                    self.user.refresh_from_db()
                    self.assertEqual(self.user.credits, 0)
                    self.assertFalse(CreditTransaction.objects.exists())
                    self.assertFalse(SupportPackPurchase.objects.exists())
                    self.assertFalse(SupportPackPurchaseState.objects.exists())

    def test_paid_pack_without_payment_terms_requires_payment_and_leaves_no_trace(self):
        """付費禮包不能直接領取：沒有付款快照就拒絕，不入帳、不佔購買資格。"""
        pack = self.pack(price_twd=120)

        with self.assertRaises(SupportPackPurchaseError) as caught:
            purchase_support_pack(user=self.user, support_pack=pack, request_key=uuid4())

        self.assertEqual(caught.exception.code, "payment_required")
        self.assertEqual(str(caught.exception), site_text("plans.error_payment_required"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 0)
        self.assertFalse(CreditTransaction.objects.exists())
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())
        self.assertTrue(pack.purchase_status(self.user)["can_purchase"])

    def test_paid_settlement_follows_the_order_snapshot_even_after_the_sale_window_closes(self):
        """付款入帳照下單當下的條款，販售窗與停用不擋已付款的人；免費直接領取仍受販售窗限制。"""
        closing = at(2026, 8, 1)
        pack = self.pack(name="限時禮包", credits=800, price_twd=350, available_until=closing)
        SupportPack.objects.filter(pk=pack.pk).update(is_active=False)
        terms = PurchaseTerms(
            name="下單時的名稱", credits=600, price_twd=300, action="購買贊助禮包：下單時的名稱（訂單 TX-1）",
        )

        purchase = purchase_support_pack(user=self.user, support_pack=pack, at=closing + timedelta(minutes=1), terms=terms)

        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 600)
        self.assertEqual(
            (purchase.support_pack_name, purchase.credits_granted, purchase.price_twd_snapshot, purchase.balance_after),
            ("下單時的名稱", 600, 300, 600),
        )
        self.assertEqual((purchase.transaction.action, purchase.transaction.delta), (terms.action, 600))
        self.assertIsNone(purchase.request_key)
        free = self.pack(name="已結束的免費禮包", available_until=closing)
        with self.assertRaises(SupportPackPurchaseError) as caught:
            purchase_support_pack(user=self.user, support_pack=free, at=closing + timedelta(minutes=1))
        self.assertEqual(caught.exception.code, "ended")

    def test_paid_settlement_still_enforces_the_interval_and_lifetime_limits(self):
        """付款入帳略過販售窗，但個人的回購冷卻與終身限購照樣檢查（重複付款要轉人工處理）。"""
        cooling = self.pack(name="每月禮包", price_twd=120, purchase_interval_days=30)
        once = self.pack(name="一次禮包", price_twd=99, purchase_interval_days=0)
        first_at = at(2026, 1, 10, 14, 30)
        unlock = at(2026, 2, 9)
        settle(self.user, cooling, at=first_at)
        settle(self.user, once, at=first_at)

        with self.assertRaises(SupportPackPurchaseError) as too_early:
            settle(self.user, cooling, at=unlock - timedelta(microseconds=1))
        self.assertEqual(
            (too_early.exception.code, too_early.exception.next_eligible_at), ("purchase_cooldown", unlock),
        )
        with self.assertRaises(SupportPackPurchaseError) as again:
            settle(self.user, once, at=at(2030, 1, 1))
        self.assertEqual(again.exception.code, "already_purchased")

        second = settle(self.user, cooling, at=unlock)
        self.assertEqual(second.purchase_sequence, 2)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1500)
        self.assertEqual(self.user.transactions.count(), 3)

    def test_same_request_replays_the_original_claim_even_after_cooldown_and_delisting(self):
        """同一個請求識別碼重送，回傳原本那筆領取，即使已在冷卻中或禮包已下架；不重複入帳。"""
        pack = self.pack(credits=900, purchase_interval_days=1)
        request_key = uuid4()
        now = timezone.now()
        first = purchase_support_pack(user=self.user, support_pack=pack, request_key=request_key, at=now)
        immediate = purchase_support_pack(
            user=self.user, support_pack=str(pack.pk), request_key=str(request_key), at=now,
        )
        SupportPack.objects.filter(pk=pack.pk).update(is_active=False)
        replay = purchase_support_pack(
            user=self.user, support_pack=pack, request_key=request_key, at=now + timedelta(days=3),
        )

        self.assertEqual({immediate.pk, replay.pk}, {first.pk})
        self.assertEqual(first.request_key, request_key)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 900)
        self.assertEqual(self.user.transactions.count(), 1)
        self.assertEqual(SupportPackPurchaseState.objects.get().purchase_count, 1)

    def test_same_request_key_cannot_claim_a_different_pack(self):
        """同一個識別碼不能拿去領另一個禮包。"""
        pack = self.pack(credits=900)
        other = self.pack(name="另一禮包", credits=700)
        request_key = uuid4()
        purchase_support_pack(user=self.user, support_pack=pack, request_key=request_key)

        with self.assertRaises(SupportPackPurchaseError) as caught:
            purchase_support_pack(user=self.user, support_pack=other, request_key=request_key)

        self.assertEqual(caught.exception.code, "request_key_conflict")
        self.assertEqual(str(caught.exception), site_text("plans.error_request_key_conflict"))
        self.assertFalse(other.purchases.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 900)

    def test_request_keys_are_scoped_to_each_member(self):
        """識別碼只在同一位會員之內比對，別人用到同一組不會拿到我的紀錄。"""
        pack = self.pack(credits=900)
        someone = User.objects.create_user(username="another-supporter", birth_date="1990-01-01")
        request_key = uuid4()

        first = purchase_support_pack(user=self.user, support_pack=pack, request_key=request_key)
        second = purchase_support_pack(user=someone, support_pack=pack, request_key=request_key)

        self.assertNotEqual(first.pk, second.pk)
        someone.refresh_from_db()
        self.assertEqual(someone.credits, 900)

    def test_an_invalid_request_key_changes_nothing(self):
        """看不懂的識別碼直接拒絕，不入帳、不佔購買資格。"""
        pack = self.pack()
        for raw in ("not-a-uuid", "", "12345"):
            with self.subTest(raw=raw):
                with self.assertRaises(SupportPackPurchaseError) as caught:
                    purchase_support_pack(user=self.user, support_pack=pack, request_key=raw)
                self.assertEqual(caught.exception.code, "request_key_conflict")
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 0)

    def test_http_request_replay_does_not_double_grant(self):
        """禮包頁同一個請求識別碼送兩次（雙擊、重新整理）：只領一次，第二次不算被拒。"""
        pack = self.pack(credits=900, purchase_interval_days=1)
        self.client.force_login(self.user)
        data = {"pack": pack.pk, "request_key": str(uuid4())}

        for _ in range(2):
            response = self.client.post(reverse("books:buy_support_pack"), data)
            self.assertRedirects(
                response, f"{reverse('books:support_packs')}#pack-{pack.pk}", fetch_redirect_response=False,
            )

        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 900)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)
        self.assertFalse(ActivityLog.objects.filter(action="billing.support_pack_purchase_denied").exists())

    def test_direct_repeated_posts_only_credit_once_and_audit_denial(self):
        """不帶相同請求碼的再次領取受限購限制，拒絕時留下稽核紀錄。"""
        pack = self.pack(purchase_interval_days=0)
        self.client.force_login(self.user)
        url = reverse("books:buy_support_pack")

        first = self.client.post(url, {"pack": pack.pk})
        second = self.client.post(url, {"pack": pack.pk})

        self.assertRedirects(
            first,
            f"{reverse('books:support_packs')}#pack-{pack.pk}",
            fetch_redirect_response=False,
        )
        self.assertEqual(second.status_code, 302)
        # 第一次的成功訊息還沒被下一頁顯示，所以拒絕訊息排在最後
        self.assertEqual(
            [str(message) for message in get_messages(second.wsgi_request)][-1],
            site_text("plans.error_already_purchased"),
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertEqual(pack.purchases.count(), 1)
        self.assertEqual(self.user.transactions.count(), 1)
        denied = ActivityLog.objects.get(action="billing.support_pack_purchase_denied")
        self.assertFalse(denied.succeeded)
        self.assertEqual(denied.target_type, "support_pack")
        self.assertEqual(denied.target_id, str(pack.pk))
        self.assertEqual(denied.details["error_code"], "already_purchased")
        self.assertEqual(denied.details["payment_mode"], "free")

    @override_settings(ECPAY_ENABLED=False)
    def test_free_pack_claim_does_not_require_a_payment_provider(self):
        """免費禮包不經金流：綠界停用時照樣直接領取，不開付款訂單，留下領取紀錄。"""
        pack = self.pack(name="新手禮包")
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("books:buy_support_pack"),
            {"pack": pack.pk},
        )

        self.assertRedirects(
            response,
            f"{reverse('books:support_packs')}#pack-{pack.pk}",
            fetch_redirect_response=False,
        )
        self.assertEqual(
            [str(message) for message in get_messages(response.wsgi_request)],
            [site_text("plans.purchased", pack="新手禮包", n="500")],
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        purchase = SupportPackPurchase.objects.get()
        self.assertEqual((purchase.price_twd_snapshot, purchase.balance_after), (0, 500))
        self.assertEqual(purchase.transaction.action, site_text("tx.plan_change", plan="新手禮包"))
        self.assertEqual(CreditTransaction.objects.count(), 1)
        self.assertFalse(PaymentOrder.objects.exists())
        granted = ActivityLog.objects.get(action="billing.support_pack_purchased")
        self.assertEqual((granted.details["payment_mode"], granted.details["credits_added"]), ("free", 500))
        self.assertFalse(ActivityLog.objects.filter(action="billing.support_pack_purchase_denied").exists())

    def test_invalid_sale_window_is_rejected(self):
        """結束時間早於開始時間的販售期間要在存檔前就被擋下。"""
        with self.assertRaises(ValidationError):
            self.pack(
                name="錯誤販售期間",
                available_from=at(2026, 9, 2),
                available_until=at(2026, 9, 1),
            )


class SupportPackCodeTests(TestCase):
    """禮包的身分是流水編號，不是可重複、可改動的中文名稱。"""

    def pack(self, **overrides):
        """建一個測試用的贊助禮包，只帶這一則測試在意的欄位。"""
        spec = {"name": "同名禮包", "credits": 500, "price_twd": 120}
        spec.update(overrides)
        return SupportPack.objects.create(**spec)

    def test_codes_are_assigned_in_sequence_on_creation(self):
        """編號由發號器依序配發，建立時就決定。"""
        packs = [self.pack(name=f"禮包 {i}") for i in range(3)]

        self.assertEqual(
            [p.code for p in packs], ["SP-000001", "SP-000002", "SP-000003"],
        )
        for pack in packs:
            pack.refresh_from_db()
        self.assertEqual(
            [p.code for p in packs], ["SP-000001", "SP-000002", "SP-000003"],
        )

    def test_packs_may_share_a_name_and_still_differ_by_code(self):
        """名稱可以重複，編號不行——身分由編號承擔。"""
        first = self.pack()
        second = self.pack()

        self.assertEqual(first.name, second.name)
        self.assertNotEqual(first.code, second.code)
        self.assertEqual(SupportPack.objects.filter(name="同名禮包").count(), 2)

    def test_code_survives_renaming_and_every_later_save(self):
        """改名與之後的每一次存檔都不會動到編號。"""
        pack = self.pack(name="限時回饋禮包")
        original = pack.code

        pack.name = "限時回饋禮包・2027"
        pack.price_twd = 990
        pack.save()
        pack.refresh_from_db()

        self.assertEqual(pack.code, original)
        self.assertEqual(pack.name, "限時回饋禮包・2027")

    def test_deleting_a_pack_never_hands_its_number_back(self):
        """刪掉禮包也不把號碼還回去重用，編號一旦配發就永遠指向那一個。"""
        self.pack(name="會被刪掉的")
        self.pack(name="留著的")
        SupportPack.objects.filter(code="SP-000002").delete()

        # SP-000002 已經配發出去，即使那個禮包沒了也不會被重用
        self.assertEqual(self.pack(name="後來新增的").code, "SP-000003")

    def test_str_carries_the_code_so_same_named_packs_are_distinguishable(self):
        """後台顯示帶編號，同名的兩個禮包分得出來。"""
        self.assertEqual(str(self.pack()), "SP-000001・同名禮包")

    def test_purchase_records_resolve_to_the_right_pack_despite_equal_names(self):
        """同名禮包的購買紀錄各自對到正確的那一個。"""
        first, second = self.pack(), self.pack()
        buyer = User.objects.create_user(username="code-buyer", birth_date="1990-01-01")

        purchase = settle(buyer, second)

        self.assertEqual(purchase.support_pack_id, second.pk)
        self.assertEqual(purchase.support_pack.code, second.code)
        self.assertEqual(purchase.support_pack_name, "同名禮包")
        self.assertFalse(first.purchases.exists())

    def test_purchase_admin_shows_the_code_so_same_named_packs_are_told_apart(self):
        """購買紀錄的後台清單要顯示編號，不能只有名稱。"""
        first, second = self.pack(), self.pack()
        buyer = User.objects.create_user(username="ledger-buyer", birth_date="1990-01-01")
        settle(buyer, second)
        superuser = User.objects.create_superuser(
            username="admin-ledger",
            email="admin-ledger@example.com",
            password="Admin-Password-2026!",
            birth_date="1990-01-01",
        )
        self.client.force_login(superuser)

        page = self.client.get(
            reverse("admin:accounts_supportpackpurchase_changelist")
        ).content.decode("utf-8")

        # 紀錄那一列指向實際購買的禮包，而不是另一個同名的
        self.assertIn(f'class="field-support_pack_code">{second.code}<', page)
        self.assertNotIn(f'class="field-support_pack_code">{first.code}<', page)
        # 側邊的禮包篩選器也要分得出兩個同名禮包
        self.assertIn(f"{first.code}・同名禮包", page)
        self.assertIn(f"{second.code}・同名禮包", page)

    def test_admin_never_offers_the_code_as_an_editable_field(self):
        """編號永遠不是可編輯欄位，營運端改不到。"""
        superuser = User.objects.create_superuser(
            username="admin-codes",
            email="admin-codes@example.com",
            password="Admin-Password-2026!",
            birth_date="1990-01-01",
        )
        request = RequestFactory().get("/admin/")
        request.user = superuser
        model_admin = django_admin.site._registry[SupportPack]
        pack = self.pack()

        self.assertIn("code", model_admin.get_readonly_fields(request, pack))
        self.assertNotIn("code", model_admin.get_form(request, pack).base_fields)

        self.client.force_login(superuser)
        page = self.client.get(
            reverse("admin:accounts_supportpack_change", args=[pack.pk])
        ).content.decode("utf-8")
        self.assertIn(pack.code, page)
        self.assertNotIn('name="code"', page)


class SupportPackAdminDeleteTests(TestCase):
    """禮包沒賣出去以前可以直接刪掉，賣出後轉為只能下架。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.superuser = User.objects.create_superuser(
            username="admin-packs",
            email="admin-packs@example.com",
            password="Admin-Password-2026!",
            birth_date="1990-01-01",
        )
        self.request = RequestFactory().get("/admin/")
        self.request.user = self.superuser
        self.model_admin = django_admin.site._registry[SupportPack]
        self.pack = SupportPack.objects.create(
            name="可刪除的測試禮包",
            credits=500,
            price_twd=120,
            purchase_interval_days=30,
        )

    def test_unsold_pack_can_be_deleted_from_admin(self):
        """一次都沒賣出的禮包可以直接從後台刪掉。"""
        self.assertTrue(self.model_admin.has_delete_permission(self.request))
        self.assertTrue(
            self.model_admin.has_delete_permission(self.request, self.pack)
        )

        url = reverse("admin:accounts_supportpack_delete", args=[self.pack.pk])
        self.client.force_login(self.superuser)
        response = self.client.post(url, {"post": "yes"})

        self.assertRedirects(
            response,
            reverse("admin:accounts_supportpack_changelist"),
            fetch_redirect_response=False,
        )
        self.assertFalse(SupportPack.objects.filter(pk=self.pack.pk).exists())

    def test_pack_with_purchase_history_stays_undeletable(self):
        """有購買紀錄的禮包不能刪，只能停用或設結束販售時間。"""
        buyer = User.objects.create_user(username="pack-buyer", birth_date="1990-01-01")
        settle(buyer, self.pack)

        self.assertFalse(
            self.model_admin.has_delete_permission(self.request, self.pack)
        )

        url = reverse("admin:accounts_supportpack_delete", args=[self.pack.pk])
        self.client.force_login(self.superuser)
        self.client.post(url, {"post": "yes"})

        self.assertTrue(SupportPack.objects.filter(pk=self.pack.pk).exists())
        self.assertEqual(self.pack.purchases.count(), 1)


class LegacyBillingRouteTests(TestCase):
    """方案制留下的舊網址只剩轉向，不能再是任何入帳的入口。"""

    def test_old_plans_url_only_redirects_to_support_packs(self):
        """舊的 /plans/ 只做永久轉向，不再是一個真的頁面。"""
        response = self.client.get("/plans/")

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], reverse("books:support_packs"))
        self.assertEqual(self.client.post("/plans/").status_code, 405)
        login_page = self.client.get("/plans/", follow=True)
        self.assertEqual(login_page.redirect_chain, [
            (reverse("books:support_packs"), 301),
            (f"{reverse('accounts:login')}?next={reverse('books:support_packs')}", 302),
        ])
        self.assertTemplateUsed(login_page, "accounts/login.html")
        self.assertEqual(login_page.context["next"], reverse("books:support_packs"))

    def test_removed_plan_and_credit_post_routes_cannot_grant_credits(self):
        """方案制留下的舊 POST 入口全部消失，不可能從那裡入帳。"""
        user = User.objects.create_user(username="legacy-route-user", birth_date="1990-01-01")
        self.client.force_login(user)

        self.assertEqual(self.client.post("/my/plan/", {"plan": 1}).status_code, 404)
        self.assertEqual(self.client.post("/my/credits/", {"pack": 1}).status_code, 404)
        user.refresh_from_db()
        self.assertEqual(user.credits, 0)
        self.assertFalse(user.transactions.exists())


class RegistrationModeTests(TestCase):
    """註冊設定的三種模式：開放、僅限邀請、禁止。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        cache.clear()
        self.url = reverse("accounts:register")
        self.config = SiteConfiguration.get()

    def set_mode(self, mode):
        """切換全站的註冊模式並讓設定快取失效。"""
        SiteConfiguration.objects.filter(pk=1).update(registration_mode=mode)
        cache.clear()

    def payload(self, **overrides):
        """組一份註冊表單的內容。"""
        data = {
            "username": "newcomer",
            "email": "newcomer@example.com",
            "pen_name": "新來的",
            "birth_date": "1990-01-01",
            "password1": "Texere-Password-2026!",
            "password2": "Texere-Password-2026!",
        }
        data.update(overrides)
        return data

    # ── 開放註冊：維持現狀 ────────────────────────────────────────────

    def test_open_mode_registers_without_an_invite(self):
        """開放註冊：不需要邀請碼就註冊得成。"""
        self.set_mode("open")

        response = self.client.post(self.url, self.payload())

        self.assertRedirects(response, reverse("books:home"), fetch_redirect_response=False)
        self.assertTrue(User.objects.filter(username="newcomer").exists())

    def test_open_mode_has_no_invite_field(self):
        """開放註冊時表單根本沒有邀請碼欄位——欄位不存在就偽造不了。"""
        self.set_mode("open")

        page = self.client.get(self.url).content.decode("utf-8")

        self.assertNotIn('name="invite_code"', page)

    # ── 禁止註冊 ──────────────────────────────────────────────────────

    def test_closed_mode_shows_a_notice_instead_of_the_form(self):
        """關閉註冊：只顯示說明，不給表單。"""
        self.set_mode("closed")

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)
        page = response.content.decode("utf-8")
        self.assertIn("目前暫停註冊", page)
        self.assertNotIn('name="username"', page)

    def test_closed_mode_rejects_a_posted_form(self):
        """關閉註冊時直接 POST 也要被擋成 403，不能只藏畫面。"""
        self.set_mode("closed")

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    def test_closed_mode_hides_every_registration_entry_point(self):
        """關閉註冊時全站的註冊連結都要跟著消失。"""
        self.set_mode("closed")
        register_url = reverse("accounts:register")

        for name in ("books:home", "accounts:login", "books:shelf"):
            with self.subTest(page=name):
                page = self.client.get(reverse(name)).content.decode("utf-8")
                self.assertNotIn(f'href="{register_url}"', page)

    # ── 僅限邀請註冊 ──────────────────────────────────────────────────

    def test_invite_mode_requires_a_code(self):
        """限邀請註冊：沒填邀請碼就不給過。"""
        self.set_mode("invite")

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="newcomer").exists())
        self.assertIn("invite_code", response.context["form"].errors)

    def test_a_valid_code_lets_someone_in_and_is_recorded(self):
        """有效的碼可以進來，而且要留下「誰用了哪一組」的紀錄。"""
        self.set_mode("invite")
        invite = InviteCode.objects.create(note="給阿成", max_uses=2)

        response = self.client.post(self.url, self.payload(invite_code=invite.code))

        self.assertRedirects(response, reverse("books:home"), fetch_redirect_response=False)
        user = User.objects.get(username="newcomer")
        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)
        redemption = InviteRedemption.objects.get(user=user)
        self.assertEqual(redemption.invite_code, invite)
        self.assertEqual(redemption.code_snapshot, invite.code)

    def test_codes_are_random_unique_and_case_insensitive_on_entry(self):
        """邀請碼是隨機且唯一的，輸入時不分大小寫。"""
        self.set_mode("invite")
        codes = {InviteCode.objects.create().code for _ in range(20)}

        self.assertEqual(len(codes), 20)
        invite = InviteCode.objects.create()
        for banned in "ILO01":
            self.assertNotIn(banned, invite.code)   # 去掉易混淆的字元

        response = self.client.post(
            self.url, self.payload(invite_code=f"  {invite.code.lower()}  ")
        )

        self.assertRedirects(response, reverse("books:home"), fetch_redirect_response=False)

    def test_every_unusable_state_is_rejected_with_its_own_reason(self):
        """停用、未生效、過期、用完各給各的理由，不要都回一句「無效」。"""
        self.set_mode("invite")
        now = timezone.now()
        cases = {
            "inactive": InviteCode.objects.create(is_active=False),
            "not_started": InviteCode.objects.create(valid_from=now + timedelta(days=1)),
            "expired": InviteCode.objects.create(valid_until=now - timedelta(days=1)),
            "exhausted": InviteCode.objects.create(max_uses=1, used_count=1),
        }
        for reason, invite in cases.items():
            with self.subTest(reason=reason):
                response = self.client.post(
                    self.url,
                    self.payload(username=f"u-{reason}", email=f"{reason}@example.com",
                                 invite_code=invite.code),
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["form"].errors["invite_code"],
                    [site_text(f"auth.invite_{reason}")],
                )
        self.assertEqual(User.objects.count(), 0)

    def test_an_unknown_code_is_rejected(self):
        """不存在的碼要擋下來。"""
        self.set_mode("invite")

        response = self.client.post(self.url, self.payload(invite_code="ZZZZ-9999"))

        self.assertEqual(
            response.context["form"].errors["invite_code"], [site_text("auth.invite_invalid")],
        )

    def test_a_code_stops_working_once_its_uses_run_out(self):
        """用完次數的碼立刻失效。"""
        self.set_mode("invite")
        invite = InviteCode.objects.create(max_uses=1)
        self.client.post(self.url, self.payload(invite_code=invite.code))
        self.client.logout()

        response = self.client.post(
            self.url,
            self.payload(username="second", email="second@example.com", invite_code=invite.code),
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="second").exists())
        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)

    def test_unlimited_codes_never_run_out(self):
        """沒設上限的碼永遠用得下去。"""
        self.set_mode("invite")
        invite = InviteCode.objects.create(max_uses=0)

        for i in range(3):
            self.client.post(
                self.url,
                self.payload(username=f"guest{i}", email=f"guest{i}@example.com",
                             invite_code=invite.code),
            )
            self.client.logout()

        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 3)
        self.assertEqual(User.objects.count(), 3)

    def test_claiming_is_atomic_so_the_limit_holds_under_a_race(self):
        """併發搶同一組碼時，總次數仍不會超過上限（條件式 UPDATE 守門）。"""
        invite = InviteCode.objects.create(max_uses=1)

        first = invite.claim()
        second = invite.claim()   # 同一組碼、同時第二個人

        self.assertTrue(first)
        self.assertFalse(second)
        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)

    def test_a_code_taken_between_validation_and_save_rolls_the_whole_thing_back(self):
        """驗證通過後才被別人用完：整筆註冊回滾，退回表單換一組。"""
        self.set_mode("invite")
        invite = InviteCode.objects.create(max_uses=1)

        # 表單驗證通過後、存檔前被別人用掉
        with patch.object(InviteCode, "claim", return_value=False):
            response = self.client.post(self.url, self.payload(invite_code=invite.code))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["form"].errors["invite_code"], [site_text("auth.invite_exhausted")],
        )
        self.assertFalse(User.objects.exists())
        self.assertFalse(InviteRedemption.objects.exists())

    def test_the_status_label_reflects_why_a_code_cannot_be_used(self):
        """後台的狀態文字要說得出「為什麼不能用」。"""
        now = timezone.now()
        cases = (
            (InviteCode.objects.create(), "可使用"),
            (InviteCode.objects.create(is_active=False), "已停用"),
            (InviteCode.objects.create(valid_from=now + timedelta(days=1)), "尚未生效"),
            (InviteCode.objects.create(valid_until=now - timedelta(days=1)), "已過期"),
            (InviteCode.objects.create(max_uses=2, used_count=2), "已用完"),
        )
        for invite, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(invite.status_label(), expected)
