"""內容表單重整不能解除擁有者、父作品與生成中的編輯鎖。"""
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from core.testing import save_in_admin

from .models import Book, Chapter, Character, Genre, LlmModel, Prop
from .utils import count_chars


class ContentAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="content-admin", password=None)
        cls.book = Book.objects.create(owner=cls.root, title="會員作品")
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="既有章名")
        cls.character = Character.objects.create(book=cls.book, name="角色")
        cls.prop = Prop.objects.create(book=cls.book, name="物件")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.root)
        self.request = RequestFactory().get("/admin/")
        self.request.user = self.root

    def test_established_ownership_and_parent_fields_remain_readonly(self):
        for obj, field in ((self.book, "owner"), (self.chapter, "book"), (self.character, "book"), (self.prop, "book")):
            with self.subTest(model=type(obj).__name__):
                model_admin = admin.site._registry[type(obj)]
                self.assertNotIn(field, model_admin.get_form(self.request, obj).base_fields)
                self.assertFalse(model_admin.has_delete_permission(self.request, obj))

    def test_generating_chapter_ignores_forged_content_and_identity_changes(self):
        self.chapter.status = Chapter.Status.GENERATING
        self.chapter.content = "生成前稿件"
        self.chapter.save()
        response = self.client.post(
            reverse("admin:books_chapter_change", args=[self.chapter.pk]),
            {"title": "竄改章名", "order": 9, "prompt": "竄改提示", "content": "竄改正文"},
        )
        self.assertEqual(response.status_code, 302)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.GENERATING)
        self.assertEqual(self.chapter.title, "既有章名")
        self.assertEqual(self.chapter.order, 1)
        self.assertEqual(self.chapter.prompt, "")
        self.assertEqual(self.chapter.content, "生成前稿件")

    def test_editable_chapter_content_updates_word_count_and_state(self):
        response = self.client.post(
            reverse("admin:books_chapter_change", args=[self.chapter.pk]),
            {"title": "既有章名", "order": 1, "prompt": "", "content": "人工修訂正文。"},
        )
        self.assertEqual(response.status_code, 302)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.word_count, count_chars("人工修訂正文。"))
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_character_and_prop_pages_offer_only_their_own_chapters(self):
        """出場章節與工作台同一條規則：只能選同一部作品的章節；別的作品變多，頁面也不會跟著變慢。"""
        other = Book.objects.create(owner=self.root, title="另一部作品")
        pages = [reverse(f"admin:books_{obj._meta.model_name}_change", args=[obj.pk])
                 for obj in (self.character, self.prop)]

        def measure():
            counts = []
            for page in pages:
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(page)
                self.assertContains(response, str(self.chapter))
                self.assertNotContains(response, "另一部作品")
                counts.append(len(queries))
            return counts

        foreign = Chapter.objects.create(book=other, order=1, title="別處的章名")
        measure()   # 先讓設定與內容型別的快取就位，之後的查詢數才可比
        before = measure()
        for order in range(2, 7):
            Chapter.objects.create(book=other, order=order)
        Chapter.objects.create(book=self.book, order=2, title="第二章名")
        self.assertEqual(measure(), before)

        form = admin.site._registry[Character].get_form(self.request, self.character)
        chapters = form.base_fields["chapters"].queryset
        self.assertTrue(chapters.filter(pk=self.chapter.pk).exists())
        self.assertFalse(chapters.filter(pk=foreign.pk).exists())

    def test_book_list_counts_chapters_without_joining_them(self):
        Chapter.objects.create(book=self.book, order=2, status=Chapter.Status.DONE, word_count=1200)
        Chapter.objects.create(book=self.book, order=3, status=Chapter.Status.DONE, word_count=34)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("admin:books_book_changelist"))
        self.assertContains(response, '<td class="field-chapter_progress">2/3</td>', html=True)
        self.assertContains(response, '<td class="field-total_words_display">1,234</td>', html=True)
        for query in queries:
            self.assertNotIn('JOIN "books_chapter"', query["sql"])


