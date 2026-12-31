"""第一層生成調整：單章 8,000 字、token 上限，以及仍為舊預設的 18 禁提示詞。"""
import importlib
from types import SimpleNamespace

from django.apps import apps as django_apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from core import prompt_defaults
from core.models import SiteConfiguration, SystemPrompt

MIGRATION = importlib.import_module("core.migrations.0087_adult_generation_layer1")


class AdultGenerationLayer1Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_migrated_defaults_are_eight_thousand_chars_and_higher_token_cap(self):
        config = SiteConfiguration.get()
        self.assertEqual(config.default_chapter_chars, 8000)
        self.assertEqual(config.llm_max_tokens, 16384)
        row = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_EXPAND_ADULT)
        self.assertEqual(row.text, prompt_defaults.EXPAND_ADULT_TEXT)
        self.assertEqual(
            SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT).text,
            prompt_defaults.GENERATE_ADULT_TEXT,
        )

    def test_migration_rewrites_only_the_old_default_prompts(self):
        editor = SimpleNamespace(connection=connection)
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_GENERATE_ADULT).update(
            text=MIGRATION.OLD_GENERATE_ADULT,
        )
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER).update(
            text="營運端改過的結尾提醒",
        )
        SystemPrompt.objects.filter(key=prompt_defaults.PROMPT_FILL_ADULT).update(
            text=MIGRATION.OLD_FILL_ADULT,
        )
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_EXPAND_ADULT).delete()
        SiteConfiguration.objects.update_or_create(
            pk=1, defaults={"default_chapter_chars": 2000, "llm_max_tokens": 8192},
        )

        MIGRATION.apply_layer1(django_apps, editor)

        self.assertEqual(
            SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT).text,
            prompt_defaults.GENERATE_ADULT_TEXT,
        )
        self.assertEqual(
            SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER).text,
            "營運端改過的結尾提醒",
        )
        self.assertEqual(
            SystemPrompt.objects.get(key=prompt_defaults.PROMPT_FILL_ADULT).text,
            prompt_defaults.FILL_ADULT_TEXT,
        )
        self.assertEqual(
            SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_EXPAND_ADULT).text,
            prompt_defaults.EXPAND_ADULT_TEXT,
        )
        config = SiteConfiguration.objects.get(pk=1)
        self.assertEqual((config.default_chapter_chars, config.llm_max_tokens), (8000, 16384))
