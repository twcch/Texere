"""會員付款紀錄完整分頁、穩定排序及所有權；列表不呼叫綠界或異動帳務。"""
import re
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.texts import site_text
from payments.models import PaymentOrder

from .models import SupportPack, User


class _HistoryPagination(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.links = []
        self.in_pagination = False
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "nav" and "collection-pagination" in attributes.get("class", "").split():
            self.in_pagination = True
        if tag == "a" and self.in_pagination:
            self.links.append(attributes["href"])

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_pagination = False


class PaymentHistoryPaginationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            "payment-history-reader", email="payment-history@example.com", birth_date="1990-01-01", credits=500,
        )
        self.other = User.objects.create_user("other-history-reader", birth_date="1990-01-01")
        self.pack = SupportPack.objects.create(name="歷史禮包", credits=100, price_twd=10)
        self.client.force_login(self.user)
        self.url = reverse("accounts:account")

    def make_orders(self, user, count, *, at=None, legacy=False):
        """一批同時建立的付款訂單：預設是 credit 禮包現金單，legacy=True 是已停用的舊制儲值紀錄。"""
        at = at or timezone.now()
        payload = (
            {"kind": PaymentOrder.Kind.COIN_TOPUP} if legacy else {
                "kind": PaymentOrder.Kind.SUPPORT_PACK, "support_pack": self.pack,
                "support_pack_name": self.pack.name, "credits": self.pack.credits,
            }
        )
        return [PaymentOrder.objects.create(
            user=user, amount_twd=10, environment="stage", merchant_id="3002607", created_at=at, **payload,
        ) for _ in range(count)]

    def test_older_payment_orders_are_available_with_same_time_ordering_and_member_isolation(self):
        at = timezone.now()
        mine = self.make_orders(self.user, 3, at=at, legacy=True) + self.make_orders(self.user, 10, at=at)
        foreign = self.make_orders(self.other, 4)
        before = (self.user.credits, self.user.transactions.count(), self.user.support_pack_purchases.count())
        with patch("payments.ecpay.requests.post") as gateway:
            first = self.client.get(self.url)
            second = self.client.get(self.url, {"payment_page": 2})
        gateway.assert_not_called()
        self.assertEqual([order.pk for order in first.context["payment_orders"]], [order.pk for order in reversed(mine[3:])])
        self.assertEqual([order.pk for order in second.context["payment_orders"]], [order.pk for order in reversed(mine[:3])])
        self.assertEqual(second.context["payment_page_obj"].paginator.count, 13)
        self.assertContains(second, "第 11–13 筆，共 13 筆")
        for order in foreign:
            self.assertNotContains(first, order.merchant_trade_no)
            self.assertNotContains(second, order.merchant_trade_no)
        # 舊制儲值單仍列在較早的頁面，標示為已停用的項目；禮包單顯示禮包名稱
        self.assertContains(first, self.pack.name)
        for order in mine[:3]:
            self.assertContains(
                second,
                f'<a href="{reverse("payments:order", args=[order.merchant_trade_no])}">{order.get_kind_display()}</a>',
                html=True,
            )
        self.user.refresh_from_db()
        self.assertEqual(
            (self.user.credits, self.user.transactions.count(), self.user.support_pack_purchases.count()), before,
        )

    def test_payment_pagination_uses_its_own_query_key_and_returns_to_the_orders_section(self):
        self.make_orders(self.user, 23)
        response = self.client.get(self.url, {"payment_page": 2, "page": 99})
        self.assertEqual(response.context["payment_page_obj"].number, 2)
        links = _HistoryPagination(response).links
        self.assertTrue(links)
        for href in links:
            parts = urlsplit(href)
            self.assertEqual(set(parse_qs(parts.query)), {"payment_page"})
            self.assertEqual(parts.fragment, "payment-orders")
        self.assertEqual(self.client.get(self.url, {"page": 2}).context["payment_page_obj"].number, 1)

    def test_invalid_and_out_of_range_payment_pages_stay_bounded(self):
        self.make_orders(self.user, 12)
        for value, expected in (("bad", 1), ("9" * 5000, 1), ("999999", 2), ("-1", 2)):
            with self.subTest(value=value[:20]):
                response = self.client.get(self.url, {"payment_page": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["payment_page_obj"].number, expected)
                self.assertLessEqual(len(response.context["payment_orders"]), 10)

    def test_empty_history_preserves_the_existing_empty_state_without_pagination(self):
        response = self.client.get(self.url, {"payment_page": 2})
        self.assertContains(response, site_text("account.orders_empty"))
        self.assertEqual(response.context["payment_page_obj"].paginator.count, 0)
        self.assertEqual(list(response.context["payment_orders"]), [])
        self.assertEqual(_HistoryPagination(response).links, [])

    def test_profile_validation_failure_keeps_the_requested_history_page(self):
        self.make_orders(self.user, 12)
        response = self.client.post(self.url + "?payment_page=2", {
            "form_type": "profile", "email": "invalid-email", "pen_name": "不應存入",
        })
        self.assertIn("email", response.context["profile_form"].errors)
        self.assertEqual(response.context["payment_page_obj"].number, 2)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "payment-history@example.com")

    def test_queries_stay_constant_across_multiple_pages_with_bounded_order_reads(self):
        self.make_orders(self.user, 2)
        self.client.get(self.url)

        def measure(params):
            with CaptureQueriesContext(connection) as captured:
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, 200)
            sqls = [query["sql"] for query in captured]
            orders = [sql for sql in sqls if 'FROM "payments_paymentorder"' in sql]
            self.assertEqual(len(orders), 2)
            limits = [int(match.group(1)) for sql in orders if (match := re.search(r"\bLIMIT (\d+)\b", sql))]
            self.assertEqual(len(limits), 1)
            self.assertLessEqual(limits[0], 10)
            if params.get("payment_page") == 2:
                self.assertTrue(any("OFFSET 10" in sql for sql in orders))
            return len(sqls)

        before = measure({})
        self.make_orders(self.user, 25)
        self.assertEqual(measure({"payment_page": 2}), before)

    def test_anonymous_member_cannot_read_a_later_history_page(self):
        self.make_orders(self.user, 12)
        self.client.logout()
        response = self.client.get(self.url, {"payment_page": 2})
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response["Location"])
        self.assertEqual(target.path, reverse("accounts:login"))
        self.assertEqual(parse_qs(target.query)["next"], [self.url + "?payment_page=2"])
