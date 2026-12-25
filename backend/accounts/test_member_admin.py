"""後台會員與邀請碼：各項統計分開計數；存檔只寫這次改過的欄位，不蓋掉同時發生的帳務與註冊。"""
from datetime import datetime

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from audit.models import ActivityLog
from books.models import Book
from core.testing import FormValues, save_in_admin

from .models import InviteCode, SupportPack, User
from .services import PurchaseTerms, purchase_support_pack


def buy(user, pack):
    purchase_support_pack(user=user, support_pack=pack, terms=PurchaseTerms(
        name=pack.name, credits=pack.credits, price_twd=pack.price_twd, action="測試付款入帳",
    ))


class MemberAdminTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.member = User.objects.create_user(
            "listed-member", email="old@example.com", birth_date="1990-01-01", credits=100,
            email_verified_at=timezone.now(),
        )
        self.client.force_login(User.objects.create_superuser("member-admin", birth_date="1990-01-01"))

    def save(self, **changes):
        response = save_in_admin(self.client, self.member, **changes)
        self.assertRedirects(response, reverse("admin:accounts_user_changelist"))

    def test_statistics_count_each_relation_separately(self):
        for number in range(3):
            Book.objects.create(owner=self.member, title=f"作品 {number}")
        for number in range(2):
            buy(self.member, SupportPack.objects.create(name=f"禮包 {number}", credits=10, price_twd=30))
        logs = [ActivityLog.objects.create(actor=self.member, action="book.viewed") for _ in range(4)]
        quiet = User.objects.create_user("quiet-member", birth_date="1990-01-01")

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("admin:accounts_user_changelist"))

        rows = {row.pk: row for row in response.context["cl"].result_list}
        busy, idle = rows[self.member.pk], rows[quiet.pk]
        self.assertEqual((busy._book_count, busy._support_pack_purchase_count, busy._activity_count), (3, 2, 4))
        self.assertEqual(busy._last_activity_at, logs[-1].created_at)
        self.assertEqual((idle._book_count, idle._support_pack_purchase_count, idle._activity_count), (0, 0, 0))
        self.assertIsNone(idle._last_activity_at)
        # 多張一對多的表 JOIN 在一起，列數會相乘（作品 × 購買 × 活動），活躍會員一頁要好幾秒。
        self.assertFalse([q["sql"] for q in queries if '"accounts_user"' in q["sql"] and 'JOIN "books_book"' in q["sql"]])

    def test_saving_keeps_wallet_and_password_changes_made_meanwhile(self):
        pack = SupportPack.objects.create(name="付款入帳禮包", credits=50, price_twd=120)

        def other_requests():
            other = User.objects.get(pk=self.member.pk)
            buy(other, pack)
            self.assertTrue(other.reserve_credits(30))
            other.set_password("Replacement-Password-2026!")
            other.save(update_fields=["password"])

        self.save(while_saving=other_requests, pen_name="後台更正的署名")

        self.assertEqual(self.member.pen_name, "後台更正的署名")
        self.assertEqual(self.member.credits, 120)
        self.assertTrue(self.member.check_password("Replacement-Password-2026!"))

    def test_changing_the_email_clears_its_verification(self):
        self.save(pen_name="只改署名")
        self.assertIsNotNone(self.member.email_verified_at)
        self.save(email="new@example.com")
        self.assertEqual(self.member.email, "new@example.com")
        self.assertIsNone(self.member.email_verified_at)

    def test_a_page_opened_before_the_upgrade_saves_exactly_what_was_changed(self):
        """舊頁面沒有隱藏的原值，要和資料庫比：停用與移出群組真的要存，沒變的信箱不該要會員重新驗證。"""
        group = Group.objects.create(name="客服")
        url = reverse("admin:accounts_user_change", args=[self.member.pk])
        for attempts in ((self.member.username,), ("", self.member.username)):   # 直接存，或先被別的欄位擋下一次
            with self.subTest(attempts=attempts):
                User.objects.filter(pk=self.member.pk).update(is_active=True, pen_name="")
                self.member.groups.add(group)
                page = FormValues()
                page.feed(self.client.get(url).content.decode())
                fields = {name: value for name, value in page.values.items() if not name.startswith("initial-")}
                self.assertEqual((fields.pop("is_active"), fields.pop("groups")), ("on", [str(group.pk)]))
                for username in attempts:
                    response = self.client.post(url, {**fields, "username": username, "pen_name": "新署名", "_save": "儲存"})
                    page = FormValues()
                    page.feed(response.content.decode())
                    fields = page.values
                self.assertRedirects(response, reverse("admin:accounts_user_changelist"))
                self.member.refresh_from_db()
                self.assertEqual((self.member.pen_name, self.member.is_active), ("新署名", False))
                self.assertFalse(self.member.groups.exists())
                self.assertIsNotNone(self.member.email_verified_at)

    def test_editing_an_invite_code_keeps_registrations_made_meanwhile(self):
        """後台改備註的同時有人用這組碼註冊：次數被寫回舊值的話，限額一次的碼會放進第二個人。"""
        invite = InviteCode.objects.create(note="舊備註", max_uses=1)
        before = invite.updated_at

        response = save_in_admin(
            self.client, invite, note="新備註",
            while_saving=lambda: self.assertTrue(InviteCode.objects.get(pk=invite.pk).claim()),
        )

        self.assertRedirects(response, reverse("admin:accounts_invitecode_changelist"))
        self.assertEqual((invite.note, invite.used_count), ("新備註", 1))
        self.assertGreater(invite.updated_at, before)
        self.assertFalse(invite.claim())

    def test_dates_are_still_saved_after_another_field_was_rejected(self):
        """第一次送出被別的欄位擋下，改正後再送：日期時間拆成兩格，不能因此被當成沒改過而默默丟掉。"""
        until = timezone.make_aware(datetime(2027, 1, 31, 23, 59))
        cases = (
            (None, {"valid_until_0": "2027/01/31", "valid_until_1": "23:59"}, until),
            (until, {"valid_until_0": "", "valid_until_1": ""}, None),
        )
        for before, edited, after in cases:
            with self.subTest(before=before, after=after):
                invite = InviteCode.objects.create(note="舊備註", valid_until=before)
                url = reverse("admin:accounts_invitecode_change", args=[invite.pk])
                response = self.client.get(url)
                for changes in ({**edited, "max_uses": ""}, {"max_uses": "3"}):
                    page = FormValues()
                    page.feed(response.content.decode())
                    response = self.client.post(url, {**page.values, **changes, "_save": "儲存"})
                self.assertRedirects(response, reverse("admin:accounts_invitecode_changelist"))
                invite.refresh_from_db()
                self.assertEqual((invite.note, invite.max_uses, invite.valid_until), ("舊備註", 3, after))

    def test_groups_removed_meanwhile_stay_removed(self):
        """別的管理員剛把人移出群組；只改署名就存檔，不能把權限又加回來。"""
        group = Group.objects.create(name="客服")
        self.member.groups.add(group)
        self.save(while_open=self.member.groups.clear, pen_name="只改署名")
        self.assertEqual((self.member.pen_name, self.member.groups.count()), ("只改署名", 0))
        self.save(groups=[group.pk])
        self.assertEqual(list(self.member.groups.all()), [group])