class ConcurrentEditTests(TestCase):
    """後台只寫管理員改過的欄位：頁面打開之後，作者、生成流程與背景註記寫進去的內容都要留著。"""

    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="content-admin", password=None)
        cls.book = Book.objects.create(owner=cls.root, title="會員作品", blurb="原本的\n兩行簡介")
        cls.chapter = Chapter.objects.create(
            book=cls.book, order=1, title="既有章名", prompt="提示一\n提示二", content="第一段。\n\n第二段。",
            word_count=8, status=Chapter.Status.DONE,
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.root)

    def elsewhere(self, obj, **values):
        """別的請求直接寫進資料庫；後台手上的那份還是舊的。"""
        return lambda: type(obj).objects.filter(pk=obj.pk).update(**values)

    def test_a_chapter_regenerated_while_the_page_was_open_keeps_its_new_text(self):
        """只改章名就送出：頁面上那份舊正文不能蓋掉剛生成的新正文。"""
        regenerated = {"content": "全新的一段。\n\n又一段。", "word_count": 10}
        response = save_in_admin(
            self.client, self.chapter, title="後台改的章名", while_open=self.elsewhere(self.chapter, **regenerated),
        )
        self.assertRedirects(response, reverse("admin:books_chapter_changelist"))
        self.assertEqual(self.chapter.title, "後台改的章名")
        self.assertEqual({name: getattr(self.chapter, name) for name in regenerated}, regenerated)
        self.assertEqual(LogEntry.objects.get().get_change_message(), "章名 已修改。")

    def test_a_generation_that_finishes_while_saving_is_not_undone(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        finished = {"content": "剛生成完的正文", "word_count": 7, "status": Chapter.Status.DONE}
        save_in_admin(self.client, self.chapter, while_saving=self.elsewhere(self.chapter, **finished))
        self.assertEqual({name: getattr(self.chapter, name) for name in finished}, finished)

    def test_renaming_a_chapter_does_not_cancel_a_generation_that_just_started(self):
        started = {"status": Chapter.Status.GENERATING, "prior_status": Chapter.Status.DONE}
        save_in_admin(self.client, self.chapter, title="後台改的章名", while_saving=self.elsewhere(self.chapter, **started))
        self.assertEqual(self.chapter.title, "後台改的章名")
        self.assertEqual({name: getattr(self.chapter, name) for name in started}, started)

    def test_editing_the_text_refreshes_word_count_status_and_time(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.DRAFT)
        before = self.chapter.updated_at
        save_in_admin(self.client, self.chapter, content="修訂後的\n正文")
        self.assertEqual(
            (self.chapter.content, self.chapter.word_count, self.chapter.status, self.chapter.prompt),
            ("修訂後的\n正文", 6, Chapter.Status.DONE, "提示一\n提示二"),
        )
        self.assertGreater(self.chapter.updated_at, before)

    def test_text_can_still_be_emptied(self):
        save_in_admin(self.client, self.chapter, content="", prompt="")
        self.assertEqual(
            (self.chapter.content, self.chapter.word_count, self.chapter.status, self.chapter.prompt),
            ("", 0, Chapter.Status.DRAFT, ""),
        )

    def test_books_characters_and_props_keep_what_their_author_wrote_meanwhile(self):
        cases = (
            (self.book, {"title": "後台更正"}, {"blurb": "作者剛改的\n簡介", "is_public": True}),
            (Character.objects.create(book=self.book, name="角色", ai_notes="第一章\n初登場"), {"sort_order": 5},
             {"ai_notes": "第一章\n初登場\n第二章\n剛整理的註記", "profile": "作者剛補的設定"}),
            (Prop.objects.create(book=self.book, name="物件", profile="原本\n設定"), {"sort_order": 5},
             {"profile": "作者剛改的\n設定"}),
        )
        for obj, edited, written in cases:
            for moment in ("while_open", "while_saving"):
                with self.subTest(model=type(obj).__name__, moment=moment):
                    save_in_admin(self.client, obj, **edited, **{moment: self.elsewhere(obj, **written)})
                    self.assertEqual(
                        {name: getattr(obj, name) for name in (*edited, *written)}, {**edited, **written},
                    )
                type(obj).objects.filter(pk=obj.pk).update(**{name: type(getattr(obj, name))() for name in written})

    def test_relations_their_author_changed_meanwhile_are_kept(self):
        """分類、模型與出場章節也一樣：沒動過就不寫回，真的改了才寫。"""
        first, second = Genre.objects.create(name="甲類"), Genre.objects.create(name="乙類")
        model = LlmModel.objects.create(name="模型一", openrouter_id="test/one", rate_per_kchars=1)
        Book.objects.filter(pk=self.book.pk).update(genre=first)
        save_in_admin(
            self.client, self.book, title="後台更正", while_open=self.elsewhere(self.book, genre=second, default_model=model),
        )
        self.assertEqual((self.book.title, self.book.genre, self.book.default_model), ("後台更正", second, model))
        save_in_admin(self.client, self.book, genre=first.pk)
        self.assertEqual((self.book.genre, self.book.default_model), (first, model))

        later = Chapter.objects.create(book=self.book, order=2)
        for part in (Character.objects.create(book=self.book, name="角色"), Prop.objects.create(book=self.book, name="物件")):
            with self.subTest(model=type(part).__name__):
                for chosen in ([self.chapter, later], [later], []):
                    save_in_admin(self.client, part, sort_order=5, while_open=lambda: part.chapters.set(chosen))
                    self.assertEqual((part.sort_order, list(part.chapters.all())), (5, chosen))
                save_in_admin(self.client, part, chapters=[self.chapter.pk])
                self.assertEqual(list(part.chapters.all()), [self.chapter])

    def test_blank_lines_and_indentation_around_the_text_are_saved_as_typed(self):
        """只動頭尾的空行或第一段的全形縮排也是修改；改中段時，第一段的縮排要留著。"""
        for before, after in (
            ("\n\n　　第一段。\n第二段。\n\n", "　　第一段。\n第二段。"),
            ("第一段。", "　　第一段。"),
            ("　　第一段。\n第二段。", "　　第一段。\n改過的第二段。"),
        ):
            with self.subTest(after=after):
                Chapter.objects.filter(pk=self.chapter.pk).update(content=before)
                save_in_admin(self.client, self.chapter, content=after)
                self.assertEqual(self.chapter.content, after)

    def test_a_part_that_appears_in_hundreds_of_chapters_can_still_be_saved(self):
        """原值另外帶一份，但不能一章一格：長篇作品會超過單次送出的欄位數上限（1,000）。"""
        chapters = Chapter.objects.bulk_create([Chapter(book=self.book, order=order) for order in range(2, 702)])
        part = Character.objects.create(book=self.book, name="長篇角色")
        part.chapters.set(chapters)
        response = save_in_admin(self.client, part, sort_order=5)
        self.assertRedirects(response, reverse("admin:books_character_changelist"))
        self.assertEqual((part.sort_order, part.chapters.count()), (5, 700))
