"""文案登錄、資料同步與後台修改到前台輸出的契約。"""
import ast
import json
import re
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.template import Context, Template
from django.template.base import Lexer, TokenType
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from accounts.form_copy import ERROR_TEXT_KEYS, FIELD_ERROR_TEXT_KEYS
from audit.models import AiCallLog
from books import services as llm
from books.models import Book, Chapter, LlmModel
from chat.models import Conversation

from .context_processors import CHAT_TEXT_KEYS
from .defaults import DEFAULT_SITE_TEXTS, LEGACY_SITE_TEXT_KEYS
from .models import SiteConfiguration, SiteText
from .testing import keep_database_connection
from .texts import site_text
from .views import ERROR_PAGE_KEYS, page_not_found, server_error


class SiteTextRenderTests(SimpleTestCase):
    def test_one_snapshot_per_render_preserves_format_and_autoescape(self):
        template = Template('{% load sitetext %}{% for i in ids %}{% t key number=i %}{% endfor %}')
        context = Context({"ids": [1, 2], "key": "example"})
        with patch.object(SiteText, "all_texts", side_effect=[{"example": "<{number}>"}, {"example": "{number}!"}]) as load:
            self.assertEqual(template.render(context), "&lt;1&gt;&lt;2&gt;")
            self.assertEqual(template.render(context), "1!2!")
        self.assertEqual(load.call_count, 2)

    def test_request_shares_snapshot_across_renders_but_never_across_users(self):
        template = Template('{% load sitetext %}{% t key %}')
        factory = RequestFactory()
        with patch.object(SiteText, "all_texts", side_effect=[{"example": "舊"}, {"example": "新"}]) as load:
            for expected in ("舊", "新"):
                request = factory.get("/")
                for _ in range(2):
                    context = Context({"key": "example"})
                    context.request = request
                    self.assertEqual(template.render(context), expected)
        self.assertEqual(load.call_count, 2)


