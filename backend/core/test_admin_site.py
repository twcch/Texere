"""營運首頁：權限、查詢範圍、唯讀行為與現有後台路由相容性。"""
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import SupportPack, User
from audit.models import AiCallLog
from books.models import Book
from payments.models import PaymentOrder

from .admin_dashboard import build_admin_dashboard
from .admin_site import TexereAdminSite
from .models import SiteConfiguration


class AdminDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser("dashboard-admin", birth_date="1990-01-01")

    def request(self, user=None):
        request = RequestFactory().get(reverse("admin:index"))
        request.user = user or self.superuser
        return request

    def staff(self, *permissions):
        user = User.objects.create_user("limited-staff", birth_date="1990-01-01", is_staff=True)
        for permission in permissions:
            app_label, codename = permission.split(".")
            user.user_permissions.add(Permission.objects.get(
                content_type__app_label=app_label, codename=codename,
            ))
        user.get_all_permissions()  # 將權限查詢與首頁的資料查詢分開計數。
        return user

    @staticmethod
    def cards(dashboard):
        return {item["key"]: item for item in dashboard["metrics"] + dashboard["attention"]}

    def test_default_site_preserves_registry_and_url_namespace(self):
        self.assertIsInstance(admin.site, TexereAdminSite)
        self.assertEqual(apps.get_app_config("admin").default_site, "core.admin_site.TexereAdminSite")
        self.assertTrue(admin.site.is_registered(Book))
        self.assertTrue(admin.site.is_registered(User))
        self.assertTrue(admin.site.is_registered(AiCallLog))
        self.assertEqual(reverse("admin:index"), "/admin/")
        self.assertEqual(reverse("admin:books_book_changelist"), "/admin/books/book/")

    def test_empty_data_returns_zero_without_creating_site_configuration(self):
        SiteConfiguration.objects.all().delete()
        with patch.object(SiteConfiguration, "get", side_effect=AssertionError("must not create")):
            with self.assertNumQueries(4):
                dashboard = build_admin_dashboard(admin.site, self.request())
        cards = self.cards(dashboard)
        # 金幣兌換已移除：首頁只剩作品、會員、付款待處理與 AI 失敗四張卡。
        self.assertEqual(list(cards), ["books", "members", "payments_review", "ai_failures"])
        self.assertEqual(cards["books"]["value"], 0)
        self.assertEqual(cards["members"]["value"], 1)
        self.assertEqual(cards["payments_review"]["value"], 0)
        self.assertEqual(cards["ai_failures"]["value"], 0)
        self.assertTrue(all(item["tone"] == "neutral" for item in cards.values()))
        self.assertTrue(timezone.is_aware(dashboard["generated_at"]))
        self.assertFalse(SiteConfiguration.objects.exists())

    def test_staff_without_permissions_does_not_query_summary_models(self):
        request = self.request(self.staff())
        with self.assertNumQueries(0):
            dashboard = build_admin_dashboard(admin.site, request)
        self.assertEqual(dashboard["metrics"], [])
        self.assertEqual(dashboard["attention"], [])

    def test_non_staff_never_receives_summary_even_with_model_permission(self):
        user = self.staff("books.view_book")
        user.is_staff = False
        with self.assertNumQueries(0):
            dashboard = build_admin_dashboard(admin.site, self.request(user))
        self.assertEqual(self.cards(dashboard), {})

    def test_add_only_permission_does_not_allow_counting_existing_books(self):
        request = self.request(self.staff("books.add_book"))
        with self.assertNumQueries(0):
            dashboard = build_admin_dashboard(admin.site, request)
        self.assertEqual(self.cards(dashboard), {})

    def test_view_permission_shows_only_that_metric_and_skips_other_querysets(self):
        request = self.request(self.staff("books.view_book"))
        with patch.object(admin.site._registry[User], "get_queryset", side_effect=AssertionError("members")):
            with patch.object(admin.site._registry[PaymentOrder], "get_queryset", side_effect=AssertionError("payments")):
                with self.assertNumQueries(1):
                    dashboard = build_admin_dashboard(admin.site, request)
        self.assertEqual(list(self.cards(dashboard)), ["books"])

    def test_change_permission_also_allows_the_metric(self):
        request = self.request(self.staff("books.change_book"))
        dashboard = build_admin_dashboard(admin.site, request)
        self.assertEqual(list(self.cards(dashboard)), ["books"])

    def test_ai_logs_keep_superuser_gate_even_when_staff_has_view_permission(self):
        request = self.request(self.staff("audit.view_aicalllog"))
        with patch.object(admin.site._registry[AiCallLog], "get_queryset", side_effect=AssertionError("private log")):
            with self.assertNumQueries(0):
                dashboard = build_admin_dashboard(admin.site, request)
        self.assertEqual(dashboard["attention"], [])

    def test_counts_respect_custom_admin_queryset_restrictions(self):
        staff = self.staff("books.view_book")
        Book.objects.create(owner=staff, title="可見作品")
        Book.objects.create(owner=self.superuser, title="其他作品")
        scoped = Book.objects.filter(owner=staff)
        with patch.object(admin.site._registry[Book], "get_queryset", return_value=scoped):
            dashboard = build_admin_dashboard(admin.site, self.request(staff))
        self.assertEqual(self.cards(dashboard)["books"]["value"], 1)

    def test_attention_counts_match_filtered_admin_links_and_stay_bounded(self):
        now = timezone.now()
        pack = SupportPack.objects.create(name="測試禮包", credits=100, price_twd=100)
        for index, status in enumerate((PaymentOrder.Status.NEEDS_REVIEW, PaymentOrder.Status.PENDING)):
            PaymentOrder.objects.create(
                merchant_trade_no=f"DASHBOARD{index}", user=self.superuser, support_pack=pack,
                kind="support_pack", support_pack_name=pack.name, credits=pack.credits, amount_twd=100,
                environment="stage", merchant_id="3002607", status=status,
            )
        for status, hours in ((AiCallLog.Status.FAILED, 1), (AiCallLog.Status.FAILED, 25), (AiCallLog.Status.DISCONNECTED, 1)):
            log = AiCallLog.objects.create(purpose=AiCallLog.Purpose.CHAT, status=status)
            AiCallLog.objects.filter(pk=log.pk).update(created_at=now - timedelta(hours=hours))
        Book.objects.bulk_create([Book(owner=self.superuser, title=f"作品 {index}") for index in range(12)])
        with self.assertNumQueries(4):
            dashboard = build_admin_dashboard(admin.site, self.request(), now=now)
        cards = self.cards(dashboard)
        self.assertEqual(cards["books"]["value"], 12)
        for key in ("payments_review", "ai_failures"):
            self.assertEqual(cards[key]["value"], 1)
            self.assertEqual(cards[key]["tone"], "warning")
        ai_query = parse_qs(urlsplit(cards["ai_failures"]["url"]).query)
        self.assertEqual(ai_query["status__exact"], ["failed"])
        self.assertEqual(ai_query["created_at__gte"], [(now - timedelta(hours=24)).isoformat()])
        self.assertEqual(ai_query["created_at__lte"], [now.isoformat()])
        self.client.force_login(self.superuser)
        for key in ("payments_review", "ai_failures"):
            with self.subTest(link=key):
                response = self.client.get(cards[key]["url"])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["cl"].result_count, 1)

    def test_navigation_is_ordered_and_keeps_all_registered_models(self):
        app_list = admin.site.get_app_list(self.request())
        # shop 只剩 migration 骨架，沒有註冊任何後台模型，也就不出現在導覽。
        self.assertEqual([app["app_label"] for app in app_list], [
            "advertising",
            "payments", "finops", "accounts", "books", "chat", "core", "audit", "auth", "admin",
        ])
        accounts = next(app for app in app_list if app["app_label"] == "accounts")
        self.assertEqual([item["object_name"] for item in accounts["models"]], [
            "User", "CreditTransaction", "CreditReservation", "SupportPack", "SupportPackPurchase", "InviteCode", "InviteRedemption",
            "RecoveryRequest",
        ])
        books = next(app for app in app_list if app["app_label"] == "books")
        self.assertEqual(books["models"][0]["object_name"], "Book")
        self.assertEqual(
            {item["model"] for app in app_list for item in app["models"]},
            set(admin.site._registry),
        )

    def test_summary_is_only_attached_to_index_and_index_does_not_create_settings(self):
        SiteConfiguration.objects.all().delete()
        with patch("core.admin_site.build_admin_dashboard", return_value={"sentinel": True}) as summary:
            context = admin.site.each_context(self.request())
            self.assertNotIn("admin_dashboard", context)
            summary.assert_not_called()
            response = admin.site.index(self.request(), extra_context={"custom": "kept"})
        self.assertEqual(response.context_data["admin_dashboard"], {"sentinel": True})
        self.assertEqual(response.context_data["custom"], "kept")
        self.assertFalse(SiteConfiguration.objects.exists())
