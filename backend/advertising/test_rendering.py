"""廣告只在有公開內容的指定版位顯示；第三方代碼不進入私有或付款頁。"""
import re
from html.parser import HTMLParser

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import SupportPack, User
from books.models import Book, Chapter, Genre
from books.testing import publish_chapters
from core.middleware import SecurityHeadersMiddleware
from payments.models import PaymentOrder

from .models import AdPlacement, AdSenseConfiguration

CLIENT = "ca-pub-1234567890123456"
SITE_CODE = f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={CLIENT}" crossorigin="anonymous"></script>'
UNIT_CODE = f'''<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={CLIENT}" crossorigin="anonymous"></script>
<!-- display -->
<ins class="adsbygoogle" style="display:block" data-ad-client="{CLIENT}" data-ad-slot="1234567890" data-ad-format="auto" data-full-width-responsive="true"></ins>
<script>(adsbygoogle = window.adsbygoogle || []).push({{}});</script>'''


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs))


class AdvertisingRenderingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user("ads-author", birth_date="1990-01-01")
        self.member = User.objects.create_user("ads-reader", birth_date="1990-01-01")
        self.admin = User.objects.create_superuser("ads-admin", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.owner, title="公開故事", is_public=True)
        self.chapter = publish_chapters(Chapter.objects.create(book=self.book, order=1, title="故事起點", status="done", content="公開的故事正文。" * 100))
        self.config, _ = AdSenseConfiguration.objects.get_or_create(pk=1)
        self.config.site_code = SITE_CODE
        self.config.enabled = True
        self.config.full_clean()
        self.config.save()
        for slot, name in AdPlacement.Slot.choices:
            placement, _ = AdPlacement.objects.get_or_create(slot=slot, defaults={"name": name})
            placement.code = UNIT_CODE
            placement.enabled = True
            placement.full_clean()
            placement.save()

    def assert_active(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-ad-client="{CLIENT}"')
        self.assertContains(response, "js/advertising.js")
        self.assertIn("'strict-dynamic'", response["Content-Security-Policy"])

    def assert_inactive(self, response):
        self.assertNotContains(response, "js/advertising.js", status_code=response.status_code)
        self.assertNotContains(response, 'data-ad-client="', status_code=response.status_code)
        self.assertNotIn("'strict-dynamic'", response["Content-Security-Policy"])
        self.assertNotIn("'unsafe-eval'", response["Content-Security-Policy"])

    def test_all_public_content_pages_use_their_own_placements(self):
        pages = [
            (reverse("books:home"), 3), (reverse("books:shelf"), 2),
            (reverse("books:reader", args=[self.book.pk]), 2),
            (reverse("books:reader_chapter", args=[self.book.pk, 1]), 2),
        ]
        for url, count in pages:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assert_active(response)
                self.assertEqual(response.content.decode().count(f'data-ad-client="{CLIENT}"'), count)

    def test_google_loader_is_owned_by_one_local_nonced_script(self):
        response = self.client.get(reverse("books:home"))
        self.assert_active(response)
        body = response.content.decode()
        self.assertEqual(body.count("js/advertising.js"), 1)
        self.assertNotIn("(adsbygoogle = window", body)
        parser = _Scripts()
        parser.feed(body)
        nonce = re.search(r"'nonce-([^']+)'", response["Content-Security-Policy"]).group(1)
        for attrs in parser.scripts:
            if attrs.get("type") != "application/json":
                self.assertEqual(attrs.get("nonce"), nonce, attrs)

    def test_authenticated_public_page_chat_scripts_also_have_nonce(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("books:shelf"))
        self.assert_active(response)
        parser = _Scripts()
        parser.feed(response.content.decode())
        nonce = re.search(r"'nonce-([^']+)'", response["Content-Security-Policy"]).group(1)
        for attrs in parser.scripts:
            if attrs.get("type") != "application/json":
                self.assertEqual(attrs.get("nonce"), nonce, attrs)

    def test_global_switch_stops_ads_but_retains_verification(self):
        self.config.enabled = False
        self.config.save()
        response = self.client.get(reverse("books:home"))
        self.assert_inactive(response)
        self.assertContains(response, f'<meta name="google-adsense-account" content="{CLIENT}">')

    def test_each_slot_can_be_disabled_without_empty_markup(self):
        AdPlacement.objects.filter(slot__startswith="home_").update(enabled=False)
        response = self.client.get(reverse("books:home"))
        self.assert_inactive(response)
        self.assertNotContains(response, 'class="ad-slot ')

    def test_blank_invalid_or_mismatched_stored_code_is_not_rendered(self):
        for code in ("", UNIT_CODE.replace(CLIENT, "ca-pub-9876543210987654"), UNIT_CODE + '<img src="/" onerror="alert(1)">'):
            with self.subTest(code=code):
                AdPlacement.objects.filter(slot__startswith="home_").update(code=code)
                self.assert_inactive(self.client.get(reverse("books:home")))

    def test_invalid_site_code_never_loads_ads_or_verification(self):
        AdSenseConfiguration.objects.filter(pk=1).update(site_code='<script src="https://example.com/evil.js"></script>')
        response = self.client.get(reverse("books:home"))
        self.assert_inactive(response)
        self.assertNotContains(response, 'name="google-adsense-account"')

    def test_login_account_payment_and_editor_pages_never_show_ads(self):
        for name in ("accounts:login", "accounts:register"):
            self.assert_inactive(self.client.get(reverse(name)))
        self.client.force_login(self.owner)
        # 已登入時驗證入口本身；導向的公開首頁可依既有規則顯示廣告。
        for name in ("accounts:login", "accounts:register"):
            self.assert_inactive(self.client.get(reverse(name)))
        pack = SupportPack.objects.create(name="廣告測試禮包", credits=100, price_twd=100)
        # 已結束的訂單不會再向綠界查詢；付款訂單頁與禮包頁一樣不能出現廣告。
        order = PaymentOrder.objects.create(
            user=self.owner, kind=PaymentOrder.Kind.SUPPORT_PACK, support_pack=pack, support_pack_name=pack.name,
            credits=pack.credits, amount_twd=pack.price_twd, environment="stage", merchant_id="3002607",
            status=PaymentOrder.Status.FAILED,
        )
        pages = [reverse(name) for name in (
            "accounts:account", "books:my_books", "books:new_book", "books:support_packs",
        )]
        pages.append(reverse("payments:order", args=[order.merchant_trade_no]))
        pages.append(reverse("books:studio", args=[self.book.pk]))
        for url in pages:
            with self.subTest(url=url):
                response = self.client.get(url, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assert_inactive(response)

    def test_empty_shelf_and_unfinished_book_do_not_load_google(self):
        self.assert_inactive(self.client.get(reverse("books:shelf"), {"q": "完全無結果"}))
        self.chapter.delete()
        self.assert_inactive(self.client.get(reverse("books:reader", args=[self.book.pk])))

    def test_private_reader_never_shows_ads_even_for_author(self):
        self.book.is_public = False
        self.book.save()
        self.client.force_login(self.owner)
        self.assert_inactive(self.client.get(reverse("books:reader", args=[self.book.pk])))

    def test_adult_genre_hides_ads_even_for_authorized_adult(self):
        self.book.genre = Genre.objects.create(name="18禁", is_age_restricted=True)
        self.book.save()
        self.client.force_login(self.member)
        for url in (reverse("books:home"), reverse("books:shelf"), reverse("books:reader", args=[self.book.pk])):
            with self.subTest(url=url):
                self.assert_inactive(self.client.get(url))

    def test_later_published_chapter_shows_ads_for_every_viewer(self):
        """付費章節退役後，後面各章發布的正文都是一般公開內容：訪客、會員與作者都依同一規則顯示廣告。"""
        later = publish_chapters(Chapter.objects.create(
            book=self.book, order=2, title="後續章節", status="done", content="後續的公開正文。" * 100,
        ))
        url = reverse("books:reader_chapter", args=[self.book.pk, 2])
        for user in (None, self.member, self.owner):
            with self.subTest(user=getattr(user, "username", "visitor")):
                self.client.logout()
                if user is not None:
                    self.client.force_login(user)
                response = self.client.get(url)
                self.assert_active(response)
                self.assertEqual(response.context["chapter"].pk, later.pk)

    def test_blank_published_chapter_does_not_load_google(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content=" \n\t ")
        publish_chapters(Chapter.objects.filter(pk=self.chapter.pk))
        for url in (reverse("books:reader", args=[self.book.pk]), reverse("books:reader_chapter", args=[self.book.pk, 1])):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assert_inactive(response)

    def test_missing_book_error_page_does_not_show_ads(self):
        response = self.client.get(reverse("books:reader", args=[999999]))
        self.assertEqual(response.status_code, 404)
        self.assert_inactive(response)

    def test_all_slots_share_two_advertising_queries_per_request(self):
        for slots in (("home_banner",), ("home_banner", "home_sidebar", "home_feed")):
            AdPlacement.objects.filter(slot__startswith="home_").update(enabled=False)
            AdPlacement.objects.filter(slot__in=slots).update(enabled=True)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse("books:home"))
            self.assert_active(response)
            ad_queries = [q["sql"] for q in queries if 'FROM "advertising_' in q["sql"]]
            self.assertEqual(len(ad_queries), 2, ad_queries)

    def test_staff_preview_displays_disabled_slots_without_google_requests(self):
        self.config.enabled = False
        self.config.save()
        AdPlacement.objects.all().update(enabled=False, code="")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("books:home"), {"ad_preview": "1"})
        self.assert_inactive(response)
        self.assertContains(response, "廣告版位預覽", count=3)

    def test_preview_requires_staff_and_explicit_model_permission(self):
        self.config.enabled = False
        self.config.save()
        for user in (self.member, User.objects.create_user("ad-staff", is_staff=True, birth_date="1990-01-01")):
            self.client.force_login(user)
            response = self.client.get(reverse("books:home"), {"ad_preview": "1"})
            self.assertNotContains(response, "廣告版位預覽")
            self.assert_inactive(response)
        staff = User.objects.get(username="ad-staff")
        staff.user_permissions.add(Permission.objects.get(codename="view_adplacement", content_type__app_label="advertising"))
        self.client.force_login(staff)
        self.assertContains(self.client.get(reverse("books:home"), {"ad_preview": "1"}), "廣告版位預覽", count=3)

    def test_ads_txt_uses_current_publisher_while_display_is_disabled(self):
        self.config.enabled = False
        self.config.save()
        response = self.client.get(reverse("advertising:ads_txt"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n")
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertIn("no-store", response["Cache-Control"])
        self.assert_inactive(response)

    def test_ads_txt_without_configuration_returns_404_and_accepts_only_safe_methods(self):
        AdSenseConfiguration.objects.filter(pk=1).update(site_code="", publisher_id="")
        self.assertEqual(self.client.get(reverse("advertising:ads_txt")).status_code, 404)
        self.assertEqual(self.client.post(reverse("advertising:ads_txt")).status_code, 405)


class AdvertisingPolicyTests(TestCase):
    def test_adsense_policy_never_allows_untrusted_inline_script(self):
        policy = SecurityHeadersMiddleware.policy("test-nonce", adsense=True)
        script = next(part for part in policy.split("; ") if part.startswith("script-src "))
        self.assertIn("'nonce-test-nonce'", script)
        self.assertIn("'strict-dynamic'", script)
        self.assertNotIn("'unsafe-inline'", script)
        self.assertIn("object-src 'none'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("form-action 'self' https://payment-stage.ecpay.com.tw", policy)

    def test_active_flag_cannot_relax_json_redirect_or_error_responses(self):
        for status, content_type in ((200, "application/json"), (302, "text/html"), (400, "text/html"), (404, "text/html"), (503, "text/html")):
            request = RequestFactory().get("/")
            request.adsense_active = True
            middleware = SecurityHeadersMiddleware(lambda request: HttpResponse("", status=status, content_type=content_type))
            response = middleware(request)
            self.assertNotIn("strict-dynamic", response["Content-Security-Policy"])
