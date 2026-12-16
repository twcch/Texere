"""後台不載入前台設定；分區、popup 與公開頁面的上下文保持各自的責任。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from . import context_processors
from .models import SiteConfiguration


class AdminContextTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_superuser("admin-context", birth_date="1990-01-01", password="pw")
        SiteConfiguration.objects.all().delete()

    def test_admin_login_and_index_never_initialize_frontend_configuration(self):
        with patch.object(SiteConfiguration, "get", side_effect=AssertionError("前台設定不應被讀取")):
            response = self.client.get(reverse("admin:login"))
            self.assertEqual(response.status_code, 200)
            self.client.force_login(self.user)
            response = self.client.get(reverse("admin:index"))
            self.assertEqual(response.status_code, 200)
        self.assertFalse(SiteConfiguration.objects.exists())

    def test_public_pages_keep_nonsecret_site_and_chat_context(self):
        config = SiteConfiguration.get()
        config.chat_enabled = True
        config.openrouter_api_key = "private-test-key"
        config.save()
        request = RequestFactory().get(reverse("books:home"))
        request.resolver_match = resolve(request.path)
        request.user = self.user
        site = context_processors.site(request)
        self.assertEqual(site["site_config"]["site_name"], config.site_name)
        self.assertNotIn("openrouter_api_key", site["site_config"])
        self.assertIn("chat_texts", context_processors.chat(request))

    def test_app_index_keeps_its_own_context_without_the_index_summary(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:app_list", args=["books"]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "admin/app_index.html")
        self.assertContains(response, reverse("admin:books_book_changelist"))
        self.assertNotContains(response, 'id="operations-summary"')

    def test_index_uses_native_admin_look_with_a_summary_table(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="operations-summary"')
        self.assertContains(response, reverse("admin:books_book_changelist"))
        self.assertContains(response, 'id="recent-actions-module"')  # Django 原生的近期操作欄
        self.assertContains(response, "admin/css/base.css")
        for themed in ("admin-theme.css", "admin-ui.js", 'class="tx-'):
            self.assertNotContains(response, themed)

    def test_popup_keeps_its_contract_without_global_navigation(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:books_genre_add"), {"_popup": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="_popup"')
        self.assertNotContains(response, 'id="header"')
