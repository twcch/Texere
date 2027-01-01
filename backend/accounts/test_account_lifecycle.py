"""帳號生命週期：自助停用、個資匯出與後台匿名化，帳本一律保留。"""
import json
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from audit.models import ActivityLog
from audit.services import log_event
from books.list_models import ReadingList
from books.models import Book, Chapter, Genre
from books.reader_models import BookBookmark, ReadingProgress
from books.testing import publish_chapters
from chat.models import Conversation
from payments.models import PaymentOrder

from .forms import DeactivateAccountForm
from .lifecycle import account_export, anonymize_user
from .models import SupportPack, SupportPackPurchase, UserRecoveryCode
from .services import PurchaseTerms, purchase_support_pack

User = get_user_model()


def paid_pack_order(user, *, credits=200, price_twd=150):
    """一筆已付款入帳的 credit 禮包：購買紀錄、credit 流水與付款訂單（會計事實，不因帳號異動消失）。"""
    pack = SupportPack.objects.create(name=f"{user.username} 的禮包", credits=credits, price_twd=price_twd)
    purchase = purchase_support_pack(user=user, support_pack=pack, terms=PurchaseTerms(
        name=pack.name, credits=credits, price_twd=price_twd, action="購買贊助禮包（測試訂單）",
    ))
    return PaymentOrder.objects.create(
        user=user, kind=PaymentOrder.Kind.SUPPORT_PACK, support_pack=pack, support_pack_name=pack.name,
        credits=credits, amount_twd=price_twd, environment="stage", merchant_id="3002607",
        status=PaymentOrder.Status.PAID, purchase=purchase, paid_at=timezone.now(),
    )


class DeactivationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="leaving", password="Pw-2026-Leave!", birth_date="1990-01-01", credits=30)
        self.order = paid_pack_order(self.user)
        self.book = Book.objects.create(owner=self.user, title="公開的書", is_public=True)
        publish_chapters(Chapter.objects.create(book=self.book, status=Chapter.Status.DONE, content="正文"))
        self.url = reverse("accounts:deactivate")
        self.client.force_login(self.user)

    def test_page_requires_login_and_explains_consequences(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "停用")
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_wrong_password_or_missing_confirmation_keeps_the_account_active(self):
        for data in ({"password": "nope", "confirm": "on"}, {"password": "Pw-2026-Leave!"}):
            response = self.client.post(self.url, data)
            self.assertEqual(response.status_code, 200)
            self.user.refresh_from_db()
            self.assertTrue(self.user.is_active)

    def test_password_changed_after_confirmation_cancels_deactivation(self):
        original_clean = DeactivateAccountForm.clean_password

        def confirm_then_change_password(form):
            password = original_clean(form)
            self.user.set_password("Recently-recovered-2026!")
            self.user.save(update_fields=["password"])
            return password

        with patch.object(DeactivateAccountForm, "clean_password", confirm_then_change_password):
            response = self.client.post(self.url, {"password": "Pw-2026-Leave!", "confirm": "on"})
        self.assertRedirects(response, reverse("accounts:login"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(ActivityLog.objects.filter(action="account.deactivated", actor=self.user).exists())

    def test_confirmed_deactivation_logs_out_hides_works_and_blocks_login_but_keeps_ledgers(self):
        response = self.client.post(self.url, {"password": "Pw-2026-Leave!", "confirm": "on"})
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(self.user.credits, 230)
        self.assertEqual(self.user.transactions.count(), 1)
        self.assertTrue(SupportPackPurchase.objects.filter(user=self.user).exists())
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.user_id), (PaymentOrder.Status.PAID, self.user.pk))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(self.client.login(username="leaving", password="Pw-2026-Leave!"))
        shelf = self.client.get(reverse("books:shelf"))
        self.assertNotContains(shelf, "公開的書")
        self.assertTrue(ActivityLog.objects.filter(action="account.deactivated", actor=self.user).exists())


class ExportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="exporter", email="me@example.com", birth_date="1990-01-01", credits=5)
        self.other = User.objects.create_user(username="someone-else", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.user, title="我的作品", blurb="簡介")
        Chapter.objects.create(book=self.book, title="第一章名", content="只有我看得到的草稿", status=Chapter.Status.DONE)
        Book.objects.create(owner=self.other, title="別人的作品")
        self.user.add_credits(3, "測試入帳")
        self.client.force_login(self.user)
        self.url = reverse("accounts:export_data")

    def test_export_is_a_json_download_of_the_members_own_data(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json; charset=utf-8")
        self.assertIn("attachment", response["Content-Disposition"])
        payload = json.loads(response.content)
        self.assertEqual(payload["profile"]["username"], "exporter")
        self.assertEqual(payload["profile"]["email"], "me@example.com")
        self.assertEqual(payload["books"][0]["title"], "我的作品")
        self.assertEqual(payload["books"][0]["chapters"][0]["content"], "只有我看得到的草稿")
        self.assertEqual(payload["credit_transactions"][0]["delta"], 3)
        self.assertNotIn("community_topics", payload)
        self.assertNotIn("community_replies", payload)
        self.assertNotIn("別人的作品", response.content.decode())
        self.assertNotIn("password", json.dumps(payload["profile"]))
        self.assertTrue(ActivityLog.objects.filter(action="account.exported", actor=self.user).exists())

    def test_queries_stay_constant_as_conversations_lists_and_progress_grow(self):
        def grow(start, count):
            for number in range(start, start + count):
                conversation = Conversation.objects.create(owner=self.user, title=f"對話 {number}")
                for role in ("user", "assistant"):
                    conversation.messages.create(role=role, content=f"{role} {number}")
                reading_list = ReadingList.objects.create(user=self.user, title=f"書單 {number}")
                book = Book.objects.create(owner=self.other, title=f"讀過的書 {number}", is_public=True)
                chapter = publish_chapters(book.chapters.create(
                    title=f"第 {number} 回", content="正文", status=Chapter.Status.DONE,
                ))
                reading_list.items.create(book=book)
                BookBookmark.objects.create(user=self.user, book=book)
                ReadingProgress.objects.create(user=self.user, book=book, chapter=chapter, ratio=0.5)

        grow(0, 2)
        with CaptureQueriesContext(connection) as few:
            account_export(self.user)
        grow(2, 3)
        with CaptureQueriesContext(connection) as many:
            payload = account_export(self.user)

        self.assertEqual(len(many), len(few))
        reading_queries = [query["sql"] for query in many if any(
            f'FROM "books_{table}"' in query["sql"] for table in ("bookbookmark", "readinglistitem", "readingprogress")
        )]
        self.assertEqual(len(reading_queries), 3)
        for sql in reading_queries:
            for field in ("global_prompt", "blurb", "content", "published_content"):
                self.assertNotIn(f'"{field}"', sql)
        self.assertEqual(
            [[(m["role"], m["content"]) for m in c["messages"]] for c in payload["chat_conversations"]],
            [[("user", f"user {number}"), ("assistant", f"assistant {number}")] for number in range(5)],
        )
        self.assertEqual({row["title"]: row["books"] for row in payload["reading_lists"]},
                         {f"書單 {number}": [f"讀過的書 {number}"] for number in range(5)})
        self.assertEqual({(row["book"], row["chapter"]) for row in payload["reading_progress"]},
                         {(f"讀過的書 {number}", f"第 {number} 回") for number in range(5)})

    def test_export_preserves_personal_records_but_rechecks_access_to_titles(self):
        self.user.birth_date = None
        restricted = Genre.objects.create(name="年齡限定", is_age_restricted=True)
        inactive = User.objects.create_user("inactive-author", birth_date="1990-01-01", is_active=False)
        shelf = ReadingList.objects.create(user=self.user, title="行前讀物", description="保留這份書單")

        def remember(book, chapter):
            BookBookmark.objects.create(user=self.user, book=book)
            shelf.items.create(book=book)
            ReadingProgress.objects.create(user=self.user, book=book, chapter=chapter, ratio=0.25)

        def record_public_book(title, *, owner=None, genre=None, chapter_title="不可見章名"):
            book = Book.objects.create(owner=owner or self.other, title=title, genre=genre, is_public=True)
            chapter = publish_chapters(book.chapters.create(title=chapter_title, status=Chapter.Status.DONE))
            remember(book, chapter)
            return book

        remember(self.book, self.book.chapters.get())
        private = record_public_book("已轉私人")
        Book.objects.filter(pk=private.pk).update(is_public=False)
        record_public_book("作者停用", owner=inactive)
        record_public_book("受限作品", genre=restricted)
        record_public_book("撤下最後一章").chapters.update(published_at=None)
        public = record_public_book("航海", chapter_title="出發")
        public.chapters.update(title="尚未公開的修訂")

        payload = account_export(self.user)
        titles = ["航海", "", "", "", "", "我的作品"]
        self.assertEqual([row["book"] for row in payload["bookmarks"]], titles)
        self.assertTrue(all(row["created_at"] for row in payload["bookmarks"]))
        self.assertEqual(payload["reading_lists"], [{
            "title": "行前讀物", "description": "保留這份書單", "is_public": False, "books": titles,
        }])
        progress = payload["reading_progress"]
        self.assertEqual([row["book"] for row in progress], titles)
        self.assertEqual([row["chapter"] for row in progress], ["出發", "", "", "", "", "第一章名"])
        self.assertTrue(all(row["ratio"] == 0.25 and row["updated_at"] for row in progress))

    def test_missing_and_cross_book_chapters_do_not_supply_a_title(self):
        public = Book.objects.create(owner=self.other, title="航海", is_public=True)
        published = publish_chapters(public.chapters.create(title="出發", status=Chapter.Status.DONE))
        own = self.book.chapters.get()
        ReadingProgress.objects.create(user=self.user, book=public, chapter=own)
        ReadingProgress.objects.create(user=self.user, book=self.book, chapter=published)
        progress = account_export(self.user)["reading_progress"]
        self.assertEqual({row["book"]: row["chapter"] for row in progress}, {"航海": "", "我的作品": ""})
        ReadingProgress.objects.filter(user=self.user).update(chapter=None)
        self.assertEqual([row["chapter"] for row in account_export(self.user)["reading_progress"]], ["", ""])

    def test_export_lists_credit_pack_purchases_and_payment_orders_without_coin_fields(self):
        order = paid_pack_order(self.user)
        legacy = PaymentOrder.objects.create(
            user=self.user, kind=PaymentOrder.Kind.COIN_TOPUP, amount_twd=99,
            environment="stage", merchant_id="3002607",
        )
        foreign = paid_pack_order(self.other)

        payload = json.loads(self.client.get(self.url).content)

        self.assertEqual(payload["profile"]["credits"], 5 + 3 + 200)
        purchases = payload["support_pack_purchases"]
        self.assertEqual(len(purchases), 1)
        self.assertEqual(set(purchases[0]), {"purchased_at", "support_pack_name", "credits_granted", "price_twd_snapshot"})
        self.assertEqual(
            (purchases[0]["support_pack_name"], purchases[0]["credits_granted"], purchases[0]["price_twd_snapshot"]),
            (order.support_pack_name, 200, 150),
        )
        orders = {row["merchant_trade_no"]: row for row in payload["payment_orders"]}
        self.assertEqual(set(orders), {order.merchant_trade_no, legacy.merchant_trade_no})
        self.assertNotIn(foreign.merchant_trade_no, orders)
        for row in orders.values():
            self.assertEqual(set(row), {"merchant_trade_no", "kind", "amount_twd", "status", "created_at", "paid_at"})
        paid = orders[order.merchant_trade_no]
        self.assertEqual((paid["kind"], paid["amount_twd"], paid["status"]), ("support_pack", 150, "paid"))
        self.assertIsNotNone(paid["paid_at"])
        retired = orders[legacy.merchant_trade_no]
        self.assertEqual(
            (retired["kind"], retired["amount_twd"], retired["status"], retired["paid_at"]),
            ("coin_topup", 99, "pending", None),
        )
        for key in ("coins", "coin_transactions", "chapter_purchases", "exchange_orders"):
            with self.subTest(key=key):
                self.assertNotIn(key, payload)
                self.assertNotIn(key, payload["profile"])
        self.assertNotIn("chapter_price_coins", payload["books"][0])
        self.assertNotIn("is_paid", payload["books"][0]["chapters"][0])

    def test_export_is_throttled_per_member(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 429)


class AnonymizeActionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.root = User.objects.create_superuser(username="root", password="Pw-2026-Root!", birth_date="1990-01-01", email="root@example.com")
        self.staff = User.objects.create_user(username="staff", password="Pw-2026-Staff!", birth_date="1990-01-01", is_staff=True)
        self.member = User.objects.create_user(username="member", email="m@example.com", pen_name="筆名", birth_date="1990-01-01", credits=40)
        UserRecoveryCode.objects.create(user=self.member, digest="d" * 64, password_fingerprint="p" * 64)
        log_event(actor=self.member, action="account.viewed", description="查看", category=ActivityLog.Category.ACCOUNT)
        self.member.add_credits(7, "入帳")
        self.order = paid_pack_order(self.member)
        self.url = reverse("admin:accounts_user_changelist")

    def post_action(self, actor, *users):
        self.client.force_login(actor)
        return self.client.post(self.url, {
            "action": "anonymize_and_deactivate", "_selected_action": [user.pk for user in users],
        }, follow=True)

    def test_superuser_anonymizes_member_but_keeps_ledgers_and_logs_the_action(self):
        response = self.post_action(self.root, self.member)
        self.assertEqual(response.status_code, 200)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, f"deleted-{self.member.pk}")
        self.assertEqual((self.member.email, self.member.pen_name, self.member.is_active), ("", "", False))
        self.assertFalse(self.member.has_usable_password())
        self.assertFalse(UserRecoveryCode.objects.filter(user=self.member).exists())
        self.assertEqual(self.member.credits, 40 + 7 + 200)
        self.assertEqual(self.member.transactions.count(), 2)
        self.assertEqual(SupportPackPurchase.objects.filter(user=self.member).count(), 1)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.user_id), (PaymentOrder.Status.PAID, self.member.pk))
        self.assertEqual(set(ActivityLog.objects.filter(actor=self.member).exclude(action="account.anonymized").values_list("actor_label", flat=True)), {f"deleted-{self.member.pk}"})
        self.assertTrue(ActivityLog.objects.filter(action="account.anonymized", target_id=str(self.member.pk)).exists())
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.member.pk)).exists())

    def test_staff_targets_are_skipped_and_ordinary_staff_cannot_run_the_action(self):
        self.post_action(self.root, self.staff)
        self.staff.refresh_from_db()
        self.assertEqual((self.staff.username, self.staff.is_active), ("staff", True))
        response = self.post_action(self.staff, self.member)
        self.assertEqual(response.status_code, 403)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "member")

    def test_service_rechecks_superuser_authority(self):
        for actor in (self.member, self.staff):
            with self.subTest(actor=actor.username), self.assertRaises(PermissionDenied):
                anonymize_user(None, actor, self.member)
        User.objects.filter(pk=self.root.pk).update(is_superuser=False)
        with self.assertRaises(PermissionDenied):
            anonymize_user(None, self.root, self.member)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "member")

    def test_member_promoted_after_loading_is_not_anonymized(self):
        User.objects.filter(pk=self.member.pk).update(is_staff=True)
        self.assertFalse(anonymize_user(None, self.root, self.member))
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "member")
        self.assertTrue(UserRecoveryCode.objects.filter(user=self.member).exists())

    def test_audit_failure_rolls_back_identity_and_recovery_codes(self):
        with patch("audit.services.ActivityLog.objects.create", side_effect=DatabaseError("audit failed")):
            with self.assertRaises(DatabaseError):
                anonymize_user(None, self.root, self.member)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "member")
        self.assertEqual(self.member.email, "m@example.com")
        self.assertTrue(UserRecoveryCode.objects.filter(user=self.member).exists())
