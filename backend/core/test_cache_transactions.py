"""共用設定快取在真實交易提交後再次失效；回滾不執行提交回呼。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy

from django.contrib import admin
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper
from django.test import RequestFactory, TransactionTestCase, override_settings

from . import models as core_models
from .models import (
    SITE_CONFIG_CACHE_KEY,
    SITE_TEXT_CACHE_KEY,
    SYSTEM_PROMPT_CACHE_KEY,
    SiteConfiguration,
    SiteText,
    SystemPrompt,
)


class SharedCacheCommitTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def catalogs(self):
        for model, key, read in (
            (SiteText, SITE_TEXT_CACHE_KEY, SiteText.all_texts),
            (SystemPrompt, SYSTEM_PROMPT_CACHE_KEY, SystemPrompt.all_prompts),
        ):
            row = model.objects.create(key="cache.transaction", text="舊文字")
            yield row, key, read

    @contextmanager
    def secondary_database(self):
        """第二條連線用自己的 schema 建立這三張無外鍵的設定表，不改專案的資料庫設定。"""
        alias = schema = "cache_transaction_secondary"
        options = deepcopy(connection.settings_dict)
        options["OPTIONS"] = {**options["OPTIONS"], "options": f"-c search_path={schema}"}
        secondary = DatabaseWrapper(options, alias=alias)
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE SCHEMA {schema}")
        connections[alias] = secondary
        try:
            with secondary.schema_editor() as editor:
                for model in (SiteConfiguration, SiteText, SystemPrompt):
                    editor.create_model(model)
            yield alias
        finally:
            secondary.close()
            del connections[alias]
            with connection.cursor() as cursor:
                cursor.execute(f"DROP SCHEMA {schema} CASCADE")

    def test_configuration_commit_discards_old_values_refilled_before_commit(self):
        config = SiteConfiguration.get()
        old = SiteConfiguration.get()
        with transaction.atomic():
            config.maintenance_mode = True
            config.save(update_fields=["maintenance_mode"])
            self.assertIsNone(cache.get(SITE_CONFIG_CACHE_KEY))
            # 模擬另一請求在提交前讀到舊資料，並重新填入共享快取。
            cache.set(SITE_CONFIG_CACHE_KEY, old)
        self.assertTrue(SiteConfiguration.get().maintenance_mode)

    def test_unchanged_catalog_is_decoded_once_and_shared(self):
        """每一段文案都會讀一次整份目錄；內容沒變時不能重新解開或重新查詢。"""
        for row, _, read in self.catalogs():
            with self.subTest(model=type(row).__name__):
                first = read()
                with self.assertNumQueries(0):
                    self.assertIs(read(), first)
                row.text = "新文字"
                row.save(update_fields=["text"])
                self.assertEqual(read()[row.key], "新文字")
                cache.clear()
                self.assertIsNot(read(), first)

    def test_reader_on_another_connection_drops_old_text_after_commit(self):
        """提交前另一個請求只看得到舊文字；提交後不能繼續沿用它留下的那一份。"""
        def read_elsewhere(read):
            try:
                return read()
            finally:
                connection.close()

        for row, _, read in self.catalogs():
            with self.subTest(model=type(row).__name__), ThreadPoolExecutor(1) as other:
                with transaction.atomic():
                    row.text = "新文字"
                    row.save(update_fields=["text"])
                    self.assertEqual(other.submit(read_elsewhere, read).result()[row.key], "舊文字")
                self.assertEqual(read()[row.key], "新文字")

    def test_change_committed_while_loading_is_not_missed(self):
        """讀到一半時別人剛好提交：手上的舊資料只供這一次使用，下一次要重新載入。"""
        def load_then_lose_race():
            cache.delete(SITE_TEXT_CACHE_KEY)   # 另一個請求提交後的失效，落在查詢與存放之間
            return {"race": "舊文字"}

        stale = core_models._text_snapshot(SITE_TEXT_CACHE_KEY, load_then_lose_race)
        self.assertEqual(stale, {"race": "舊文字"})
        fresh = core_models._text_snapshot(SITE_TEXT_CACHE_KEY, lambda: {"race": "新文字"})
        self.assertEqual(fresh, {"race": "新文字"})

    def test_catalog_save_commit_discards_old_values_refilled_before_commit(self):
        for row, key, read in self.catalogs():
            with self.subTest(model=type(row).__name__):
                old = read()
                with transaction.atomic():
                    row.text = "新文字"
                    row.save(update_fields=["text"])
                    self.assertIsNone(cache.get(key))
                    cache.set(key, old)
                self.assertEqual(read()[row.key], "新文字")

    def test_catalog_delete_commit_discards_deleted_values_refilled_before_commit(self):
        for row, key, read in self.catalogs():
            with self.subTest(model=type(row).__name__):
                old = read()
                with transaction.atomic():
                    row.delete()
                    self.assertIsNone(cache.get(key))
                    cache.set(key, old)
                self.assertNotIn(row.key, read())

    def test_rollback_discards_commit_callbacks_without_clearing_committed_cache(self):
        config = SiteConfiguration.get()
        for row, key, read in [(config, SITE_CONFIG_CACHE_KEY, SiteConfiguration.get), *self.catalogs()]:
            with self.subTest(model=type(row).__name__):
                old = read()
                with self.assertRaisesRegex(RuntimeError, "rollback"), transaction.atomic():
                    if isinstance(row, SiteConfiguration):
                        row.maintenance_mode = True
                    else:
                        row.text = "不能提交的文字"
                    row.save()
                    cache.set(key, old)
                    raise RuntimeError("rollback")
                with transaction.atomic():
                    pass
                self.assertIsNotNone(cache.get(key))
                row.refresh_from_db()
                if isinstance(row, SiteConfiguration):
                    self.assertFalse(row.maintenance_mode)
                else:
                    self.assertEqual(row.text, "舊文字")

    def test_save_callbacks_follow_secondary_commit_while_default_transaction_is_open(self):
        with self.secondary_database() as alias:
            for model, key, values in (
                (SiteConfiguration, SITE_CONFIG_CACHE_KEY, {"site_name": "另一資料庫"}),
                (SiteText, SITE_TEXT_CACHE_KEY, {"key": "secondary", "text": "文字"}),
                (SystemPrompt, SYSTEM_PROMPT_CACHE_KEY, {"key": "secondary", "text": "提示"}),
            ):
                with self.subTest(model=model.__name__), transaction.atomic():
                    with transaction.atomic(using=alias):
                        model.objects.using(alias).create(**values)
                        cache.set(key, "提交前被回填的舊資料")
                    self.assertIsNone(cache.get(key))

    def test_explicit_delete_alias_controls_callback_even_when_instance_came_from_default(self):
        with self.secondary_database() as alias:
            for row, key, _ in self.catalogs():
                model = type(row)
                model.objects.using(alias).create(pk=row.pk, key=row.key, text="另一資料庫")
                pk = row.pk
                with self.subTest(model=model.__name__), transaction.atomic():
                    with transaction.atomic(using=alias):
                        row.delete(using=alias)
                        cache.set(key, "提交前被回填的舊資料")
                    self.assertIsNone(cache.get(key))
                    self.assertTrue(model.objects.filter(pk=pk).exists())
                    self.assertFalse(model.objects.using(alias).filter(pk=pk).exists())

    def test_admin_bulk_delete_invalidates_again_after_commit(self):
        row = SiteText.objects.create(key="cache.bulk-delete", text="即將刪除")
        old = SiteText.all_texts()
        request = RequestFactory().post("/admin/core/sitetext/")
        with transaction.atomic():
            admin.site._registry[SiteText].delete_queryset(request, SiteText.objects.filter(pk=row.pk))
            cache.set(SITE_TEXT_CACHE_KEY, old)
        self.assertNotIn(row.key, SiteText.all_texts())

    def test_admin_bulk_delete_uses_the_write_router_for_its_commit_callback(self):
        row = SiteText.objects.create(key="cache.routed-delete", text="保留的預設資料庫文案")
        request = RequestFactory().post("/admin/core/sitetext/")
        with self.secondary_database() as alias:
            SiteText.objects.using(alias).create(pk=row.pk, key=row.key, text="另一資料庫文案")

            class SecondaryWrites:
                def db_for_write(self, model, **hints):
                    return alias if model is SiteText else None

            with transaction.atomic(), override_settings(DATABASE_ROUTERS=[SecondaryWrites()]):
                with transaction.atomic(using=alias):
                    admin.site._registry[SiteText].delete_queryset(request, SiteText.objects.filter(pk=row.pk))
                    cache.set(SITE_TEXT_CACHE_KEY, "提交前被回填的舊資料")
                self.assertIsNone(cache.get(SITE_TEXT_CACHE_KEY))
                self.assertTrue(SiteText.objects.filter(pk=row.pk).exists())
                self.assertFalse(SiteText.objects.using(alias).filter(pk=row.pk).exists())