class SiteTextReferenceTests(SimpleTestCase):
    def test_every_key_has_exactly_one_source(self):
        """分檔的預設文案最後合併成一份；同一個鍵寫在兩處時，改到被蓋掉的那份不會有任何效果。"""
        sources = {}
        for path in sorted((settings.BASE_DIR / "core").glob("*defaults.py")):
            for node in ast.parse(path.read_text(), filename=str(path)).body:
                value = getattr(node, "value", None)
                # 「變數 = {...}」與「變數.update({...})」兩種登錄方式。
                for table in value.args if isinstance(value, ast.Call) else [value]:
                    if isinstance(table, ast.Dict):
                        for key in table.keys:
                            if isinstance(key, ast.Constant):
                                sources.setdefault(key.value, []).append(f"{path.name}:{key.lineno}")
        self.assertEqual(DEFAULT_SITE_TEXTS.keys() - sources.keys(), set())
        self.assertEqual({key: places for key, places in sources.items() if len(places) > 1}, {})

    def test_runtime_literal_keys_are_registered(self):
        """掃描呼叫位置，不把測試、舊 migration 或動態字串誤當完整使用清單。"""
        references = []
        for path in (settings.FRONTEND_DIR / "templates").rglob("*.html"):
            for token in Lexer(path.read_text()).tokenize():
                if token.token_type != TokenType.BLOCK:
                    continue
                parts = token.split_contents()
                if parts and parts[0] == "t" and len(parts) > 1:
                    value = parts[1]
                    if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
                        references.append((value[1:-1], f"{path.name}:{token.lineno}"))
                # 共用模板由 include/with 傳入的文案鍵，最終走 {% t label_key %}。
                for part in parts:
                    name, separator, value = part.partition("=")
                    if separator and name.endswith("_key"):
                        if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
                            references.append((value[1:-1], f"{path.name}:{token.lineno}"))

        for path in settings.BASE_DIR.rglob("*.py"):
            if "migrations" in path.parts or path.name.startswith("test"):
                continue
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
                if not isinstance(node, ast.Call):
                    continue
                candidates = [keyword.value for keyword in node.keywords if keyword.arg == "text_key"]
                if isinstance(node.func, ast.Name) and node.func.id == "site_text" and node.args:
                    candidates.append(node.args[0])
                # 條件式兩端仍是固定鍵；f-string 等真正動態鍵不假裝可靜態推斷。
                while candidates:
                    value = candidates.pop()
                    if isinstance(value, ast.IfExp):
                        candidates.extend((value.body, value.orelse))
                    elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                        references.append((value.value, f"{path.name}:{node.lineno}"))

        references.extend((key, "CHAT_TEXT_KEYS") for key in CHAT_TEXT_KEYS.values())
        references.extend((key, "ERROR_TEXT_KEYS") for key in ERROR_TEXT_KEYS.values())
        references.extend((key, "FIELD_ERROR_TEXT_KEYS") for key in FIELD_ERROR_TEXT_KEYS.values())
        references.extend(
            (key, "ERROR_PAGE_KEYS") for keys in ERROR_PAGE_KEYS.values() for key in keys
        )
        self.assertTrue(references, "找不到文案來源，請確認 frontend/backend 路徑。")
        missing = sorted(f"{key} ({source})" for key, source in references if key not in DEFAULT_SITE_TEXTS)
        self.assertEqual(missing, [], "未登錄的文案引用：\n" + "\n".join(missing))
        self.assertTrue(LEGACY_SITE_TEXT_KEYS <= DEFAULT_SITE_TEXTS.keys())
        restored = sorted(f"{key} ({source})" for key, source in references if key in LEGACY_SITE_TEXT_KEYS)
        self.assertEqual(restored, [], "已接回畫面的文案須移出歷史鍵清單：\n" + "\n".join(restored))

    # 以變數組成的鍵：(前綴, 後綴)；中段須是程式裡的字串常值（欄位名、狀態、錯誤碼…）。
    DYNAMIC_KEY_SHAPES = (
        ("account.", ""), ("auth.invite_", ""), ("cover.art_", ""),
        ("email.security_subject_", ""), ("email.security_body_", ""),
        ("ideas.", ""), ("inbox.", ""), ("media.error_", ""), ("payment.status_", ""),
        ("recap.error_", ""), ("sample.error_", ""), ("settings.field_", ""), ("settings.scope_", ""),
        ("support.", ""), ("tx.", "_suggest"), ("studio.", "_suggest_note"),
    )

    def test_registered_keys_are_still_read_somewhere(self):
        """反向核對：登錄了卻沒有頁面、表單或程式讀取的鍵，後台不該列為「目前使用」。"""
        sources, literals = [], set()
        for path in (settings.FRONTEND_DIR / "templates").rglob("*.html"):
            sources.append(path.read_text())
        for path in settings.BASE_DIR.rglob("*.py"):
            if "migrations" in path.parts or path.name.startswith("test") or path.name.endswith("defaults.py"):
                continue
            text = path.read_text()
            sources.append(text)
            literals.update(
                node.value for node in ast.walk(ast.parse(text, filename=str(path)))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            )
        quoted = set(re.findall(r"""["']([a-z_]+\.[A-Za-z0-9_.-]+)["']""", "\n".join(sources)))

        def is_read(key):
            if key in quoted or key in LEGACY_SITE_TEXT_KEYS:
                return True
            if key.endswith("_free") and is_read(key.removesuffix("_free")):
                return True  # 舊制零費用的完成訊息：已經沒有程式讀取，資料列仍留著，要不要刪由站方決定
            return any(
                key.startswith(prefix) and key.endswith(suffix)
                and key[len(prefix):len(key) - len(suffix)] in literals
                for prefix, suffix in self.DYNAMIC_KEY_SHAPES
            )

        unread = sorted(key for key in DEFAULT_SITE_TEXTS if not is_read(key))
        self.assertEqual(
            unread, [],
            "沒有任何地方讀取的文案鍵；請刪除並補上資料遷移，或登記動態鍵的形狀：\n" + "\n".join(unread),
        )


class SiteTextCatalogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_migrations_create_an_editable_row_for_every_default(self):
        """不能只靠 runtime fallback，否則管理員找不到新增文案的編輯位置。"""
        existing = set(SiteText.objects.values_list("key", flat=True))
        self.assertEqual(sorted(set(DEFAULT_SITE_TEXTS) - existing), [])

    def test_unused_texts_are_gone_from_defaults_and_database(self):
        migration = import_module("core.migrations.0084_remove_unused_texts")
        self.assertFalse(set(migration.REMOVED_KEYS) & DEFAULT_SITE_TEXTS.keys())
        self.assertFalse(SiteText.objects.filter(key__in=migration.REMOVED_KEYS).exists())

    def test_unused_text_cleanup_removes_customized_rows_but_keeps_other_texts(self):
        migration = import_module("core.migrations.0084_remove_unused_texts")
        removed = {"home.kicker": "站方自訂的舊首頁小標", "nav.topup": "站方自訂的舊導覽"}
        kept = {"home.title": "保留自訂首頁文字", "plans.current": "保留歷史相容鍵"}
        for key, text in {**removed, **kept}.items():
            SiteText.objects.update_or_create(key=key, defaults={"text": text})
        migration.remove_texts(apps, SimpleNamespace(connection=connection))
        migration.remove_texts(apps, SimpleNamespace(connection=connection))
        self.assertFalse(SiteText.objects.filter(key__in=removed).exists())
        for key, text in kept.items():
            with self.subTest(key=key):
                self.assertEqual(SiteText.objects.get(key=key).text, text)

    def test_empty_catalog_is_rebuilt_in_batches_with_one_cache_invalidation(self):
        SiteText.objects.all().delete()
        with self.captureOnCommitCallbacks() as callbacks, CaptureQueriesContext(connection) as queries:
            self.assertEqual(SiteText.sync_defaults(), len(DEFAULT_SITE_TEXTS))
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(sum(q["sql"].startswith("SELECT") for q in queries), 1)
        self.assertLess(len(queries), 20)
        self.assertEqual(SiteText.all_texts(), {k: text for k, (_, text) in DEFAULT_SITE_TEXTS.items()})

    def test_sync_only_fills_missing_rows_and_invalidates_cached_catalog(self):
        SiteText.sync_defaults()
        custom = SiteText.objects.get(key="home.title")
        custom.text = "由管理員自行維護的主標題"
        custom.description = "保留管理員自己的位置註記"
        custom.save()
        SiteText.objects.create(key="custom.retained", text="自訂內容", description="自訂位置")
        SiteText.objects.get(key="chat.title").delete()
        self.assertNotIn("chat.title", SiteText.all_texts())

        self.assertEqual(SiteText.sync_defaults(), 1)

        custom.refresh_from_db()
        self.assertEqual(custom.text, "由管理員自行維護的主標題")
        self.assertEqual(custom.description, "保留管理員自己的位置註記")
        self.assertEqual(SiteText.objects.get(key="custom.retained").text, "自訂內容")
        self.assertEqual(SiteText.all_texts()["chat.title"], DEFAULT_SITE_TEXTS["chat.title"][1])
        self.assertEqual(SiteText.sync_defaults(), 0)

    def test_check_reports_missing_rows_without_writes_and_sync_repairs_them(self):
        SiteText.sync_defaults()
        SiteText.objects.get(key="home.title").delete()
        before = list(SiteText.objects.values_list("key", "description", "text"))
        configuration_count = SiteConfiguration.objects.count()
        output = StringIO()

        with self.assertRaises(CommandError):
            call_command("sync_site_texts", check=True, stdout=output)

        self.assertIn("home.title", output.getvalue())
        self.assertEqual(list(SiteText.objects.values_list("key", "description", "text")), before)
        self.assertEqual(SiteConfiguration.objects.count(), configuration_count)
        call_command("sync_site_texts", stdout=StringIO())
        self.assertTrue(SiteText.objects.filter(key="home.title").exists())
        call_command("sync_site_texts", check=True, stdout=StringIO())
        self.assertEqual(SiteConfiguration.objects.count(), configuration_count)


class SiteTextAdminIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser("copy-admin", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.user, title="文案契約測試作品")

    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        SiteText.sync_defaults()
        self.client.force_login(self.user)

    def change_text_in_admin(self, key, text):
        row = SiteText.objects.get(key=key)
        site_text(key)  # 先讀舊快取，確認儲存確實使它失效。
        response = self.client.post(
            reverse("admin:core_sitetext_change", args=[row.pk]),
            {"description": row.description, "text": text, "_save": "儲存"},
        )
        self.assertEqual(response.status_code, 302)

    def test_admin_edit_updates_template_with_html_escaping(self):
        text = '<img src=x onerror="alert(1)">管理員的新首頁標題'
        self.change_text_in_admin("home.title", text)

        response = self.client.get(reverse("books:home"))

        self.assertContains(response, escape(text))
        self.assertNotContains(response, text)

    def test_admin_edit_updates_javascript_json_without_script_injection(self):
        config = SiteConfiguration.get()
        config.chat_enabled = True
        config.save()
        text = '</script><img src=x onerror="alert(1)">新的對話標題'
        self.change_text_in_admin("chat.title", text)

        response = self.client.get(reverse("books:my_books"))

        self.assertEqual(response.status_code, 200)
        script = re.search(r'<script[^>]*id="chat-texts"[^>]*>(.*?)</script>', response.content.decode(), re.S)
        self.assertIsNotNone(script)
        self.assertEqual(json.loads(script.group(1))["title"], text)
        self.assertNotContains(response, text)
        self.assertIn(r"\u003C/script\u003E", script.group(1))

    def test_studio_bootstrap_keeps_title_parts_separate_from_display_copy(self):
        self.change_text_in_admin("book.chapter_number", "Chapter {number}")
        self.book.title = "Chapter 1 的旅程・$&"
        self.book.save(update_fields=["title"])
        config = SiteConfiguration.get()
        config.site_name = "綴・章"
        config.save()

        response = self.client.get(reverse("books:studio", args=[self.book.pk]), follow=True)

        self.assertEqual(response.status_code, 200)
        script = re.search(r'<script[^>]*id="studio-data"[^>]*>(.*?)</script>', response.content.decode(), re.S)
        self.assertIsNotNone(script)
        data = json.loads(script.group(1))
        self.assertEqual(data["bookTitle"], self.book.title)
        self.assertEqual(data["chapterDisplayNo"], "Chapter 1")
        self.assertEqual(data["siteName"], "綴・章")

    def test_admin_edit_updates_api_error_without_calling_a_model(self):
        text = "目前沒有可使用的模型，請聯絡管理員。"
        self.change_text_in_admin("errors.no_model", text)
        LlmModel.objects.update(is_active=False)

        with patch("books.services.complete_chat") as complete_chat:
            response = self.client.post(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                data={}, content_type="application/json",
            )

        complete_chat.assert_not_called()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["message"], text)

    def test_admin_edit_updates_llm_failures_in_json_and_both_streams_but_not_audit(self):
        text = "模型目前忙碌，請休息一下再試。"
        self.change_text_in_admin("errors.llm_rate_limited", text)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.chat_enabled = True
        config.ai_log_enabled = True
        config.save()
        self.user.credits = 1000
        self.user.save(update_fields=["credits"])
        model = LlmModel.objects.create(
            name="文案測試模型", vendor="test", openrouter_id="test/model", rate_per_kchars=1,
        )
        self.book.default_model = model
        self.book.save(update_fields=["default_model"])
        chapter = Chapter.objects.create(book=self.book, order=1, title="測試章節")
        conversation = Conversation.objects.create(owner=self.user, model=model)
        upstream = MagicMock(status_code=429)
        endpoints = [
            (reverse("api:book_prompt_suggestions", args=[self.book.pk]), {}, 502),
            (reverse("api:generations", args=[self.book.pk, chapter.pk]), {}, 200),
            (reverse("api:conversation_messages", args=[conversation.pk]), {"text": "你好"}, 200),
        ]

        with patch("books.services._post", return_value=upstream) as post:
            for url, data, expected_status in endpoints:
                with self.subTest(url=url):
                    response = self.client.post(url, data=data, content_type="application/json")
                    self.assertEqual(response.status_code, expected_status)
                    if response.streaming:
                        events = [json.loads(chunk.decode().removeprefix("data: ")) for chunk in response.streaming_content]
                        error = next(event["error"] for event in events if "error" in event)
                        response.close()
                    else:
                        error = response.json()["error"]["message"]
                    self.assertIn(text, error)
                    self.assertNotIn("OpenRouter", error)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(upstream.close.call_count, 3)
        self.assertEqual(
            list(AiCallLog.objects.values_list("error_message", flat=True)),
            ["OpenRouter 流量限制中，請稍後再試。"] * 3,
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)

    def test_llm_error_parameters_are_data_and_do_not_replace_original_diagnostic(self):
        self.change_text_in_admin("errors.llm_http", "服務暫時無法處理（{status}）：{detail}")
        error = llm.LlmError(
            "原始供應商診斷", text_key="errors.llm_http",
            params={"status": 503, "detail": "provider detail {not_a_template}"},
        )

        self.assertEqual(llm.llm_error_message(error), "服務暫時無法處理（503）：provider detail {not_a_template}")
        self.assertEqual(str(error), "原始供應商診斷")

    @override_settings(DEBUG=False)
    def test_public_404_uses_admin_copy_and_escapes_html(self):
        text = '<img src=x onerror="alert(1)">找不到指定頁面'
        self.change_text_in_admin("errors.page_404_title", text)

        response = self.client.get("/copy-contract-page-does-not-exist/")

        self.assertContains(response, escape(text), status_code=404)
        self.assertNotContains(response, text, status_code=404)


class SiteTextErrorPageTests(SimpleTestCase):
    def test_server_error_survives_a_database_failure_with_default_copy(self):
        request = RequestFactory().get("/unavailable/")
        with patch.object(SiteText, "all_texts", side_effect=DatabaseError("database unavailable")):
            with patch.object(SiteConfiguration, "get", side_effect=AssertionError("must not load configuration")):
                response = server_error(request)

        self.assertContains(response, DEFAULT_SITE_TEXTS["errors.page_500_title"][1], status_code=500)
        self.assertContains(response, DEFAULT_SITE_TEXTS["errors.page_500_body"][1], status_code=500)
        self.assertNotContains(response, "database unavailable", status_code=500)

    @override_settings(DEBUG=False)
    def test_admin_error_preserves_native_handler_without_frontend_data(self):
        request = RequestFactory().get("/admin/copy-contract-missing/")
        with patch.object(SiteText, "all_texts", side_effect=AssertionError("must not load copy")):
            with patch.object(SiteConfiguration, "get", side_effect=AssertionError("must not load configuration")):
                response = page_not_found(request, Exception("missing"))

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Not Found", status_code=404)
