"""章節生成只帶本章以前的角色 AI 註記：重生前面的章節時看不到後面才發生的事。"""
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from accounts.models import User
from books.llm import context
from books.llm.context import book_context, chapter_characters, notes_before_chapter
from books.llm.messages import character_ai_note_messages, expansion_messages, generation_messages
from books.models import Book, Chapter, Character

NOTES = (
    "作者手寫：她怕水。\n\n"
    "【第一章〈出發〉】\n第一章發生的事。\n\n"
    "【第二章〈渡河〉】\n第二章發生的事。\n\n"
    "【第九章〈不存在〉】\n對不到章節的條目。\n\n"
    "【第三章〈終點〉】\n第三章發生的事。"
)
HEADING = "【AI 註記・角色進程】"


class NotesBeforeChapterTests(SimpleTestCase):
    orders = {"第一章": 1, "第二章": 2, "第三章": 3}

    def test_drops_entries_of_this_chapter_and_later(self):
        kept = notes_before_chapter(NOTES, self.orders, 2)
        self.assertEqual(
            kept,
            "作者手寫：她怕水。\n\n【第一章〈出發〉】\n第一章發生的事。\n\n【第九章〈不存在〉】\n對不到章節的條目。",
        )

    def test_keeps_handwritten_text_and_unmatched_headers(self):
        kept = notes_before_chapter(NOTES, self.orders, 1)
        self.assertEqual(kept, "作者手寫：她怕水。\n\n【第九章〈不存在〉】\n對不到章節的條目。")

    def test_nothing_dropped_returns_the_text_unchanged(self):
        self.assertEqual(notes_before_chapter(NOTES, self.orders, 4), NOTES)
        self.assertEqual(notes_before_chapter("只有手寫的註記。", self.orders, 1), "只有手寫的註記。")

    def test_only_later_entries_leave_nothing(self):
        notes = "【第二章〈渡河〉】\n第二章發生的事。\n\n【第三章〈終點〉】\n第三章。"
        self.assertEqual(notes_before_chapter(notes, self.orders, 1), "")

    def test_a_header_inside_a_line_is_not_an_entry(self):
        notes = "她記得【第三章〈終點〉】那一幕。\n\n【第三章〈終點〉】\n第三章。"
        self.assertEqual(notes_before_chapter(notes, self.orders, 2), "她記得【第三章〈終點〉】那一幕。")


class GenerationContextNoteScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="note-scope-author", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.user, title="渡河記")
        self.chapters = [
            Chapter.objects.create(book=self.book, order=order, title=title, content="")
            for order, title in enumerate(("出發", "渡河", "終點", "尾聲"), start=1)
        ]
        self.lead = Character.objects.create(book=self.book, name="林夏", role=Character.Role.LEAD, ai_notes=NOTES)

    def test_generation_context_only_carries_earlier_entries(self):
        text = book_context(self.book, self.chapters[1])
        self.assertIn("作者手寫：她怕水。", text)
        self.assertIn("第一章發生的事。", text)
        self.assertIn("對不到章節的條目。", text)
        self.assertNotIn("第二章發生的事。", text)
        self.assertNotIn("第三章發生的事。", text)
        self.assertIn(HEADING, text)

    def test_the_last_chapter_still_sees_every_entry(self):
        text = book_context(self.book, self.chapters[3])
        self.assertIn(NOTES, text)

    def test_heading_is_omitted_when_nothing_is_left(self):
        Character.objects.filter(pk=self.lead.pk).update(
            ai_notes="【第一章〈出發〉】\n第一章發生的事。\n\n【第二章〈渡河〉】\n第二章發生的事。",
        )
        text = book_context(self.book, self.chapters[0])
        self.assertIn("【主角】林夏", text)
        self.assertNotIn(HEADING, text)
        self.assertNotIn("發生的事", text)

    def test_generation_and_expansion_messages_use_the_filtered_notes(self):
        chapter = self.chapters[0]
        for messages in (
            generation_messages(self.book, chapter, 8000),
            expansion_messages(self.book, chapter, 8000),
        ):
            self.assertNotIn("第一章發生的事。", messages[-1]["content"])
            self.assertIn("作者手寫：她怕水。", messages[-1]["content"])

    def test_stored_notes_and_the_progress_check_are_untouched(self):
        book_context(self.book, self.chapters[0])
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, NOTES)
        characters = chapter_characters(self.book, self.chapters[0])
        messages = character_ai_note_messages(self.book, self.chapters[0], characters)
        self.assertIn(NOTES, messages[-1]["content"])

    def test_length_limit_counts_the_notes_actually_sent(self):
        later = "【第三章〈終點〉】\n" + "後來才發生的長篇經歷。" * 400
        Character.objects.filter(pk=self.lead.pk).update(ai_notes="作者手寫：她怕水。\n\n" + later)
        full = Character.objects.get(pk=self.lead.pk).as_prompt()
        with patch.object(context, "CHARACTER_CONTEXT_LIMIT", len(full) - 1):
            # 重生第一章：後面章節的長條目不送，角色放得進上限，也會被列入生成後的註記檢查。
            self.assertEqual(chapter_characters(self.book, self.chapters[0]), [self.lead])
            self.assertIn("作者手寫：她怕水。", book_context(self.book, self.chapters[0]))
            # 寫第四章：整段註記都要送，超過上限就兩邊一致地不帶。
            self.assertEqual(chapter_characters(self.book, self.chapters[3]), [])
            self.assertNotIn("林夏", book_context(self.book, self.chapters[3]))

    def test_a_lead_over_the_limit_does_not_push_out_the_other_characters(self):
        Character.objects.filter(pk=self.lead.pk).update(ai_notes="", profile="主角的長篇設定。" * 60)
        other = Character.objects.create(book=self.book, name="阿滿", profile="渡船的人。")
        with patch.object(context, "CHARACTER_CONTEXT_LIMIT", len(other.as_prompt()) + 10):
            self.assertEqual(chapter_characters(self.book, self.chapters[0]), [other])
            text = book_context(self.book, self.chapters[0])
        self.assertIn("阿滿", text)
        self.assertNotIn("林夏", text)
