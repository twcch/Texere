"""18 禁長篇記憶：摘要、角色註記、前章結尾節錄，以及續寫與分段的成人提醒。"""
from django.core.cache import cache
from django.test import TestCase

from accounts.models import User
from books.application.generation.writing import adult_segment_instruction, continuation_instruction
from books.llm.beats import BeatSegment, segment_instruction
from books.llm.context import (
    ADULT_PREVIOUS_CHAPTER_TAIL_CHARS,
    PREVIOUS_CHAPTER_TAIL_CHARS,
    book_context,
)
from books.llm.messages import character_ai_note_messages
from books.llm.recaps import recap_messages
from books.models import Book, Chapter, Character, Genre
from core import prompt_defaults
from core.models import SystemPrompt
from core.prompts import system_prompt


class AdultMemoryPromptTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="adult-memory", birth_date="1990-01-01")
        self.adult = Genre.objects.create(name="18禁")
        self.general = Genre.objects.create(name="一般奇幻")

    def book_with_chapter(self, genre, content="前章結尾。"):
        book = Book.objects.create(owner=self.user, title="記憶測試", genre=genre)
        chapter = Chapter.objects.create(
            book=book, order=1, title="開端", content=content, status=Chapter.Status.DONE,
        )
        return book, chapter

    def test_adult_recap_and_notes_use_the_adult_prompts(self):
        book, chapter = self.book_with_chapter(self.adult)
        character = Character.objects.create(book=book, name="林夏")
        self.assertEqual(
            recap_messages(book, chapter, "")[0]["content"],
            prompt_defaults.RECAP_ADULT_TEXT,
        )
        self.assertEqual(
            character_ai_note_messages(book, chapter, [character])[0]["content"],
            prompt_defaults.CHARACTER_AI_NOTES_ADULT_TEXT,
        )
        self.assertIn("summary", prompt_defaults.RECAP_ADULT_TEXT)
        self.assertIn("character_id", prompt_defaults.CHARACTER_AI_NOTES_ADULT_TEXT)

    def test_general_recap_and_notes_keep_the_original_prompts(self):
        book, chapter = self.book_with_chapter(self.general)
        character = Character.objects.create(book=book, name="林夏")
        self.assertEqual(recap_messages(book, chapter, "")[0]["content"], prompt_defaults.RECAP_TEXT)
        self.assertEqual(
            character_ai_note_messages(book, chapter, [character])[0]["content"],
            prompt_defaults.CHARACTER_AI_NOTES_TEXT,
        )

    def test_adult_previous_tail_is_longer_than_the_general_tail(self):
        body = "甲" * 2000 + "乙" * 2500
        adult_book, adult_first = self.book_with_chapter(self.adult, content=body)
        general_book, general_first = self.book_with_chapter(self.general, content=body)
        adult_next = Chapter.objects.create(book=adult_book, order=2, title="續")
        general_next = Chapter.objects.create(book=general_book, order=2, title="續")

        adult_context = book_context(adult_book, adult_next)
        general_context = book_context(general_book, general_next)
        self.assertTrue(adult_context.endswith(body[-ADULT_PREVIOUS_CHAPTER_TAIL_CHARS:]))
        self.assertIn("甲", adult_context)
        self.assertTrue(general_context.endswith(body[-PREVIOUS_CHAPTER_TAIL_CHARS:]))
        self.assertNotIn("甲", general_context)
        self.assertEqual((PREVIOUS_CHAPTER_TAIL_CHARS, ADULT_PREVIOUS_CHAPTER_TAIL_CHARS), (1500, 4000))

    def test_blank_adult_prompts_fall_back_to_the_built_in_defaults(self):
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_RECAP_ADULT).update(text="  ")
        SystemPrompt.objects.filter(key=prompt_defaults.CHARACTER_AI_NOTES_ADULT).update(text="")
        cache.delete("core.system_prompts")
        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_RECAP_ADULT), prompt_defaults.RECAP_ADULT_TEXT)
        self.assertEqual(
            system_prompt(prompt_defaults.CHARACTER_AI_NOTES_ADULT),
            prompt_defaults.CHARACTER_AI_NOTES_ADULT_TEXT,
        )


class AdultContinuationReminderTests(TestCase):
    def test_adult_continuation_and_later_segments_append_the_reminder(self):
        reminder = prompt_defaults.GENERATE_ADULT_REMINDER_TEXT
        general = continuation_instruction(100, 8000, adult=False)
        adult = continuation_instruction(100, 8000, adult=True)
        self.assertNotIn(reminder, general)
        self.assertTrue(adult.endswith(reminder))
        segment = BeatSegment(4, 6, 2700)
        self.assertEqual(
            adult_segment_instruction("對話節拍", segment, first=False, last=False, adult=False),
            segment_instruction("對話節拍", segment, first=False, last=False),
        )
        self.assertTrue(
            adult_segment_instruction("對話節拍", segment, first=False, last=True, adult=True).endswith(reminder)
        )
