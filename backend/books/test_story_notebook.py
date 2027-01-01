"""長篇工具的作者資料、手動寫作統計與跨作品隔離。測試不呼叫模型。"""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from .duplication import duplicate_book
from .models import Book, Chapter, Character
from .recap_models import ChapterRecap, content_fingerprint
from .revisions import content_version
from .story_models import CharacterLink, StoryThread, WritingDay


class StoryNotebookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(username="notebook-author", birth_date="1990-01-01")
        cls.outsider = User.objects.create_user(username="notebook-reader", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="河邊的書店", is_public=True, daily_goal=300)
        cls.other = Book.objects.create(owner=cls.author, title="另一本")
        cls.first = Chapter.objects.create(book=cls.book, order=1, volume="序卷", title="找店", status="done",
                                           content="朝霧", word_count=2)
        cls.second = Chapter.objects.create(book=cls.book, order=2, title="尋人", status="done",
                                            content="暮雨", word_count=2)
        cls.foreign = Chapter.objects.create(book=cls.other, order=1, title="外書章節")
        cls.lead = Character.objects.create(book=cls.book, role="lead", name="南風",
                                            ai_notes=f"【{cls.first.prompt_no}〈找店〉】\n收到店主的信")
        cls.friend = Character.objects.create(book=cls.book, role="main", name="小玉")
        cls.person = Character.objects.create(book=cls.other, role="lead", name="外書主角")
        cls.url = reverse("books:story_tools", args=[cls.book.pk])

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)

    def submit(self, section, action, **data):
        url = self.url + f"?section={section}"
        response = self.client.post(url, {"action": action, **data})
        self.assertRedirects(response, url, fetch_redirect_response=False)

    def test_cast_links_are_directional_editable_and_scoped_to_current_book(self):
        self.submit("cast", "link", source=self.lead.pk, target=self.friend.pk, label=" 兄妹 ")
        link = CharacterLink.objects.get()
        self.assertEqual(link.label, "兄妹")
        self.submit("cast", "link", source=self.lead.pk, target=self.friend.pk, label="摯友")
        self.assertEqual(CharacterLink.objects.get().label, "摯友")
        for person, other, outgoing in ((self.lead, self.friend, True), (self.friend, self.lead, False)):
            response = self.client.get(self.url, {"section": "cast", "person": person.pk})
            self.assertContains(response, "摯友")
            self.assertNotContains(response, self.person.name)
            self.assertEqual(response.context["focus"], person)
            self.assertEqual(response.context["graph"], [{"link": link, "out": outgoing, "other": other}])
        self.submit("cast", "unlink", id=link.pk)
        self.assertFalse(CharacterLink.objects.exists())
        for source, target, label in (
            (self.lead, self.lead, "自己"), (self.lead, self.friend, " "), (self.lead, self.friend, "字" * 41),
        ):
            self.submit("cast", "link", source=source.pk, target=target.pk, label=label)
            self.assertFalse(CharacterLink.objects.exists())

    def test_timeline_prioritizes_notes_and_only_uses_matching_current_recap_lines(self):
        self.friend.chapters.add(self.second)
        ChapterRecap.objects.create(chapter=self.first, summary="摘要", state="南風：尚未收到信",
                                    source_fingerprint=content_fingerprint(self.first.content))
        recap = ChapterRecap.objects.create(chapter=self.second, summary="摘要", state="南風：離開\n小玉：留下",
                                            source_fingerprint=content_fingerprint(self.second.content))

        def timeline(person):
            response = self.client.get(self.url, {"section": "cast", "person": person.pk})
            return [(row["chapter"].pk, row["note"]) for row in response.context["timeline"]]

        self.assertEqual(timeline(self.lead), [(self.first.pk, "收到店主的信"), (self.second.pk, "南風：離開")])
        self.assertEqual(timeline(self.friend), [(self.second.pk, "小玉：留下")])
        recap.source_fingerprint = content_fingerprint("這是過期摘要")
        recap.save(update_fields=["source_fingerprint"])
        self.assertEqual(timeline(self.friend), [(self.second.pk, None)])

    def test_thread_lifecycle_rejects_duplicates_and_keeps_unassigned_threads(self):
        self.submit("threads", "thread", text=" 來信人是誰 ", chapter=self.first.pk)
        thread = self.book.threads.get()
        self.assertEqual((thread.text, thread.chapter, thread.resolved), ("來信人是誰", self.first, False))
        for invalid in (thread.text, " ", "文" * 401):
            self.submit("threads", "thread", text=invalid, chapter=self.second.pk)
            self.assertEqual(self.book.threads.count(), 1)
        self.submit("threads", "thread", text="未指定章節")
        self.submit("threads", "resolve", id=thread.pk)
        response = self.client.get(self.url, {"section": "threads"})
        self.assertContains(response, "<s>來信人是誰</s>")
        self.assertEqual([t.resolved for t in response.context["threads"]], [False, True])
        self.submit("threads", "reopen", id=thread.pk)
        thread.refresh_from_db()
        self.assertFalse(thread.resolved)
        self.submit("threads", "remove", id=thread.pk)
        self.assertIsNone(self.book.threads.get().chapter)

    def test_rejects_even_same_author_cross_book_foreign_keys(self):
        other = Character.objects.create(book=self.other, role="main", name="外書配角")
        link = CharacterLink.objects.create(source=self.person, target=other, label="老友")
        thread = StoryThread.objects.create(book=self.other, chapter=self.foreign, text="外書伏筆")
        for data in (
            {"action": "link", "source": self.lead.pk, "target": self.person.pk, "label": "交錯"},
            {"action": "link", "source": self.person.pk, "target": self.lead.pk, "label": "交錯"},
            {"action": "unlink", "id": link.pk}, {"action": "remove", "id": thread.pk},
            {"action": "resolve", "id": thread.pk}, {"action": "reopen", "id": thread.pk},
            {"action": "thread", "chapter": self.foreign.pk, "text": "外書章節"},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.assertEqual(CharacterLink.objects.get(), link)
        self.assertFalse(StoryThread.objects.get().resolved)
        self.assertNotContains(self.client.get(self.url, {"section": "threads"}), thread.text)
        self.assertNotContains(self.client.get(self.url, {"section": "cast", "person": self.person.pk}), self.person.name)

    def test_public_book_never_exposes_private_notebook_or_allows_other_users_to_edit(self):
        self.client.force_login(self.outsider)
        for section in ("threads", "cast", "stats"):
            self.assertEqual(self.client.get(self.url, {"section": section}).status_code, 404)
        for data in (
            {"action": "goal", "goal": 7}, {"action": "thread", "text": "新增"},
            {"action": "link", "source": self.lead.pk, "target": self.friend.pk, "label": "來客"},
        ):
            self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.book.refresh_from_db()
        self.assertEqual(self.book.daily_goal, 300)
        self.assertFalse(StoryThread.objects.exists())
        self.assertFalse(CharacterLink.objects.exists())
        self.client.logout()
        self.assertEqual(self.client.get(self.url, {"section": "stats"}).status_code, 302)

    def test_only_positive_deltas_from_successful_manual_saves_count_once_per_book_per_day(self):
        def patch(chapter, **data):
            url = reverse("api:chapter", args=[self.book.pk, chapter.pk])
            return self.client.patch(url, data, content_type="application/json")

        self.assertEqual(patch(self.first, title="改名").status_code, 200)
        self.assertFalse(WritingDay.objects.exists())
        old_version = content_version(self.first)
        self.assertEqual(patch(self.first, content="朝 霧\n散了", expected_content_version=old_version).status_code, 200)
        self.assertEqual(patch(self.first, content="朝 霧\n散了", expected_content_version=old_version).status_code, 200)
        self.assertEqual(patch(self.first, content="不要計入舊分頁稿", expected_content_version=old_version).status_code, 409)
        for chapter, content in ((self.first, "落日"), (self.first, "日落"), (self.second, "暮雨過後天晴")):
            self.assertEqual(patch(chapter, content=content).status_code, 200)
        record = WritingDay.objects.get()
        self.assertEqual((record.book, record.date, record.goal, record.words), (self.book, timezone.localdate(), 300, 6))

    def test_goal_update_only_affects_today_and_calendar_uses_last_28_local_days(self):
        today = timezone.localdate()
        for ago, words in ((28, 400), (27, 200), (0, 150)):
            WritingDay.objects.create(book=self.book, date=today - timedelta(days=ago), words=words, goal=200)
        WritingDay.objects.create(book=self.other, date=today, words=9000, goal=5)
        for value in ("0", "-1", "100001", "1e2", ""):
            self.submit("stats", "goal", goal=value)
            self.book.refresh_from_db()
            self.assertEqual(self.book.daily_goal, 300)
        self.submit("stats", "goal", goal=100)
        response = self.client.get(self.url, {"section": "stats"})
        self.assertEqual(response.context["book"].daily_goal, 100)
        days = response.context["days"]
        self.assertEqual(len(days), 28)
        self.assertEqual((days[0]["date"], days[0]["goal"]), (today - timedelta(days=27), 200))
        self.assertEqual((days[-1]["goal"], days[-1]["percent"]), (100, 150))
        self.assertEqual((response.context["total"], response.context["successes"]), (350, 2))
        self.assertEqual(self.other.writing_days.get().goal, 5)

    def test_duplicate_remaps_relationships_threads_and_chapters_without_copying_progress(self):
        CharacterLink.objects.create(source=self.lead, target=self.friend, label="結伴")
        self.book.threads.create(text="留信", chapter=self.first, resolved=True)
        self.book.threads.create(text="自由筆記")
        self.book.writing_days.create(date=timezone.localdate(), words=300, goal=300)
        copy = duplicate_book(self.book)
        self.assertFalse(copy.is_public)
        self.assertEqual(copy.daily_goal, self.book.daily_goal)
        self.assertFalse(copy.writing_days.exists())
        copied = CharacterLink.objects.get(source__book=copy)
        self.assertEqual((copied.source.name, copied.target.name, copied.label), ("南風", "小玉", "結伴"))
        self.assertEqual(copied.target.book, copy)
        thread = copy.threads.get(text="留信")
        self.assertTrue(thread.resolved)
        self.assertEqual((thread.chapter.book, thread.chapter.volume, thread.chapter.order), (copy, "序卷", 1))
        self.assertIsNone(copy.threads.get(text="自由筆記").chapter_id)
        thread.delete()
        copied.delete()
        self.assertEqual(self.book.threads.count(), 2)
        self.assertEqual(CharacterLink.objects.get().source.book, self.book)
