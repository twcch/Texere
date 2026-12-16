"""補值來源的安全性：只有作者在工作台發出的來源有效；買完 credit 禮包可接續原任務，且不自動消費。"""
import time
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core import signing
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import CreditTransaction, SupportPack, SupportPackPurchase, User
from books.models import Book, Chapter, Genre
from core.models import SiteConfiguration
from core.task_return import (
    TASK_RETURN_TTL_SECONDS,
    issue_return_task,
    resolve_return_task,
    task_url,
)
from core.texts import site_text

from .models import PaymentOrder
from .services import create_order
from .tests import CONFIG, ECPAY_SETTINGS, TEST_CACHES, notice

SALT = "texere.payment-task-return.v1"


@override_settings(CACHES=TEST_CACHES, ECPAY_ENABLED=False)
class TaskReturnTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        SiteConfiguration.get()
        self.owner = User.objects.create_user("return-writer", birth_date="1990-01-01")
        self.other = User.objects.create_user("return-other", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.owner, title="來源作品")
        self.chapter = self.make_chapter(2)
        self.pack = SupportPack.objects.create(name="補值禮包", credits=300, price_twd=100)
        self.client.force_login(self.owner)

    def make_chapter(self, order):
        return Chapter.objects.create(
            book=self.book, order=order, title=f"草稿{order}", content="尚未發布的新修稿",
            status=Chapter.Status.DONE, word_count=9,
        )

    def token(self, *, user=None, tab="characters"):
        """工作台替作者發出的來源（只含會員、作品、章節 ID 與分頁）。"""
        return issue_return_task(
            user or self.owner, kind="studio", book_id=self.book.pk, chapter_id=self.chapter.pk, tab=tab,
        )

    def studio_path(self):
        return reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])

    def assert_no_spending(self):
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())
        self.assertEqual(User.objects.get(pk=self.owner.pk).credits, 0)

    def test_return_reopens_the_same_studio_chapter_and_tab_without_spending(self):
        """返回依章節 ID 回到原章節與分頁；前面插入新章也不會跑錯，返回本身不執行任何事。"""
        token = self.token()
        self.make_chapter(1)
        response = self.client.get(task_url("payments:return_task", token))
        self.assertEqual(response.status_code, 302)
        self.assertIn("no-store", response["Cache-Control"])
        destination = urlsplit(response["Location"])
        self.assertEqual(destination.path, self.studio_path())
        self.assertEqual(parse_qs(destination.query), {"tab": ["characters"], "return_task": [token]})
        self.assert_no_spending()

    def test_studio_issues_a_pack_link_that_returns_to_the_same_chapter(self):
        """工作台的「購買 credit」連結帶著來源；回到工作台時能辨認是從同一章離開的。"""
        page = self.client.get(self.studio_path())
        self.assertEqual(page.status_code, 200)
        config = page.context["studio_cfg"]
        packs = urlsplit(config["taskPacksUrl"])
        self.assertEqual(packs.path, reverse("books:support_packs"))
        token = parse_qs(packs.query)["return_task"][0]
        task = resolve_return_task(self.owner, token)
        self.assertEqual((task.kind, task.book_id, task.chapter_id), ("studio", self.book.pk, self.chapter.pk))
        self.assertIsNone(resolve_return_task(self.other, token))
        self.assertFalse(config["returnedTask"])
        returned = self.client.get(task.destination)
        self.assertTrue(returned.context["studio_cfg"]["returnedTask"])
        self.assert_no_spending()

    def test_reader_kind_tokens_are_no_longer_issued_or_accepted(self):
        """付費章節移除後，讀者來源不再發出；舊的讀者 token 一律當成失效來源。"""
        self.assertEqual(
            issue_return_task(self.owner, kind="reader", book_id=self.book.pk, chapter_id=self.chapter.pk), "",
        )
        legacy = signing.dumps(
            {"user": self.owner.pk, "kind": "reader", "book": self.book.pk, "chapter": self.chapter.pk, "tab": "write"},
            salt=SALT, compress=True,
        )
        self.assertIsNone(resolve_return_task(self.owner, legacy))
        page = self.client.get(task_url("books:support_packs", legacy))
        self.assertEqual(page.context["return_task"], "")
        self.assertTrue(page.context["return_task_invalid"])
        self.assertContains(
            page, f'<p class="account-hint" role="status">{site_text("task_return.invalid")}</p>', html=True,
        )
        self.assertNotContains(page, "data-task-return-link")
        response = self.client.get(task_url("payments:return_task", legacy))
        self.assertRedirects(response, reverse("books:my_books"), fetch_redirect_response=False)
        self.assertEqual(
            [str(message) for message in get_messages(response.wsgi_request)], [site_text("task_return.invalid")],
        )

    def test_membership_signature_expiry_and_external_redirect_attempts_are_rejected(self):
        token = self.token()
        self.assertIsNone(resolve_return_task(self.other, token))
        self.assertIsNone(resolve_return_task(AnonymousUser(), token))
        self.assertIsNone(resolve_return_task(self.owner, token + "tampered"))
        self.owner.is_active = False
        self.assertIsNone(resolve_return_task(self.owner, token))
        self.owner.is_active = True
        with patch("django.core.signing.time.time", return_value=time.time() - TASK_RETURN_TTL_SECONDS - 1):
            expired = self.token()
        self.assertIsNone(resolve_return_task(self.owner, expired))
        for raw in ("https://evil.example/", "//evil.example/", "/books/1/", "x" * 2049, expired):
            with self.subTest(raw=raw[:30]):
                response = self.client.get(reverse("payments:return_task"), {"return_task": raw, "next": "https://evil.example"})
                self.assertRedirects(response, reverse("books:my_books"), fetch_redirect_response=False)
        anonymous = Client().get(task_url("payments:return_task", token))
        self.assertEqual(urlsplit(anonymous["Location"]).path, reverse("accounts:login"))
        self.assert_no_spending()

    def test_signed_payload_must_have_known_types_and_actions(self):
        payload = {"user": self.owner.pk, "kind": "studio", "book": self.book.pk,
                   "chapter": self.chapter.pk, "tab": "write"}
        self.assertIsNotNone(resolve_return_task(self.owner, signing.dumps(payload, salt=SALT)))
        for change in ({"kind": "reader"}, {"kind": "https://evil.example"}, {"kind": []}, {"chapter": True},
                       {"chapter": 2**80}, {"book": 0}, {"tab": []}, {"tab": "revenue"},
                       {"user": str(self.owner.pk)}):
            with self.subTest(change=change):
                token = signing.dumps({**payload, **change}, salt=SALT)
                self.assertIsNone(resolve_return_task(self.owner, token))
        self.assertIsNone(resolve_return_task(self.owner, signing.dumps(["studio"], salt=SALT)))
        self.assertIsNone(resolve_return_task(self.owner, signing.dumps(payload, salt="another-salt")))
        # 已移除的收益分頁不能成為返回目的地：發出時就退回寫作分頁
        removed_tab = resolve_return_task(self.owner, self.token(tab="revenue"))
        self.assertEqual(removed_tab.tab, "write")

    def test_return_rechecks_owner_enabled_age_and_resource_existence(self):
        token = self.token()
        # 私人作品仍是作者自己的工作台
        self.assertFalse(self.book.is_public)
        self.assertIsNotNone(resolve_return_task(self.owner, token))
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        self.assertIsNone(resolve_return_task(self.owner, token))
        User.objects.filter(pk=self.owner.pk).update(is_active=True)
        genre = Genre.objects.create(name="18 禁", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        self.owner.birth_date = date(2015, 1, 1)
        self.assertIsNone(resolve_return_task(self.owner, token))
        self.owner.birth_date = date(1990, 1, 1)
        self.assertIsNotNone(resolve_return_task(self.owner, token))
        moved = Book.objects.create(owner=self.owner, title="另一本")
        Chapter.objects.filter(pk=self.chapter.pk).update(book=moved)
        self.assertIsNone(resolve_return_task(self.owner, token))
        Chapter.objects.filter(pk=self.chapter.pk).update(book=self.book)
        self.chapter.delete()
        self.assertIsNone(resolve_return_task(self.owner, token))

    def test_studio_return_requires_author_and_stops_if_another_generation_is_running(self):
        token = self.token()
        self.assertIsNone(resolve_return_task(self.other, token))
        destination = resolve_return_task(self.owner, token).destination
        self.assertEqual(urlsplit(destination).path, self.studio_path())
        self.assertEqual(parse_qs(urlsplit(destination).query)["tab"], ["characters"])
        forged_scope = self.token(user=self.other)
        self.assertIsNone(resolve_return_task(self.other, forged_scope))
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        self.assertIsNone(resolve_return_task(self.owner, token))

    @override_settings(**ECPAY_SETTINGS)
    def test_paid_pack_checkout_from_a_studio_task_keeps_the_source_on_the_order(self):
        token = self.token()
        page = self.client.get(task_url("books:support_packs", token))
        self.assertEqual(page.context["return_task"], token)
        self.assertContains(page, f'name="return_task" value="{token}"')
        self.assertContains(page, f'href="{task_url("payments:return_task", token)}"')
        checkout = self.client.post(reverse("books:buy_support_pack"), {
            "pack": self.pack.pk, "return_task": token,
            "request_key": page.context["pack_cards"][0]["purchase_key"],
        })
        self.assertEqual(checkout.status_code, 200)
        self.assertTemplateUsed(checkout, "payments/checkout.html")
        order = PaymentOrder.objects.get()
        self.assertEqual(
            (order.kind, order.support_pack_id, order.return_task),
            (PaymentOrder.Kind.SUPPORT_PACK, self.pack.pk, token),
        )
        self.assertContains(checkout, f'href="{task_url("payments:return_task", token)}"')
        self.assert_no_spending()
        # 綠界導回不攜帶來源 query，仍從本站訂單取得來源；重播不重複入帳。
        for _ in range(2):
            callback = Client().post(reverse("payments:ecpay_result"), notice(order))
            self.assertEqual(callback.status_code, 303)
        paid_page = self.client.get(callback["Location"])
        self.assertContains(paid_page, 'data-status="paid"')
        self.assertEqual(paid_page.context["return_task"], token)
        self.assertEqual(paid_page.context["task_return"].kind, "studio")
        self.assertContains(paid_page, f'href="{task_url("payments:return_task", token)}"')
        self.assertContains(paid_page, f'href="{task_url("books:support_packs", token)}"')
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.credits, 300)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)
        # 返回只是導覽：回到原章節，不替作者執行或再次扣款
        back = self.client.get(paid_page.context["task_return_url"])
        self.assertEqual(urlsplit(back["Location"]).path, self.studio_path())
        self.assertEqual(CreditTransaction.objects.count(), 1)

    def test_pending_failed_review_and_expired_order_return_do_not_modify_balances(self):
        token = self.token()
        order = create_order(user=self.owner, support_pack=self.pack, config=CONFIG, return_task=token)
        self.assertEqual(order.return_task, token)
        for status in (PaymentOrder.Status.PENDING, PaymentOrder.Status.FAILED, PaymentOrder.Status.NEEDS_REVIEW):
            with self.subTest(status=status):
                PaymentOrder.objects.filter(pk=order.pk).update(status=status)
                page = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
                self.assertEqual(page.context["return_task"], token)
                self.assertContains(page, task_url("payments:return_task", token))
        with patch("django.core.signing.time.time", return_value=time.time() + TASK_RETURN_TTL_SECONDS + 2):
            page = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
        self.assertTrue(page.context["return_task_invalid"])
        self.assertNotContains(page, "data-task-return-link")
        self.assert_no_spending()

    @override_settings(**ECPAY_SETTINGS)
    def test_rejected_signature_and_failed_callback_keep_source_without_granting(self):
        token = self.token()
        order = create_order(user=self.owner, support_pack=self.pack, config=CONFIG, return_task=token)
        forged = {**notice(order), "CheckMacValue": "0" * 64}
        self.assertEqual(Client().post(reverse("payments:ecpay_notification"), forged).status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        callback = Client().post(reverse("payments:ecpay_result"), notice(
            order, RtnCode="10100058", RtnMsg="付款未完成", PaymentDate="0001/01/01 00:00:00",
        ))
        self.assertEqual(callback.status_code, 303)
        with patch("payments.views.reconcile_order", return_value=None):
            page = self.client.get(callback["Location"])
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.FAILED)
        self.assertEqual(page.context["return_task"], token)
        self.assertContains(page, task_url("payments:return_task", token))
        self.assertContains(page, f'href="{task_url("books:support_packs", token)}"')
        self.assert_no_spending()

    @override_settings(**ECPAY_SETTINGS)
    def test_cross_account_source_is_not_persisted_and_others_order_is_404(self):
        foreign = create_order(
            user=self.owner, support_pack=self.pack, config=CONFIG, return_task=self.token(user=self.other),
        )
        self.assertEqual(foreign.return_task, "")
        mine = create_order(user=self.owner, support_pack=self.pack, config=CONFIG, return_task=self.token())
        self.client.force_login(self.other)
        with patch("payments.views.reconcile_order") as reconcile:
            response = self.client.get(reverse("payments:order", args=[mine.merchant_trade_no]))
        self.assertEqual(response.status_code, 404)
        reconcile.assert_not_called()

    def test_free_pack_claim_from_a_studio_task_keeps_source_and_replay_does_not_double_grant(self):
        free = SupportPack.objects.create(name="免費補給", credits=120, price_twd=0, purchase_interval_days=1)
        token = self.token()
        page = self.client.get(task_url("books:support_packs", token))
        self.assertEqual(page.context["return_task"], token)
        self.assertContains(page, f'name="return_task" value="{token}"')
        card = next(card for card in page.context["pack_cards"] if card["pack"].pk == free.pk)
        self.assertTrue(card["can_purchase"])
        payload = {"pack": free.pk, "return_task": token, "request_key": card["purchase_key"]}
        for _ in range(2):
            result = self.client.post(reverse("books:buy_support_pack"), payload)
            self.assertRedirects(result, task_url("books:support_packs", token) + f"#pack-{free.pk}", fetch_redirect_response=False)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.credits, 120)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)
        self.assertFalse(PaymentOrder.objects.exists())

    def test_unavailable_payment_keeps_source_without_creating_orders(self):
        token = self.token()
        result = self.client.post(reverse("books:buy_support_pack"), {"pack": self.pack.pk, "return_task": token})
        self.assertRedirects(result, task_url("books:support_packs", token) + f"#pack-{self.pack.pk}", fetch_redirect_response=False)
        page = self.client.get(task_url("books:support_packs", token))
        self.assertEqual(page.context["return_task"], token)
        self.assertContains(page, f'href="{task_url("payments:return_task", token)}"')
        card = page.context["pack_cards"][0]
        self.assertEqual((card["can_purchase"], card["status"]), (False, "payment_unavailable"))
        self.assertFalse(PaymentOrder.objects.exists())
        self.assert_no_spending()

    @override_settings(**ECPAY_SETTINGS)
    def test_ineligible_checkout_keeps_source_and_opens_no_new_order(self):
        once = SupportPack.objects.create(name="限購一次", credits=200, price_twd=50, purchase_interval_days=0)
        settled = create_order(user=self.owner, support_pack=once, config=CONFIG)
        self.assertEqual(Client().post(reverse("payments:ecpay_notification"), notice(settled)).content, b"1|OK")
        token = self.token()
        result = self.client.post(reverse("books:buy_support_pack"), {"pack": once.pk, "return_task": token})
        self.assertRedirects(result, task_url("books:support_packs", token) + f"#pack-{once.pk}", fetch_redirect_response=False)
        self.assertEqual(list(PaymentOrder.objects.values_list("pk", flat=True)), [settled.pk])
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.credits, 200)

    def test_normal_pack_page_without_source_keeps_its_existing_flow(self):
        page = self.client.get(reverse("books:support_packs"))
        self.assertEqual(page.context["return_task"], "")
        self.assertFalse(page.context["return_task_invalid"])
        self.assertEqual(page.context["task_packs_url"], reverse("books:support_packs"))
        self.assertNotContains(page, "data-task-return-link")
        self.assertNotContains(page, 'name="return_task"')
