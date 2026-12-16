"""安全標頭契約：前台每個回應都有 CSP，行內 script 必須帶本次請求的 nonce；CSRF cookie 為 HttpOnly。"""
import re
from html.parser import HTMLParser
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import SupportPack, User
from books.models import Book

from .middleware import SecurityHeadersMiddleware

# 綠界官方公開的 stage 測試特店；與 payments 測試一樣明確指定，不依賴本機環境變數。
ECPAY_STAGE_SETTINGS = {
    "ECPAY_ENABLED": True,
    "ECPAY_ENVIRONMENT": "stage",
    "ECPAY_MERCHANT_ID": settings.ECPAY_STAGE_TEST_MERCHANT["merchant_id"],
    "ECPAY_HASH_KEY": settings.ECPAY_STAGE_TEST_MERCHANT["hash_key"],
    "ECPAY_HASH_IV": settings.ECPAY_STAGE_TEST_MERCHANT["hash_iv"],
    "ECPAY_CALLBACK_BASE_URL": "https://pay.example.test",
    "ECPAY_CHOOSE_PAYMENT": "Credit",
}


class _ScriptTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs))


class SecurityHeaderTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("header-member", birth_date="1990-01-01", credits=100)
        self.book = Book.objects.create(owner=self.user, title="標頭測試作品")

    def assert_csp_and_nonced_scripts(self, response):
        self.assertEqual(response.status_code, 200)
        csp = response["Content-Security-Policy"]
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        self.assertIn("script-src 'self' 'nonce-", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertEqual(response["Permissions-Policy"], SecurityHeadersMiddleware.PERMISSIONS_POLICY)
        parser = _ScriptTags()
        parser.feed(response.content.decode())
        self.assertTrue(parser.scripts, "頁面應該至少載入一支 JS")
        for attrs in parser.scripts:
            if "src" in attrs:
                self.assertTrue(attrs["src"].startswith("/static/"), attrs)
            elif attrs.get("type") == "application/json":
                continue
            else:
                self.assertEqual(attrs.get("nonce"), nonce, attrs)
        return nonce

    def test_public_pages_only_run_local_or_nonced_scripts(self):
        for name in ("books:home", "books:shelf", "accounts:login", "accounts:register"):
            with self.subTest(page=name):
                self.assert_csp_and_nonced_scripts(self.client.get(reverse(name)))

    def test_member_pages_only_run_local_or_nonced_scripts(self):
        self.client.force_login(self.user)
        pages = [reverse(name) for name in ("books:my_books", "books:support_packs", "accounts:account", "books:new_book")]
        pages.append(reverse("books:studio", args=[self.book.pk]))
        for url in pages:
            with self.subTest(page=url):
                self.assert_csp_and_nonced_scripts(self.client.get(url, follow=True))

    def test_each_request_gets_its_own_nonce(self):
        first = self.client.get(reverse("books:home"))["Content-Security-Policy"]
        second = self.client.get(reverse("books:home"))["Content-Security-Policy"]
        self.assertNotEqual(first, second)

    @override_settings(**ECPAY_STAGE_SETTINGS)
    def test_checkout_page_inline_script_carries_the_nonce(self):
        pack = SupportPack.objects.create(name="標頭測試禮包", credits=500, price_twd=150)
        self.client.force_login(self.user)
        response = self.client.post(reverse("books:buy_support_pack"), {"pack": pack.pk, "request_key": str(uuid4())})
        self.assertTemplateUsed(response, "payments/checkout.html")
        nonce = self.assert_csp_and_nonced_scripts(response)
        self.assertIn(f'<script nonce="{nonce}">', response.content.decode())
        self.assertIn("form-action 'self' https://payment-stage.ecpay.com.tw https://payment.ecpay.com.tw", response["Content-Security-Policy"])

    def test_json_api_responses_carry_the_headers_too(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("api:chat_session"))
        self.assertIn("Content-Security-Policy", response)
        self.assertIn("Permissions-Policy", response)

    def test_admin_pages_skip_csp_but_keep_permissions_policy(self):
        self.client.force_login(User.objects.create_superuser("header-admin", birth_date="1990-01-01"))
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Content-Security-Policy", response)
        self.assertEqual(response["Permissions-Policy"], SecurityHeadersMiddleware.PERMISSIONS_POLICY)

    @override_settings(CSP_ENABLED=False)
    def test_csp_can_be_switched_off_for_deployments_that_set_it_elsewhere(self):
        response = self.client.get(reverse("books:home"))
        self.assertNotIn("Content-Security-Policy", response)
        self.assertIn("Permissions-Policy", response)

    def test_csrf_cookie_is_http_only_and_session_cookie_stays_http_only(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertTrue(response.cookies[settings.CSRF_COOKIE_NAME]["httponly"])
        self.client.force_login(self.user)
        response = self.client.get(reverse("books:my_books"))
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
