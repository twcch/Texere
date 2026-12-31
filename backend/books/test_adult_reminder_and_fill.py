"""18 禁作品：章節生成的結尾提醒，以及四種 AI 補完接上的 18 禁補充要求。"""
import importlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps as django_apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from books.application.fill_targets import (
    BookPromptFill,
    ChapterPromptFill,
    CharacterPromptFill,
    PropPromptFill,
)
from books.llm.ideas import build_idea_messages
from books.llm.messages import expansion_messages, generation_messages
from books.models import Book, Chapter, Character, Genre, LlmModel, Prop
from books.sample_models import StyleSample
from books.samples import SAMPLE_REMINDER
from core import prompt_defaults
from core.models import SiteConfiguration, SystemPrompt
from core.prompts import system_prompt

# 營運端定稿的預設內容；程式裡的常數必須逐字一致。
EXPECTED_REMINDER = (
    "寫法提醒：以對話推進場景，命令、回應與稱謂都寫成說出口的台詞；"
    "台詞之後把動作與身體反應寫完整，不必刻意縮短段落。"
    "本章有沒有性愛場面、要寫多細，以本章提示為準；若有，要依階段放慢、逐步演出，不得幾段帶過。"
    "寫到本章結束點就收尾，不用事後獨白湊字數。"
)
EXPECTED_FILL_ADULT = """這是一部 18 禁成人小說。補完時另外遵守：
1. 全局設定：「文風與節奏」要寫出以場景與台詞帶動的寫法，動作、身體反應與心理寫完整；不要要求「段落短」或「避免感官描寫」。「禁則」要包含「所有涉及性的角色一律為成年人」。各章節奏可以有疏密，不要規定每一章都必須以性愛場面為重心。
2. 角色：「說話方式」要具體寫出台詞風格——常用稱謂與自稱、句子長短、口頭禪、情緒起伏與情動時怎麼說話，附一兩句示範台詞；即使角色服從、寡言，也要寫出他會怎麼回話，不要寫「無對白需求」「以沉默為主」。涉及性的角色年齡一律成年。
3. 章節：一章只排一到兩個場景；要有「對話節拍」欄位（誰說了什麼→對方怎麼回話→身體與內心怎麼反應），約 6 到 12 拍。本章若有性愛場面，再加「性描寫要點」，寫明階段、要細寫的身體反應與篇幅比重；沒有性愛場面時不要硬加這類欄位。「本章結束點」寫清楚停在哪裡，結束點之後不再延伸。
4. 不得描寫、暗示或鋪陳未成年人的性內容，也不得安排人與動物的性行為。
5. 全部用繁體中文，不夾雜英文單字。"""

MIGRATION = importlib.import_module("core.migrations.0086_adult_reminder_and_fill_prompts")
FILL = {"labels": ["說話方式"], "values": [""], "supplement": "", "instruction": ""}


class AdultFixtureMixin:
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="adult-phase3", birth_date="1990-01-01", credits=1000)
        self.adult = Genre.objects.create(name="18禁")
        self.restricted = Genre.objects.create(name="限制級", is_age_restricted=True)
        self.general = Genre.objects.create(name="一般奇幻")

    def chapter_for(self, genre, content=""):
        book = Book.objects.create(owner=self.user, title=f"《{genre}》" if genre else "無分類", genre=genre)
        return Chapter.objects.create(book=book, order=1, title="開端", prompt="本章劇情", content=content)

    def edit(self, key, text):
        prompt = SystemPrompt.objects.get(key=key)
        prompt.text = text
        prompt.save()


