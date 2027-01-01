"""長篇生成脈絡的查詢與輸出必須同時符合預期。"""
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from accounts.models import User

from .application.generation.plan import plan_generation
from .assignments import cards_with_assignments
from .llm.context import chapters_context, generation_character_blocks, props_context
from .models import Book, Chapter, Character, LlmModel, Prop


class GenerationContextTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        author = User.objects.create_user("author", birth_date="1990-01-01")
        model = LlmModel.objects.create(name="測試", openrouter_id="test/model")
        cls.book = Book.objects.create(owner=author, title="海灣", default_model=model)
        cls.first = cls.book.chapters.create(title="晨", order=1)
        cls.current = cls.book.chapters.create(title="暮", order=2)
        cls.current.prompt_details.create(label="行程", value="小風帶老李出海")

    def test_generation_matches_studio_without_loading_unrelated_characters(self):
        self.book.characters.create(name="主角", role=Character.Role.LEAD).chapters.add(self.first)
        self.book.characters.create(name="老李").chapters.add(self.first)
        self.book.characters.create(name="小風")
        self.book.characters.create(name="船長").chapters.add(self.first, self.current)
        self.book.characters.create(name="鄰居")
        prefetched = list(self.book.characters.prefetch_related("chapters", "prompt_details"))
        with patch.object(Chapter, "from_db", wraps=Chapter.from_db) as load, self.assertNumQueries(3):
            studio = cards_with_assignments(self.book.characters)
        load.assert_not_called()
        chapter = self.book.chapters.prefetch_related("prompt_details").get(pk=self.current.pk)

        for smart, names in [(False, ["主角", "小風", "船長", "鄰居"]), (True, ["主角", "小風", "船長"])]:
            self.book.smart_context = smart
            with self.subTest(smart=smart):
                with self.assertNumQueries(0):
                    expected = generation_character_blocks(self.book, chapter, prefetched)
                    self.assertEqual(generation_character_blocks(self.book, chapter, studio), expected)
                with patch.object(Character, "from_db", wraps=Character.from_db) as load, self.assertNumQueries(2):
                    actual = generation_character_blocks(self.book, chapter)
                self.assertEqual(load.call_count, 4)
                self.assertEqual(actual, expected)
                self.assertEqual([person.name for person, _ in actual], names)

    def test_props_filter_by_chapter_and_exclusion_before_loading(self):
        self.book.props.create(name="雨傘").chapters.add(self.first)
        self.book.props.create(name="木舟").chapters.add(self.first, self.current)
        self.book.props.create(name="星圖")
        exclude = self.book.props.create(name="望遠鏡")
        with patch.object(Prop, "from_db", wraps=Prop.from_db) as load, self.assertNumQueries(2):
            text = props_context(self.book, chapter=self.current, exclude=exclude)
        self.assertEqual(load.call_count, 2)
        self.assertIn("木舟", text)
        self.assertIn("星圖", text)
        self.assertNotIn("雨傘", text)
        self.assertNotIn("望遠鏡", text)
        with self.assertNumQueries(2):
            self.assertIn("雨傘", props_context(self.book))

    def test_smart_generation_shares_one_read_of_chapter_details(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.book.smart_context = True
        self.current.book = self.book
        request = RequestFactory().post("/", {}, content_type="application/json")
        with CaptureQueriesContext(connection) as queries:
            brief = plan_generation(request, self.current, preview=True).brief()
        self.assertIn("小風帶老李出海", str(brief.messages))
        self.assertEqual(sum('FROM "books_chapterpromptdetail"' in q["sql"] for q in queries), 1)

    def test_prompt_budget_stops_formatting_but_preserves_the_full_outline(self):
        self.book.chapters.update(prompt="海" * 1500)
        Chapter.objects.bulk_create([
            Chapter(book=self.book, title=f"航程{i}", order=i, prompt="浪" * 1500) for i in range(3, 20)
        ])
        with patch.object(Chapter, "prompt_text", autospec=True, side_effect=Chapter.prompt_text) as render:
            text = chapters_context(self.book)
        self.assertEqual(render.call_count, 7)  # 六筆各 1,201 字，第七筆超出 8,000 字額度。
        self.assertIn("航程19", text)
        self.assertNotIn("航程7〉\n浪", text)
