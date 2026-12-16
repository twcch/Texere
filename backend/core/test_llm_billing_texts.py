"""LLM 計費文案升級保留管理員自訂內容。"""
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from .billing_defaults import BILLING_SITE_TEXTS
from .defaults import DEFAULT_SITE_TEXTS
from .models import SiteText


class LlmBillingTextTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.migration = import_module("core.migrations.0056_llm_billing_texts")

    def seed(self):
        self.migration.seed_texts(apps, SimpleNamespace(connection=connection))

    def test_frozen_migration_and_runtime_defaults_have_the_same_billing_copy(self):
        self.assertEqual(self.migration.TEXTS, BILLING_SITE_TEXTS)
        for key, values in BILLING_SITE_TEXTS.items():
            self.assertEqual(DEFAULT_SITE_TEXTS[key], values)
            self.assertTrue(SiteText.objects.filter(key=key).exists(), key)

    def test_only_unchanged_old_copy_is_updated_and_custom_descriptions_survive(self):
        for key, (description, text) in self.migration.OLD_TEXTS.items():
            SiteText.objects.filter(key=key).update(description=description, text=text)
        key = "studio.character_ai_notes_hint"
        SiteText.objects.filter(key=key).update(description="管理員自訂位置說明")
        self.seed()
        for key in self.migration.OLD_TEXTS:
            self.assertEqual(SiteText.objects.get(key=key).text, BILLING_SITE_TEXTS[key][1])
        self.assertEqual(SiteText.objects.get(key="studio.character_ai_notes_hint").description, "管理員自訂位置說明")

    def test_custom_text_including_blank_text_is_preserved_and_seed_is_idempotent(self):
        SiteText.objects.filter(key="studio.character_ai_notes_warning").update(text="管理員的提醒", description="自訂說明")
        SiteText.objects.filter(key="studio.generation_costs").update(text="", description="刻意留白")
        before = list(SiteText.objects.order_by("key").values_list("key", "description", "text"))
        self.seed()
        self.seed()
        self.assertEqual(list(SiteText.objects.order_by("key").values_list("key", "description", "text")), before)