class AdultReminderTests(AdultFixtureMixin, TestCase):
    def test_default_text_name_and_position(self):
        self.assertEqual(prompt_defaults.GENERATE_ADULT_REMINDER_TEXT, EXPECTED_REMINDER)
        keys = list(prompt_defaults.DEFAULT_SYSTEM_PROMPTS)
        self.assertEqual(
            keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER),
            keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT) + 1,
        )
        name, description, _ = prompt_defaults.DEFAULT_SYSTEM_PROMPTS[prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER]
        self.assertEqual(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER, "chapter.generate.adult_reminder")
        self.assertEqual(name, "章節生成（18 禁）結尾提醒")
        self.assertIn("留空時退回本則內建預設", description)

    def test_restricted_books_get_the_reminder_right_before_the_length_requirement(self):
        for genre in (self.adult, self.restricted):
            with self.subTest(genre=genre.name):
                chapter = self.chapter_for(genre)
                message = generation_messages(chapter.book, chapter, 8000, "多一點對白")[-1]["content"]
                reminder = message.index(EXPECTED_REMINDER)
                self.assertLess(message.index("本章提示："), reminder)
                self.assertLess(message.index("多一點對白"), reminder)
                length = message.index("篇幅：至少 8000 字")
                self.assertLess(reminder, length)
                self.assertTrue(message[reminder:length].endswith(EXPECTED_REMINDER + "\n\n"))

    def test_with_samples_the_reminder_follows_the_sample_reminder(self):
        chapter = self.chapter_for(self.adult)
        StyleSample.objects.create(book=chapter.book, content="作者範文。")
        message = generation_messages(chapter.book, chapter, 8000)[-1]["content"]
        expected_tail = f"{SAMPLE_REMINDER}\n\n{EXPECTED_REMINDER}\n\n篇幅：至少 8000 字"
        self.assertIn(expected_tail, message)

    def test_general_books_do_not_get_the_reminder(self):
        for genre in (self.general, None):
            with self.subTest(genre=getattr(genre, "name", None)):
                chapter = self.chapter_for(genre)
                self.assertNotIn("寫法提醒：", generation_messages(chapter.book, chapter, 8000)[-1]["content"])
                chapter.content = "原稿。"
                self.assertNotIn("寫法提醒：", expansion_messages(chapter.book, chapter, 8000)[-1]["content"])

    def test_restricted_expansion_gets_the_reminder_right_before_the_length_requirement(self):
        chapter = self.chapter_for(self.adult, content="原稿。")
        message = expansion_messages(chapter.book, chapter, 8000)[-1]["content"]
        reminder = message.index(EXPECTED_REMINDER)
        length = message.index("擴寫後的篇幅：至少 8000 字")
        self.assertLess(reminder, length)
        self.assertTrue(message[reminder:length].endswith(EXPECTED_REMINDER + "\n\n"))

    def test_backend_text_wins_and_a_blank_row_falls_back(self):
        chapter = self.chapter_for(self.adult)
        self.edit(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER, "後台改寫的結尾提醒。")
        message = generation_messages(chapter.book, chapter, 8000)[-1]["content"]
        self.assertIn("後台改寫的結尾提醒。\n\n篇幅：至少 8000 字", message)
        self.assertNotIn(EXPECTED_REMINDER, message)
        self.edit(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER, "  \n ")
        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER), EXPECTED_REMINDER)
        self.assertIn(EXPECTED_REMINDER, generation_messages(chapter.book, chapter, 8000)[-1]["content"])


