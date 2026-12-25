"""構想參考的正文連續性、長篇預算、固定查詢量與五筆輸出合約。"""
import json
from datetime import timedelta

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from core.models import SystemPrompt
from core.prompt_defaults import IDEAS_TEXT, PROMPT_IDEAS

from .idea_context import IDEA_CONTEXT_LIMIT, idea_story_context, idea_story_version
from .llm.contracts import LlmError
from .llm.ideas import build_idea_messages, parse_ideas
from .models import Book, Chapter, Character, Prop


class IdeaContextTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(username="ideas-context", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="霧港", global_prompt="港口不能使用火光")
        cls.previous = Chapter.objects.create(book=cls.book, order=1, title="前章", status="done", content="信已交給知夏，懷錶仍未上發條。")
        cls.target = Chapter.objects.create(book=cls.book, order=2, title="鐘樓", prompt="在鐘樓揭開信封", status="done", content="知夏進入鐘樓，得知船長失蹤。")
        cls.next = Chapter.objects.create(book=cls.book, order=3, title="下一章", prompt="原先打算登船", status="done", content="知夏決定留在鐘樓等待船長。")
        cls.lead = Character.objects.create(book=cls.book, name="知夏", role="lead", ai_notes="尚不知道船長的下落")
        cls.prop = Prop.objects.create(book=cls.book, name="潮汐懷錶", profile="只有退潮時才能走動")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_chapter_uses_actual_previous_current_and_following_facts_separately_from_plans(self):
        context = idea_story_context(self.book, self.target, "chapter")
        for fact in ("信已交給知夏", "知夏進入鐘樓", "決定留在鐘樓", "港口不能使用火光", "只有退潮時才能走動"):
            self.assertIn(fact, context)
        self.assertIn("後章規劃", context)
        self.assertIn("提示不等於正文事實", context)
        self.assertIn("原先打算登船", context)

    def test_character_and_prop_use_their_related_done_chapters_and_ignore_private_draft_as_canonical(self):
        self.lead.role = "main"
        self.lead.save(update_fields=["role"])
        secret = Chapter.objects.create(book=self.book, order=4, title="未寫章", prompt="尚未發生的規劃", content="草稿不能當已發生事實")
        for entity, scope in ((self.lead, "character"), (self.prop, "prop")):
            entity.chapters.set([self.previous, secret])
            context = idea_story_context(self.book, entity, scope)
            self.assertIn("信已交給知夏", context)
            self.assertIn("尚未發生的規劃", context)
            self.assertNotIn("草稿不能當已發生事實", context)
            self.assertNotIn("知夏決定留在鐘樓", context)

    def test_lead_uses_all_chapters_even_with_legacy_explicit_assignments(self):
        self.lead.chapters.add(self.previous)
        context = idea_story_context(self.book, self.lead, "character")
        self.assertIn("知夏決定留在鐘樓", context)
        self.assertIn("原先打算登船", context)

    def test_chapter_only_includes_appearing_entities_and_always_includes_lead(self):
        absent = Character.objects.create(book=self.book, name="遠方守衛", profile="不該出現的設定")
        absent.chapters.add(self.previous)
        self.lead.chapters.add(self.previous)
        absent_prop = Prop.objects.create(book=self.book, name="船上秘密物件")
        absent_prop.chapters.add(self.previous)
        context = idea_story_context(self.book, self.target, "chapter")
        self.assertIn("知夏", context)
        self.assertIn("潮汐懷錶", context)
        self.assertNotIn("遠方守衛", context)
        self.assertNotIn("船上秘密物件", context)

    def test_nearest_previous_chapter_is_preserved_for_long_books_not_only_earliest_chapters(self):
        Chapter.objects.bulk_create([
            Chapter(book=self.book, order=n, title=f"章節{n}", prompt=f"情節{n}", status="done", content=f"實際正文{n}")
            for n in range(4, 105)
        ])
        late = Chapter.objects.get(book=self.book, order=100)
        context = idea_story_context(self.book, late, "chapter")
        self.assertIn("實際正文99", context)
        self.assertIn("實際正文100", context)
        self.assertIn("情節101", context)
        self.assertNotIn("情節4\n", context)

    def test_large_texts_share_one_budget_and_author_instruction_is_never_truncated(self):
        self.book.global_prompt = "全局規則" * 10_000
        self.target.prompt = "本章要求" * 10_000
        self.next.prompt = "後章必須銜接的新約定" + "未來規劃" * 1000
        self.next.save(update_fields=["prompt"])
        Chapter.objects.filter(pk=self.previous.pk).update(content="正文細節" * 50_000 + "前章最後的新線索")
        for n in range(26):
            character = Character.objects.create(book=self.book, name=f"人物{n}", profile="人物設定" * 3000, ai_notes="角色進程" * 3000)
            character.prompt_details.create(label="細節", value="具體設定" * 1000)
        context = idea_story_context(self.book, self.target, "chapter")
        self.assertLessEqual(len(context), IDEA_CONTEXT_LIMIT)
        self.assertIn("前章最後的新線索", context)
        self.assertIn("後章必須銜接的新約定", context)
        instruction = "構想😀\n" * 2300
        messages = build_idea_messages(self.book, self.target, "chapter", instruction)
        self.assertIn(instruction, messages[1]["content"])

    def test_related_query_count_does_not_grow_with_book_size(self):
        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                context = idea_story_context(self.book, self.target, "chapter")
            self.assertIn("信已交給知夏", context)
            return len(queries)
        small = count_queries()
        Character.objects.bulk_create([Character(book=self.book, name=f"路人{i}") for i in range(100)])
        Prop.objects.bulk_create([Prop(book=self.book, name=f"物件{i}") for i in range(100)])
        Chapter.objects.bulk_create([Chapter(book=self.book, order=i, title=f"第{i}章") for i in range(4, 104)])
        self.assertEqual(count_queries(), small)
        self.assertLessEqual(small, 12)

    def test_version_changes_for_old_entity_edits_and_reordering(self):
        original = idea_story_version(self.book)
        self.lead.summary = "新的個性"
        self.lead.save(update_fields=["summary", "updated_at"])
        changed = idea_story_version(self.book)
        self.assertNotEqual(original, changed)
        Character.objects.filter(pk=self.lead.pk).update(sort_order=9)
        self.assertNotEqual(changed, idea_story_version(self.book))

    def test_refreshing_a_generation_claim_does_not_change_the_version(self):
        """另一章生成途中每分鐘只更新時間；開始、寫完、途中改提示與再生成一次仍要讓構想過期。"""
        chapters = Chapter.objects.filter(pk=self.previous.pk)
        before = idea_story_version(self.book)
        chapters.update(status=Chapter.Status.GENERATING, generation_token="first", updated_at=timezone.now())
        claimed = idea_story_version(self.book)
        self.assertNotEqual(claimed, before)
        chapters.update(updated_at=timezone.now() + timedelta(minutes=1))
        self.assertEqual(idea_story_version(self.book), claimed)
        for change in ({"prompt": "途中改了提示"}, {"title": "途中改了章名"}, {"generation_token": "second"}):
            with self.subTest(change=change):
                current = idea_story_version(self.book)
                chapters.update(**change)
                self.assertNotEqual(idea_story_version(self.book), current)
        chapters.update(status=Chapter.Status.DONE, updated_at=timezone.now() + timedelta(minutes=2))
        finished = idea_story_version(self.book)
        self.assertNotEqual(finished, claimed)
        self.assertNotEqual(finished, before)

    def test_system_prompt_can_be_edited_in_backend_and_has_safe_nonempty_fallback(self):
        SystemPrompt.objects.update_or_create(key=PROMPT_IDEAS, defaults={"name": "構想", "text": "自訂五個構想格式"})
        cache.delete("core.system_prompts")
        self.assertEqual(build_idea_messages(self.book, self.book, "global", "")[0]["content"], "自訂五個構想格式")
        SystemPrompt.objects.filter(key=PROMPT_IDEAS).update(text="")
        cache.delete("core.system_prompts")
        self.assertEqual(build_idea_messages(self.book, self.book, "global", "")[0]["content"], IDEAS_TEXT)

    def test_parse_requires_five_unique_complete_typed_ideas_without_truncating_content(self):
        rows = [{"title": f"構想{i}", "text": f"方向{i}😀\n保留細節", "reason": "呼應已提供的設定"} for i in range(5)]
        self.assertEqual(parse_ideas("```json\n" + json.dumps({"ideas": rows}) + "\n```"), rows)
        bad = [None, {"ideas": rows[:4]}, {"ideas": rows + rows[:1]}, {"ideas": rows[:4] + rows[:1]},
               {"ideas": [*rows[:4], {**rows[4], "text": 1}]},
               {"ideas": [*rows[:4], {**rows[4], "reason": ""}]},
               {"ideas": [*rows[:4], {**rows[4], "text": "長" * 1201}]}]
        for payload in bad:
            with self.subTest(payload=str(payload)[:100]), self.assertRaises(LlmError) as error:
                parse_ideas(json.dumps(payload))
            self.assertEqual(error.exception.text_key, "ideas.invalid")
