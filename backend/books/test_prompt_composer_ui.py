"""實際工作台提供補完草稿身分、上限、可編輯文案與安全載入的整合契約。"""
import json
import re
from html.parser import HTMLParser
from importlib import import_module

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from accounts.models import User
from books.models import Book, Chapter, Character, LlmModel
from books.utils import MAX_AI_INSTRUCTION_CHARS
from core.models import SiteText, SystemPrompt


class _Markup(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.elements = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def by_id(self, element_id):
        return next(attrs for _, attrs in self.elements if attrs.get("id") == element_id)


class PromptComposerUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(birth_date="1990-01-01", username="composer-ui-author")
        cls.book = Book.objects.create(owner=cls.author, title="長篇構想")
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="本章方向")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)

    def studio(self, book=None, chapter=None):
        return self.client.get(reverse("books:studio_chapter", args=[
            (book or self.book).pk, (chapter or self.chapter).pk,
        ]))

    def change_text(self, key, text):
        row = SiteText.objects.get(key=key)
        row.text = text
        row.save(update_fields=["text"])

    def test_workbench_config_uses_owner_identity_shared_limit_and_configured_copy_in_safe_json(self):
        custom_status = '管理員的草稿提醒 </script><script>alert("x")</script>'
        self.change_text("dialog.ai_fill_draft_saved", custom_status)
        self.change_text("dialog.ai_fill_count", "已寫 {count} 字，上限 {limit} 字")
        response = self.studio()
        self.assertEqual(response.status_code, 200)
        cfg = response.context["studio_cfg"]
        self.assertEqual((cfg["userId"], cfg["bookId"], cfg["chapterId"]), (
            self.author.pk, self.book.pk, self.chapter.pk,
        ))
        self.assertEqual(cfg["aiInstructionLimit"], MAX_AI_INSTRUCTION_CHARS)
        self.assertEqual(response.context["ai_instruction_limit"], MAX_AI_INSTRUCTION_CHARS)
        self.assertEqual(cfg["aiComposerTexts"]["draftSaved"], custom_status)
        self.assertEqual(cfg["aiComposerTexts"]["count"], "已寫 {count} 字，上限 {limit} 字")
        rendered = response.content.decode()
        serialized = re.search(r'<script[^>]*id="studio-data"[^>]*>(.*?)</script>', rendered, re.S)
        self.assertIsNotNone(serialized)
        self.assertEqual(json.loads(serialized.group(1)), cfg)
        self.assertNotIn(custom_status, rendered)

    def test_draft_identity_changes_with_the_logged_in_owner_and_other_author_workbench_is_hidden(self):
        other = User.objects.create_user(birth_date="1990-01-01", username="composer-ui-other")
        other_book = Book.objects.create(owner=other, title="另一位作者的作品")
        other_chapter = Chapter.objects.create(book=other_book, order=1, title="另一章")
        self.client.force_login(other)
        self.assertEqual(self.studio().status_code, 404)
        cfg = self.studio(other_book, other_chapter).context["studio_cfg"]
        self.assertEqual((cfg["userId"], cfg["bookId"], cfg["chapterId"]), (
            other.pk, other_book.pk, other_chapter.pk,
        ))

    def test_real_dialog_connects_accessible_labels_and_loads_composer_before_studio_with_nonce(self):
        response = self.studio()
        markup = _Markup(response.content.decode())
        dialog = next(attrs for _, attrs in markup.elements if attrs.get("role") == "dialog"
                      and attrs.get("aria-labelledby") == "ai-fill-title")
        self.assertEqual(dialog["aria-modal"], "true")
        markup.by_id(dialog["aria-labelledby"])
        markup.by_id(dialog["aria-describedby"])
        textarea = markup.by_id("ai-fill-input")
        self.assertNotIn("maxlength", textarea, "貼入超限長文仍需保留完整草稿，交由編輯器提示上限。")
        self.assertTrue(any(tag == "label" and attrs.get("for") == "ai-fill-input"
                            for tag, attrs in markup.elements))
        for related_id in textarea["aria-describedby"].split():
            markup.by_id(related_id)
        regen = markup.by_id("regen-prompt")
        # 追加要求改為軟上限：超過時保留原文並提示，不再由瀏覽器截斷貼上的內容。
        self.assertNotIn("maxlength", regen)
        self.assertEqual(regen["data-char-limit"], "2000")
        self.assertTrue(any(tag == "link" and "/css/prompt-composer.css" in attrs.get("href", "")
                            for tag, attrs in markup.elements))
        scripts = [attrs for tag, attrs in markup.elements if tag == "script" and attrs.get("src")]
        composer_index = next(index for index, attrs in enumerate(scripts)
                              if "/js/prompt-composer.js" in attrs["src"])
        studio_index = next(index for index, attrs in enumerate(scripts) if "/js/studio.js" in attrs["src"])
        self.assertLess(composer_index, studio_index)
        self.assertEqual(scripts[composer_index]["nonce"], response.context["csp_nonce"])
        self.assertTrue(scripts[composer_index]["nonce"])

    def test_custom_existing_explanation_is_escaped_and_preserved_inside_collapsed_help(self):
        custom_help = '作者設定的完整補完說明 <img src=x onerror="alert(1)">'
        self.change_text("dialog.ai_fill_body", custom_help)
        rendered = self.studio().content.decode()
        help_section = re.search(r'<details class="prompt-composer-help"([^>]*)>(.*?)</details>', rendered, re.S)
        self.assertIsNotNone(help_section)
        self.assertNotIn("open", help_section.group(1))
        self.assertIn(str(escape(custom_help)), help_section.group(2))
        self.assertNotIn(custom_help, rendered)

    def test_generation_cost_split_stays_outside_disclosure_and_paid_notes_explanation_is_inside(self):
        model = LlmModel.objects.create(name="計費模型", openrouter_id="test/billing-ui", rate_per_kchars=20)
        self.book.default_model = model
        self.book.save(update_fields=["default_model"])
        Character.objects.create(book=self.book, name="每章帶入的主角", role=Character.Role.LEAD)
        response = self.studio()
        self.assertEqual(response.context["notes_estimate"], 20)
        rendered = response.content.decode()
        markup = _Markup(rendered)
        disclosure = re.search(r'<details class="workspace-cost-details"([^>]*)>(.*?)</details>', rendered, re.S)
        self.assertIsNotNone(disclosure)
        self.assertNotIn("open", disclosure.group(1))
        self.assertIn('id="character-ai-notes-cost-hint"', disclosure.group(2))
        self.assertIn("成功檢查仍至少 1 credit", disclosure.group(2))
        for element_id in ("generation-estimate-breakdown", "generation-cost-status"):
            self.assertNotIn(f'id="{element_id}"', disclosure.group(2), "預扣拆分與實扣不能隨費用明細收合。")
            self.assertIn("workspace-cost-copy", markup.by_id(element_id)["class"].split())
        status = markup.by_id("generation-cost-status")
        self.assertEqual(status["role"], "status")
        self.assertIn("hidden", status, "尚未生成時不顯示空白扣款狀態，SSE 結算後再揭露。")

    def test_ideas_sidebar_exposes_editable_copy_owner_url_estimate_and_nonce_before_studio(self):
        model = LlmModel.objects.create(name="構想模型", vendor="Test", openrouter_id="test/ideas-ui", rate_per_kchars=20)
        self.book.default_model = model
        self.book.save(update_fields=["default_model"])
        custom = '自訂構想 </script><script>alert("ideas")</script>'
        self.change_text("ideas.ready", custom)
        response = self.studio()
        cfg = response.context["studio_cfg"]
        self.assertEqual(cfg["urls"]["promptIdeas"], reverse("api:prompt_ideas", args=[self.book.pk]))
        self.assertEqual(cfg["ideaTexts"]["ready"], custom)
        self.assertEqual(cfg["ideaEstimateChars"], 1800)
        self.assertEqual(response.context["idea_estimate"], 36)
        self.assertRegex(cfg["ideaStoryVersion"], r"^[0-9a-f]{64}$")
        rendered = response.content.decode()
        self.assertNotIn(custom, rendered)
        markup = _Markup(rendered)
        for element_id in ("ai-fill-ideas", "ai-fill-ideas-list", "ai-fill-ideas-refresh", "ai-fill-ideas-cost"):
            markup.by_id(element_id)
        self.assertEqual(markup.by_id("ai-fill-ideas-state")["role"], "status")
        scripts = [attrs for tag, attrs in markup.elements if tag == "script" and attrs.get("src")]
        idea_index = next(i for i, attrs in enumerate(scripts) if "/js/idea-panel.js" in attrs["src"])
        studio_index = next(i for i, attrs in enumerate(scripts) if "/js/studio.js" in attrs["src"])
        self.assertLess(idea_index, studio_index)
        self.assertEqual(scripts[idea_index]["nonce"], response.context["csp_nonce"])

    def test_ideas_migration_preserves_custom_copy_and_system_prompt_and_seeds_missing_values_once(self):
        migration = import_module("core.migrations.0055_prompt_idea_texts")
        SiteText.objects.filter(key="ideas.ready").update(text="自訂構想狀態", description="自訂說明")
        SiteText.objects.filter(key="ideas.connection").delete()
        SystemPrompt.objects.filter(key="prompt.ideas").update(text="自訂構想 system", name="保留自訂名稱")
        texts = {row.key: (row.pk, row.description, row.text) for row in SiteText.objects.all()}
        prompts = {row.key: (row.pk, row.name, row.description, row.text) for row in SystemPrompt.objects.all()}
        editor = type("Editor", (), {"connection": connection})()
        for _ in range(2):
            migration.seed_ideas(apps, editor)
            after = {row.key: (row.pk, row.description, row.text) for row in SiteText.objects.all()}
            self.assertEqual({key: after[key] for key in texts}, texts)
            self.assertEqual(after["ideas.connection"][1:], migration.TEXTS["ideas.connection"])
            self.assertEqual({row.key: (row.pk, row.name, row.description, row.text) for row in SystemPrompt.objects.all()}, prompts)

    def test_text_migration_preserves_all_existing_custom_values_and_only_seeds_missing_keys(self):
        migration = import_module("core.migrations.0054_prompt_composer_texts")
        for key in migration.TEXTS:
            SiteText.objects.filter(key=key).update(text=f"自訂 {key}", description=f"自訂說明 {key}")
        SiteText.objects.filter(key="dialog.ai_fill_body").update(
            text="既有長說明不能被覆蓋", description="既有說明描述",
        )
        missing = {"dialog.ai_fill_too_long", "dialog.ai_fill_draft_saved"}
        SiteText.objects.filter(key__in=missing).delete()
        before = {row.key: (row.pk, row.description, row.text) for row in SiteText.objects.all()}
        editor = type("Editor", (), {"connection": connection})()
        for _ in range(2):
            migration.seed_texts(apps, editor)
            after = {row.key: (row.pk, row.description, row.text) for row in SiteText.objects.all()}
            self.assertEqual(set(after), set(before) | missing)
            self.assertEqual({key: after[key] for key in before}, before)
            for key in missing:
                self.assertEqual(after[key][1:], migration.TEXTS[key])
