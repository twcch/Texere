"""編輯體驗文案：保留文案與凍結副本一致，退役清理後重跑不覆寫自訂文字。"""
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from .defaults import DEFAULT_SITE_TEXTS
from .editing_defaults import EDITING_UX_SITE_TEXTS
from .models import SiteText


class EditingTextMigrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.migration = import_module("core.migrations.0065_editing_ux_texts")

    def seed(self):
        editor = SimpleNamespace(connection=connection)
        self.migration.seed(apps, editor)
        # 舊 seed 必須維持歷史內容，後續退役 migration 才移除已停用的文案。
        for name in ("0075_remove_community_achievement_texts", "0080_remove_book_review_texts", "0081_remove_ranking_texts"):
            import_module("core.migrations." + name).remove_texts(apps, editor)
        import_module("core.migrations.0082_remove_coins_and_insights").update_texts(apps, editor)

    def test_migration_copy_matches_the_runtime_block(self):
        retired = self.migration.TEXTS.keys() - EDITING_UX_SITE_TEXTS.keys()
        self.assertEqual(retired, {
            "community.error_page_title", "review.conflict_current", "review.conflict_resubmit", "review.rating_placeholder",
            "editing.request_key_renewed", "editing.conflict_existing_link", "shop.quantity_pending",
        })
        self.assertEqual(
            {key: value for key, value in self.migration.TEXTS.items() if key not in retired},
            EDITING_UX_SITE_TEXTS,
        )
        for key in EDITING_UX_SITE_TEXTS:
            self.assertEqual(DEFAULT_SITE_TEXTS[key], EDITING_UX_SITE_TEXTS[key])
            self.assertTrue(SiteText.objects.filter(key=key).exists(), key)
        for key in retired:
            self.assertNotIn(key, DEFAULT_SITE_TEXTS)
            self.assertFalse(SiteText.objects.filter(key=key).exists(), key)

    def test_rewritten_defaults_match_the_runtime_catalog(self):
        for key, (old, new) in self.migration.UPDATES.items():
            self.assertNotEqual(old, new, key)
            self.assertEqual(DEFAULT_SITE_TEXTS[key][1], new, key)

    def test_seed_is_idempotent_and_keeps_custom_copy(self):
        key = next(iter(EDITING_UX_SITE_TEXTS))
        SiteText.objects.filter(key=key).update(text="管理員自訂", description="自訂說明")
        # 0082 只改寫仍是舊預設的文案、只補缺少的新鍵；重跑時後台改過的文字與說明都不動。
        for retouched in ("footer.col_wallet", "plans.claim_free"):
            self.assertEqual(SiteText.objects.filter(key=retouched).update(text="管理員改過的文案", description="自訂說明"), 1)
        before = list(SiteText.objects.order_by("key").values_list("key", "description", "text"))
        self.seed()
        self.seed()
        self.assertEqual(list(SiteText.objects.order_by("key").values_list("key", "description", "text")), before)

    def test_only_rows_still_on_the_old_default_are_rewritten(self):
        for key, (old, new) in self.migration.UPDATES.items():
            SiteText.objects.filter(key=key).update(text=old)
            self.seed()
            self.assertEqual(SiteText.objects.get(key=key).text, new)
            SiteText.objects.filter(key=key).update(text="管理員改過的說明")
            self.seed()
            self.assertEqual(SiteText.objects.get(key=key).text, "管理員改過的說明")
