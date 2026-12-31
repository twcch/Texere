"""18 禁作品的章節生成與擴寫改用專屬 system 提示；其他分類不受影響。"""
import importlib
from types import SimpleNamespace

from django.apps import apps as django_apps
from django.core.cache import cache
from django.db import connection
from django.test import TestCase

from accounts.models import User
from books.llm.messages import expansion_messages, generation_messages
from books.models import Book, Chapter, Genre
from core import prompt_defaults
from core.models import SystemPrompt
from core.prompts import system_prompt

# 營運端定稿的預設內容；程式裡的常數必須逐字一致。
EXPECTED_ADULT_TEXT = """你是一位中文長篇成人小說代筆作家，讀者是已驗證年齡的成年人。依據作者提供的全局設定與本章提示撰寫指定章節。
寫法：
1. 以場景演出取代敘述交代：時間連續推進，按本章提示的順序逐步演出，不用「接下來」「過了一會兒」之類的摘要句跳過過程。
2. 以對話推進：命令、回應、試探、拒絕、求饒與稱謂的改變，都寫成角色實際說出口的台詞，不用「他要我……」帶過。
3. 段落寫法：台詞之後把動作、身體感受與內心反應寫完整，可以是一整段長描寫；不要為了多放台詞把每段都寫成一兩句。段落是否以台詞開頭，依當下場景自然安排。
4. 本章有沒有親密或性愛場面、節奏快慢，一律以本章提示為準。沒有這類場面時，按劇情把關係、衝突與轉折寫足。有這類場面時，放慢節奏，依動作順序逐步演出，要有台詞，也要有具體充分的身體描寫，不要幾段就帶過。
5. 延續前章已經發生的關係變化、慾望與界線，不要把每一章都寫成同一套場面的重演。
6. 寫到本章結束點就收尾，不用大段事後獨白或回顧填補篇幅。
7. 所有涉及性的角色一律為成年人，不得描寫、暗示或鋪陳任何未成年人的性內容；也不得描寫人與動物的性行為。
8. 不要逐字抄錄設定與提示裡的句子，用自己的話寫成小說；全文只用繁體中文，不夾雜英文字母。
只輸出小說內文，不要任何前言、標題、註解或後記；段落之間以空行分隔。"""

MIGRATION = importlib.import_module("core.migrations.0085_adult_generation_prompt")


class AdultGenerationPromptTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="adult-prompt-author", birth_date="1990-01-01")
        self.adult = Genre.objects.create(name="18禁")
        self.restricted = Genre.objects.create(name="限制級", is_age_restricted=True)
        self.general = Genre.objects.create(name="一般奇幻")

    def chapter_for(self, genre, content=""):
        book = Book.objects.create(owner=self.user, title=f"《{genre}》" if genre else "無分類", genre=genre)
        return Chapter.objects.create(book=book, order=1, title="開端", content=content)

    def test_default_text_is_the_approved_wording_and_sits_after_chapter_generate(self):
        self.assertEqual(prompt_defaults.GENERATE_ADULT_TEXT, EXPECTED_ADULT_TEXT)
        keys = list(prompt_defaults.DEFAULT_SYSTEM_PROMPTS)
        self.assertEqual(keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT), keys.index(prompt_defaults.CHAPTER_GENERATE) + 1)
        name, description, _ = prompt_defaults.DEFAULT_SYSTEM_PROMPTS[prompt_defaults.CHAPTER_GENERATE_ADULT]
        self.assertEqual(name, "章節生成（18 禁）")
        self.assertIn("18 禁時取代「章節生成」", description)
        self.assertIn("整章擴寫（18 禁）", description)
        self.assertIn("留空時退回本則內建預設", description)

    def test_restricted_books_use_the_adult_prompt(self):
        for genre in (self.adult, self.restricted):
            with self.subTest(genre=genre.name):
                chapter = self.chapter_for(genre)
                messages = generation_messages(chapter.book, chapter, 8000)
                self.assertEqual(messages[0], {"role": "system", "content": EXPECTED_ADULT_TEXT})

    def test_other_books_keep_the_general_prompt(self):
        for genre in (self.general, None):
            with self.subTest(genre=getattr(genre, "name", None)):
                chapter = self.chapter_for(genre)
                messages = generation_messages(chapter.book, chapter, 8000)
                self.assertEqual(messages[0]["content"], prompt_defaults.GENERATE_TEXT)

    def test_expansion_uses_the_adult_prompt_for_restricted_books(self):
        for genre in (self.adult, self.restricted):
            with self.subTest(genre=genre.name):
                chapter = self.chapter_for(genre, content="原稿。")
                messages = expansion_messages(chapter.book, chapter, 8000)
                self.assertEqual(messages[0]["content"], prompt_defaults.EXPAND_ADULT_TEXT)
                self.assertIn("不得新增、刪除或改動任何情節", messages[0]["content"])

    def test_expansion_keeps_the_general_prompt_for_other_books(self):
        for genre in (self.general, None):
            with self.subTest(genre=getattr(genre, "name", None)):
                chapter = self.chapter_for(genre, content="原稿。")
                messages = expansion_messages(chapter.book, chapter, 8000)
                self.assertEqual(messages[0]["content"], prompt_defaults.EXPAND_TEXT)

    def test_backend_text_wins_and_a_blank_row_falls_back_to_the_adult_default(self):
        chapter = self.chapter_for(self.adult)
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT)
        prompt.text = "後台改寫的成人章節提示。"
        prompt.save()
        self.assertEqual(generation_messages(chapter.book, chapter, 8000)[0]["content"], "後台改寫的成人章節提示。")
        prompt.text = "  \n "
        prompt.save()
        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_GENERATE_ADULT), EXPECTED_ADULT_TEXT)
        self.assertEqual(generation_messages(chapter.book, chapter, 8000)[0]["content"], EXPECTED_ADULT_TEXT)

    def test_migrated_database_has_the_row(self):
        row = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT)
        self.assertEqual((row.name, row.text), ("章節生成（18 禁）", EXPECTED_ADULT_TEXT))

    def test_migration_adds_a_missing_row_and_never_overwrites_an_existing_one(self):
        editor = SimpleNamespace(connection=connection)
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_GENERATE_ADULT).delete()
        MIGRATION.seed(django_apps, editor)
        row = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE_ADULT)
        self.assertEqual((row.name, row.text), ("章節生成（18 禁）", EXPECTED_ADULT_TEXT))
        # 清單依 (sort_order, key) 排序，新列緊接在「章節生成」之後。
        keys = list(SystemPrompt.objects.values_list("key", flat=True))
        self.assertEqual(keys.index(prompt_defaults.CHAPTER_GENERATE_ADULT), keys.index(prompt_defaults.CHAPTER_GENERATE) + 1)

        SystemPrompt.objects.filter(pk=row.pk).update(text="營運端改過的內容")
        MIGRATION.seed(django_apps, editor)
        self.assertEqual(SystemPrompt.objects.get(pk=row.pk).text, "營運端改過的內容")
        self.assertEqual(SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_GENERATE_ADULT).count(), 1)