class AdultPromptFillTests(AdultFixtureMixin, TestCase):
    def targets(self, genre):
        chapter = self.chapter_for(genre)
        book = chapter.book
        return {
            "book": BookPromptFill(book),
            "character": CharacterPromptFill(Character.objects.create(book=book, name="林曉")),
            "prop": PropPromptFill(Prop.objects.create(book=book, name="銀鑰")),
            "chapter": ChapterPromptFill(chapter),
        }

    def test_default_text_name_and_position(self):
        self.assertEqual(prompt_defaults.FILL_ADULT_TEXT, EXPECTED_FILL_ADULT)
        keys = list(prompt_defaults.DEFAULT_SYSTEM_PROMPTS)
        self.assertEqual(keys.index(prompt_defaults.PROMPT_FILL_ADULT), keys.index(prompt_defaults.PROMPT_FILL) + 1)
        name, description, _ = prompt_defaults.DEFAULT_SYSTEM_PROMPTS[prompt_defaults.PROMPT_FILL_ADULT]
        self.assertEqual(prompt_defaults.PROMPT_FILL_ADULT, "prompt.fill.adult")
        self.assertEqual(name, "AI 補完（18 禁補充要求）")
        self.assertIn("留空時退回本則內建預設", description)

    def test_all_four_fills_of_restricted_books_append_the_adult_requirements(self):
        expected = prompt_defaults.FILL_TEXT + "\n\n" + EXPECTED_FILL_ADULT
        for genre in (self.adult, self.restricted):
            for kind, target in self.targets(genre).items():
                with self.subTest(genre=genre.name, kind=kind):
                    self.assertEqual(target.messages(dict(FILL))[0]["content"], expected)

    def test_general_books_are_unchanged(self):
        for genre in (self.general, None):
            for kind, target in self.targets(genre).items():
                with self.subTest(genre=getattr(genre, "name", None), kind=kind):
                    self.assertEqual(target.messages(dict(FILL))[0]["content"], prompt_defaults.FILL_TEXT)

    def test_backend_edits_are_used_and_blank_falls_back(self):
        target = self.targets(self.adult)["character"]
        self.edit(prompt_defaults.PROMPT_FILL_ADULT, "後台改寫的成人補完要求。")
        self.edit(prompt_defaults.PROMPT_FILL, "後台改寫的補完提示。")
        self.assertEqual(target.messages(dict(FILL))[0]["content"], "後台改寫的補完提示。\n\n後台改寫的成人補完要求。")
        self.edit(prompt_defaults.PROMPT_FILL_ADULT, "")
        self.assertEqual(target.messages(dict(FILL))[0]["content"], "後台改寫的補完提示。\n\n" + EXPECTED_FILL_ADULT)

    def test_ideas_are_not_affected(self):
        chapter = self.chapter_for(self.adult)
        system = build_idea_messages(chapter.book, chapter.book, "global", "")[0]["content"]
        self.assertEqual(system, prompt_defaults.IDEAS_TEXT)

    def test_the_four_fill_endpoints_send_the_adult_system_prompt(self):
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        model = LlmModel.objects.create(name="測試模型", vendor="Test", openrouter_id="test/fill", rate_per_kchars=10)
        chapter = self.chapter_for(self.adult)
        book = chapter.book
        book.default_model = model
        book.save(update_fields=["default_model"])
        character = Character.objects.create(book=book, name="林曉")
        prop = Prop.objects.create(book=book, name="銀鑰")
        sent = []

        def complete(model_id, messages, config, **kwargs):
            sent.append(messages)
            return json.dumps({"fields": [{"label": "說話方式", "value": "短句。"}], "supplement": ""})

        self.client.force_login(self.user)
        expected = prompt_defaults.FILL_TEXT + "\n\n" + EXPECTED_FILL_ADULT
        routes = (
            ("book_prompt_suggestions", [book.pk]),
            ("prompt_suggestions", [book.pk, chapter.pk]),
            ("character_profile_suggestions", [book.pk, character.pk]),
            ("prop_profile_suggestions", [book.pk, prop.pk]),
        )
        with patch("books.api.services.complete_chat", side_effect=complete):
            for route, args in routes:
                with self.subTest(route=route):
                    response = self.client.post(
                        reverse(f"api:{route}", args=args),
                        data=json.dumps({"instruction": "", "labels": ["說話方式"], "values": [""]}),
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 201, response.content)
                    self.assertEqual(sent[-1][0], {"role": "system", "content": expected})
        self.assertEqual(len(sent), 4)


class AdultPromptMigrationTests(TestCase):
    KEYS = {
        prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER: ("章節生成（18 禁）結尾提醒", EXPECTED_REMINDER),
        prompt_defaults.PROMPT_FILL_ADULT: ("AI 補完（18 禁補充要求）", EXPECTED_FILL_ADULT),
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_migrated_database_has_both_rows(self):
        for key, expected in self.KEYS.items():
            row = SystemPrompt.objects.get(key=key)
            self.assertEqual((row.name, row.text), expected)

    def test_migration_adds_missing_rows_and_never_overwrites_existing_ones(self):
        editor = SimpleNamespace(connection=connection)
        SystemPrompt.objects.filter(key__in=self.KEYS).delete()
        MIGRATION.seed(django_apps, editor)
        for key, expected in self.KEYS.items():
            row = SystemPrompt.objects.get(key=key)
            self.assertEqual((row.name, row.text), expected)
        # 清單依 (sort_order, key) 排序，新列緊接在各自的鄰居之後。
        keys = list(SystemPrompt.objects.values_list("key", flat=True))
        self.assertEqual(
            keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT_REMINDER),
            keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT) + 1,
        )
        self.assertEqual(keys.index(prompt_defaults.PROMPT_FILL_ADULT), keys.index(prompt_defaults.PROMPT_FILL) + 1)

        SystemPrompt.objects.filter(key__in=self.KEYS).update(text="營運端改過的內容")
        MIGRATION.seed(django_apps, editor)
        for key in self.KEYS:
            self.assertEqual(SystemPrompt.objects.get(key=key).text, "營運端改過的內容")
            self.assertEqual(SystemPrompt.objects.filter(key=key).count(), 1)
        self.assertEqual(system_prompt(prompt_defaults.PROMPT_FILL_ADULT), "營運端改過的內容")
