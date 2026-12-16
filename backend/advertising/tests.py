"""廣告設定、發布者一致性、固定版位與實際後台權限；不請求 Google。"""
import importlib
from types import SimpleNamespace
from unittest.mock import Mock

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase
from django.urls import reverse

from accounts.models import User

from .forms import AdPlacementForm, AdSenseConfigurationForm
from .models import AdPlacement, AdSenseConfiguration

PUBLISHER = "ca-pub-1234567890123456"
OTHER_PUBLISHER = "ca-pub-9876543210987654"


def site_code(publisher=PUBLISHER):
    return f'<meta name="google-adsense-account" content="{publisher}">'


def unit_code(publisher=PUBLISHER, slot="1234567890"):
    return f'''<ins class="adsbygoogle" style="display:block"
        data-ad-client="{publisher}" data-ad-slot="{slot}"
        data-ad-format="auto" data-full-width-responsive="true"></ins>
        <script>(adsbygoogle = window.adsbygoogle || []).push({{}});</script>'''


class AdvertisingModelTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def configure(self, **changes):
        config = AdSenseConfiguration.get()
        config.site_code = site_code()
        for key, value in changes.items():
            setattr(config, key, value)
        config.save()
        return config

    def test_current_schema_has_seven_empty_disabled_placements_and_disabled_singleton(self):
        config = AdSenseConfiguration.get()
        self.assertEqual(config.pk, 1)
        self.assertFalse(config.enabled)
        self.assertEqual((config.site_code, config.publisher_id), ("", ""))
        self.assertEqual(set(AdPlacement.objects.values_list("slot", flat=True)), set(AdPlacement.Slot.values))
        self.assertEqual(AdPlacement.objects.count(), 7)
        for placement in AdPlacement.objects.all():
            self.assertEqual(placement.name, placement.get_slot_display())
            self.assertFalse(placement.enabled)
            self.assertEqual(placement.code, "")
            self.assertTrue(placement.show_desktop and placement.show_mobile)

    def test_get_has_no_creation_or_persistent_cache_and_switches_are_immediate(self):
        AdSenseConfiguration.objects.all().delete()
        self.assertIsNone(AdSenseConfiguration.get())
        self.assertFalse(AdSenseConfiguration.objects.exists())
        config = AdSenseConfiguration.objects.create(site_code=site_code())
        self.assertFalse(AdSenseConfiguration.get().enabled)
        config.enabled = True
        config.save(update_fields=["enabled"])
        self.assertTrue(AdSenseConfiguration.get().enabled)
        config.enabled = False
        config.save(update_fields=["enabled"])
        self.assertFalse(AdSenseConfiguration.get().enabled)

    def test_site_code_derives_publisher_and_enabling_does_not_require_an_ad_unit(self):
        config = self.configure(enabled=True)
        self.assertEqual(config.publisher_id, PUBLISHER)
        self.assertFalse(AdPlacement.objects.exclude(code="").exists())
        config.publisher_id = OTHER_PUBLISHER
        config.save()
        self.assertEqual(AdSenseConfiguration.get().publisher_id, PUBLISHER)
        self.assertFalse(AdSenseConfiguration._meta.get_field("publisher_id").editable)
        invalid = AdSenseConfigurationForm({"enabled": "on", "site_code": ""}, instance=config)
        self.assertFalse(invalid.is_valid())
        self.assertIn("site_code", invalid.errors)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AdSenseConfiguration.objects.bulk_create([AdSenseConfiguration(pk=2)])

    def test_disabled_empty_codes_are_allowed_but_unknown_codes_are_not_silently_stored(self):
        config = AdSenseConfiguration.get()
        config.full_clean()
        placement = AdPlacement.objects.first()
        placement.full_clean()
        for form in (
            AdSenseConfigurationForm({"site_code": '<script>alert("unsafe")</script>'}, instance=config),
            AdPlacementForm({"name": "錯誤代碼", "show_desktop": "on", "code": '<img src="x" onerror="alert(1)">'}, instance=placement),
        ):
            self.assertFalse(form.is_valid())
        self.assertEqual(AdSenseConfiguration.get().site_code, "")
        placement.refresh_from_db()
        self.assertEqual(placement.code, "")

    def test_placement_requires_site_publisher_and_matching_client_even_when_disabled(self):
        placement = AdPlacement.objects.first()
        placement.code = unit_code()
        with self.assertRaises(ValidationError) as caught:
            placement.full_clean()
        self.assertIn("code", caught.exception.message_dict)
        self.configure()
        placement.full_clean()
        placement.code = unit_code(OTHER_PUBLISHER)
        with self.assertRaises(ValidationError) as caught:
            placement.save()
        self.assertIn("code", caught.exception.message_dict)
        placement.refresh_from_db()
        self.assertEqual(placement.code, "")

    def test_global_publisher_change_checks_configured_disabled_units_and_keeps_saved_values(self):
        config = self.configure()
        placement = AdPlacement.objects.first()
        placement.code = unit_code()
        placement.save()
        self.assertFalse(placement.enabled)
        form = AdSenseConfigurationForm({"site_code": site_code(OTHER_PUBLISHER)}, instance=config)
        self.assertFalse(form.is_valid())
        self.assertIn(placement.name, form.errors["site_code"][0])
        config.refresh_from_db()
        self.assertEqual(config.publisher_id, PUBLISHER)
        placement.code = ""
        placement.save()
        config.site_code = site_code(OTHER_PUBLISHER)
        config.save(update_fields=["site_code"])
        self.assertEqual(AdSenseConfiguration.get().publisher_id, OTHER_PUBLISHER)

    def test_partial_saves_validate_persisted_code_and_keep_extracted_publisher_consistent(self):
        config = self.configure()
        config.site_code = site_code(OTHER_PUBLISHER)
        config.enabled = True
        config.save(update_fields=["enabled"])
        config.refresh_from_db()
        self.assertEqual(config.site_code, site_code())
        self.assertEqual(config.publisher_id, PUBLISHER)
        config.enabled, config.site_code = False, ""
        with self.assertRaises(ValidationError):
            config.save(update_fields=["site_code"])
        config.refresh_from_db()
        self.assertTrue(config.enabled)
        self.assertEqual(config.publisher_id, PUBLISHER)
        placement = AdPlacement.objects.first()
        placement.code = unit_code()
        placement.save()
        placement.code, placement.enabled = "", True
        placement.save(update_fields=["enabled"])
        placement.refresh_from_db()
        self.assertTrue(placement.enabled)
        self.assertEqual(placement.code, unit_code())

    def test_enabling_requires_valid_unit_and_a_visible_device(self):
        self.configure()
        placement = AdPlacement.objects.first()
        placement.enabled = True
        with self.assertRaises(ValidationError) as caught:
            placement.full_clean()
        self.assertIn("code", caught.exception.message_dict)
        placement.code = unit_code()
        placement.show_mobile = placement.show_desktop = False
        with self.assertRaises(ValidationError) as caught:
            placement.full_clean()
        self.assertIn("show_desktop", caught.exception.message_dict)
        placement.show_mobile = True
        placement.save()
        self.assertTrue(AdPlacement.objects.get(pk=placement.pk).enabled)

    def test_slot_is_fixed_and_only_known_identifiers_are_accepted(self):
        placement = AdPlacement.objects.first()
        original = placement.slot
        placement.slot = AdPlacement.Slot.READER_END
        with self.assertRaises(ValidationError):
            placement.full_clean()
        placement.slot = "custom-slot"
        with self.assertRaises(ValidationError):
            placement.full_clean()
        placement.refresh_from_db()
        self.assertEqual(placement.slot, original)

    def test_seed_is_idempotent_preserves_custom_settings_and_uses_database_alias(self):
        config = self.configure(enabled=True)
        placement = AdPlacement.objects.first()
        placement.name, placement.code, placement.enabled = "自訂版位名稱", unit_code(), True
        placement.save()
        seed = importlib.import_module("advertising.migrations.0002_initial_placements").seed
        historical_apps = MigrationExecutor(connection).loader.project_state([
            ("advertising", "0002_initial_placements"),
        ]).apps
        seed(historical_apps, SimpleNamespace(connection=SimpleNamespace(alias="default")))
        seed(historical_apps, SimpleNamespace(connection=SimpleNamespace(alias="default")))
        self.assertEqual(AdPlacement.objects.count(), 10)
        placement.refresh_from_db()
        config.refresh_from_db()
        self.assertEqual(placement.name, "自訂版位名稱")
        self.assertTrue(placement.enabled and config.enabled)
        self.assertEqual(placement.code, unit_code())
        config_model, placement_model = Mock(), Mock()
        registry = Mock()
        registry.get_model.side_effect = [config_model, placement_model]
        seed(registry, SimpleNamespace(connection=SimpleNamespace(alias="seed-alias")))
        config_model.objects.using.assert_called_once_with("seed-alias")
        self.assertEqual(placement_model.objects.using.call_count, 10)
        for call in placement_model.objects.using.call_args_list:
            self.assertEqual(call.args, ("seed-alias",))


class AdvertisingAdminTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.staff = User.objects.create_user("ad-staff", birth_date="1990-01-01", is_staff=True)
        self.client.force_login(self.staff)
        self.placement = AdPlacement.objects.first()
        self.config = AdSenseConfiguration.get()

    def permissions(self, *names):
        self.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="advertising", codename__in=names))

    def payload(self, **changes):
        return {"name": "後台測試版位", "show_desktop": "on", "show_mobile": "on", "code": unit_code(), "_save": "儲存", **changes}

    def configure(self):
        self.config.site_code = site_code()
        self.config.save()

    def test_staff_permissions_are_required_for_read_change_and_forged_actions(self):
        url = reverse("admin:advertising_adplacement_change", args=[self.placement.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.permissions("view_adplacement")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, self.payload()).status_code, 403)
        self.configure()
        self.placement.code, self.placement.enabled = unit_code(), True
        self.placement.save()
        self.client.post(reverse("admin:advertising_adplacement_changelist"), {
            "action": "disable_selected", "_selected_action": [self.placement.pk],
        })
        self.placement.refresh_from_db()
        self.assertTrue(self.placement.enabled)
        self.assertEqual(self.client.post(reverse("admin:advertising_adsenseconfiguration_change", args=[1]), {
            "enabled": "on", "site_code": site_code(), "_save": "儲存",
        }).status_code, 403)

    def test_admin_saves_official_code_and_ignores_forged_slot_or_publisher_id(self):
        self.configure()
        self.permissions("view_adplacement", "change_adplacement", "change_adsenseconfiguration")
        original_slot = self.placement.slot
        response = self.client.post(reverse("admin:advertising_adplacement_change", args=[self.placement.pk]), self.payload(
            enabled="on", slot=AdPlacement.Slot.READER_END,
        ))
        self.assertEqual(response.status_code, 302)
        self.placement.refresh_from_db()
        self.assertEqual(self.placement.slot, original_slot)
        self.assertTrue(self.placement.enabled)
        self.assertEqual(self.placement.code, unit_code())
        response = self.client.post(reverse("admin:advertising_adsenseconfiguration_change", args=[1]), {
            "enabled": "on", "site_code": site_code(), "publisher_id": OTHER_PUBLISHER, "_save": "儲存",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(AdSenseConfiguration.get().publisher_id, PUBLISHER)
        self.assertEqual(LogEntry.objects.filter(user=self.staff).count(), 2)

    def test_admin_rejects_unknown_scripts_and_publisher_mismatch_with_bound_code(self):
        self.configure()
        self.permissions("change_adplacement")
        url = reverse("admin:advertising_adplacement_change", args=[self.placement.pk])
        unsafe = '<script>alert("x")</script>'
        for code in (unsafe, unit_code(OTHER_PUBLISHER)):
            response = self.client.post(url, self.payload(code=code, enabled="on"))
            self.assertEqual(response.status_code, 200)
            self.assertIn("code", response.context["adminform"].form.errors)
            self.assertEqual(response.context["adminform"].form["code"].value(), code)
            self.assertNotContains(response, unsafe)
        self.placement.refresh_from_db()
        self.assertEqual(self.placement.code, "")
        self.assertFalse(self.placement.enabled)

    def test_admin_cannot_add_delete_or_bulk_enable_and_can_bulk_disable_with_change_permission(self):
        self.configure()
        self.permissions("view_adplacement", "change_adplacement", "add_adplacement", "delete_adplacement",
                         "add_adsenseconfiguration", "delete_adsenseconfiguration", "view_adsenseconfiguration")
        for model_name, pk in (("adplacement", self.placement.pk), ("adsenseconfiguration", 1)):
            self.assertEqual(self.client.get(reverse(f"admin:advertising_{model_name}_add")).status_code, 403)
            self.assertEqual(self.client.post(reverse(f"admin:advertising_{model_name}_delete", args=[pk]), {"post": "yes"}).status_code, 403)
        self.placement.code, self.placement.enabled = unit_code(), True
        self.placement.save()
        changelist = reverse("admin:advertising_adplacement_changelist")
        response = self.client.get(changelist)
        self.assertNotContains(response, 'value="delete_selected"')
        self.assertNotContains(response, 'value="enable_selected"')
        self.assertContains(response, 'value="disable_selected"')
        response = self.client.post(changelist, {"action": "disable_selected", "_selected_action": [self.placement.pk]})
        self.assertEqual(response.status_code, 302)
        self.placement.refresh_from_db()
        self.assertFalse(self.placement.enabled)
        self.assertEqual(self.placement.code, unit_code())

    def test_readonly_summary_and_preview_links_never_execute_original_ad_code(self):
        self.configure()
        self.permissions("view_adplacement", "change_adplacement", "view_adsenseconfiguration")
        self.placement.code = unit_code()
        self.placement.save()
        response = self.client.get(reverse("admin:advertising_adplacement_change", args=[self.placement.pk]))
        self.assertContains(response, PUBLISHER)
        self.assertContains(response, "1234567890")
        self.assertContains(response, "不執行預覽")
        self.assertNotContains(response, '<ins class="adsbygoogle"')
        self.assertNotContains(response, "<script>(adsbygoogle")
        for url in (reverse("books:home"), reverse("books:shelf")):
            self.assertContains(response, f'href="{url}?ad_preview=1"')
        self.assertContains(response, "不送出真實 Google 廣告請求")
        self.assertNotContains(response, "<iframe")
