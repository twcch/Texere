"""閱讀流程文案可編輯：保留的鍵與凍結副本一致，退役清理後重跑 seed 仍保留管理員自訂內容。"""
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from .defaults import DEFAULT_SITE_TEXTS, READING_FLOW_SITE_TEXTS
from .models import SiteText


class ReadingFlowTextMigrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.migration = import_module("core.migrations.0051_reading_flow_texts")

    def seed(self):
        editor = SimpleNamespace(connection=connection)
        self.migration.seed_texts(apps, editor)
        # 舊 seed 必須維持歷史內容；付費章節退役後由 0082 刪除作品卡售價文案。
        import_module("core.migrations.0082_remove_coins_and_insights").update_texts(apps, editor)

    def test_migration_and_runtime_catalog_have_the_same_editable_keys(self):
        retired = self.migration.TEXTS.keys() - READING_FLOW_SITE_TEXTS.keys()
        self.assertEqual(retired, {"catalog.chapter_price"})
        self.assertEqual(
            {key: value for key, value in self.migration.TEXTS.items() if key not in retired},
            READING_FLOW_SITE_TEXTS,
        )
        for key in READING_FLOW_SITE_TEXTS:
            self.assertEqual(DEFAULT_SITE_TEXTS[key], READING_FLOW_SITE_TEXTS[key])
            self.assertTrue(SiteText.objects.filter(key=key).exists(), key)
        for key in retired:
            self.assertNotIn(key, DEFAULT_SITE_TEXTS)
            self.assertFalse(SiteText.objects.filter(key=key).exists(), key)

    def test_seed_is_idempotent_and_preserves_custom_text_and_description(self):
        row = SiteText.objects.get(key="reader.settings_title")
        row.text, row.description = "管理員的閱讀偏好標題", "自訂說明"
        row.save()
        before = list(SiteText.objects.order_by("key").values_list("key", "description", "text"))
        self.seed()
        self.seed()
        self.assertEqual(list(SiteText.objects.order_by("key").values_list("key", "description", "text")), before)
