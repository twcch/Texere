"""「贊助方案／贊助禮包」改稱「購買 credit／credit 禮包」的文案契約。

0040 只改仍停在舊預設值的列、位置說明一律更新、可以倒退；內建預設與最後文案升級快照必須一致，
否則新資料庫（走 defaults）與升級的資料庫（走 migration）會顯示不同的字。
"""
import importlib
from types import SimpleNamespace

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from .defaults import DEFAULT_SITE_TEXTS, LEGACY_SITE_TEXT_KEYS
from .models import SiteText
from .texts import site_text

migration = importlib.import_module("core.migrations.0040_credit_pack_copy")
billing_migration = importlib.import_module("core.migrations.0056_llm_billing_texts")
# 0084 刪掉的鍵已不在預設值與資料庫裡，不再有兩邊要對齊的字。
REMOVED_LATER = frozenset(importlib.import_module("core.migrations.0084_remove_unused_texts").REMOVED_KEYS)
RENAMES = {key: row for key, row in migration.RENAMES.items() if key not in REMOVED_LATER}
DESCRIPTION_ONLY = {key: row for key, row in migration.DESCRIPTION_ONLY.items() if key not in REMOVED_LATER}
# RunPython 只用到 schema_editor.connection.alias
SCHEMA_EDITOR = SimpleNamespace(connection=connection)


class CreditPackCopyMigrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_migration_snapshots_match_runtime_defaults_after_later_billing_copy(self):
        for key, (_old_description, description, _old, new) in RENAMES.items():
            expected = billing_migration.TEXTS.get(key, (description, new))
            self.assertEqual(DEFAULT_SITE_TEXTS[key], expected, key)
        for key, (_old_description, description) in DESCRIPTION_ONLY.items():
            expected_description = billing_migration.TEXTS.get(key, (description, ""))[0]
            self.assertEqual(DEFAULT_SITE_TEXTS[key][0], expected_description, key)

    def test_rows_still_at_old_default_are_renamed_and_custom_text_is_kept(self):
        # 測試資料庫已套用 0040；把兩列退回升級前的樣子，一列沿用舊預設、一列是營運端自己改的字。
        SiteText.objects.filter(key="nav.plans").update(text="贊助方案", description="導覽列：贊助方案")
        SiteText.objects.filter(key="plans.kicker").update(
            text="營運端自己改的小標", description="贊助禮包頁：頂部小標",
        )
        site_text("nav.plans")  # 先讀進快取，確認 migration 會讓它失效

        migration.rename_copy(apps, SCHEMA_EDITOR)

        nav = SiteText.objects.get(key="nav.plans")
        self.assertEqual((nav.text, nav.description), ("購買 credit", "導覽列：購買 credit"))
        kicker = SiteText.objects.get(key="plans.kicker")
        self.assertEqual(
            (kicker.text, kicker.description), ("營運端自己改的小標", "credit 禮包頁：頂部小標"),
        )
        self.assertEqual(site_text("nav.plans"), "購買 credit")

    def test_rename_is_idempotent_and_reversible(self):
        migration.rename_copy(apps, SCHEMA_EDITOR)
        renamed = dict(SiteText.objects.values_list("key", "text"))
        migration.rename_copy(apps, SCHEMA_EDITOR)
        self.assertEqual(dict(SiteText.objects.values_list("key", "text")), renamed)

        migration.restore_copy(apps, SCHEMA_EDITOR)
        for key, (old_description, _description, old, _new) in RENAMES.items():
            row = SiteText.objects.get(key=key)
            self.assertEqual((row.text, row.description), (old, old_description), key)
        for key, (old_description, _description) in DESCRIPTION_ONLY.items():
            self.assertEqual(SiteText.objects.get(key=key).description, old_description, key)
        self.assertEqual(site_text("nav.plans"), "贊助方案")

        migration.rename_copy(apps, SCHEMA_EDITOR)
        self.assertEqual(dict(SiteText.objects.values_list("key", "text")), renamed)

    def test_only_known_keys_still_say_sponsorship(self):
        """按鈕與說明不再出現「贊助」；沿用舊稱的只剩現金購買 credit 禮包時送往綠界的品名、
        交易描述與付款入帳的 credit 流水。改掉這些舊稱時要一起縮減這份清單。"""
        stale = sorted(
            key for key, (_description, text) in DEFAULT_SITE_TEXTS.items()
            if "贊助" in text and key not in LEGACY_SITE_TEXT_KEYS
        )
        self.assertEqual(stale, ["payment.item_name", "payment.trade_desc", "tx.payment_purchase"])
