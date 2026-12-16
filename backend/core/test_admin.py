"""全站設定表單仍須保留金鑰遮罩與 Django 權限。"""
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.forms.models import model_to_dict
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User

from .admin import SiteConfigurationForm
from .models import SiteConfiguration


class SiteConfigurationAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="settings-admin", password=None)
        cls.viewer = User.objects.create_user(birth_date="1990-01-01", username="settings-viewer", is_staff=True)
        cls.viewer.user_permissions.add(Permission.objects.get(codename="view_siteconfiguration"))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-secret-key-never-render-1234"
        self.config.save()

    def test_editors_and_viewers_never_receive_the_stored_key_in_html(self):
        url = reverse("admin:core_siteconfiguration_change", args=[self.config.pk])
        for user in (self.root, self.viewer):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, self.config.openrouter_api_key)
                self.assertContains(response, "…1234")
                if user is self.viewer:
                    self.assertNotContains(response, 'name="openrouter_api_key"')

    def test_blank_key_keeps_the_secret_when_other_settings_change(self):
        data = model_to_dict(self.config)
        data.update(openrouter_api_key="", site_name="新站名")
        form = SiteConfigurationForm(data=data, instance=self.config)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.config.refresh_from_db()
        self.assertEqual(self.config.site_name, "新站名")
        self.assertEqual(self.config.openrouter_api_key, "test-secret-key-never-render-1234")

    def test_no_add_permission_short_circuits_the_singleton_query(self):
        request = RequestFactory().get("/admin/")
        request.user = self.viewer
        self.viewer.get_all_permissions()  # 權限查詢不屬於 singleton 是否存在的查詢。
        with patch("core.admin.SiteConfiguration.objects.exists") as exists:
            self.assertFalse(admin.site._registry[SiteConfiguration].has_add_permission(request))
        exists.assert_not_called()

    def test_singleton_still_blocks_a_second_configuration_for_superusers(self):
        request = RequestFactory().get("/admin/")
        request.user = self.root
        self.assertFalse(admin.site._registry[SiteConfiguration].has_add_permission(request))
