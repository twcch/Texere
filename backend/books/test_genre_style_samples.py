"""分類預設範文：作者沒有範文時改帶分類範文、上限、後台驗證與權限。"""
from django.contrib import admin as django_admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User
from books import services
from books.models import Book, Chapter, Genre
from books.sample_models import GenreStyleSample, StyleSample
from books.samples import (
    GENRE_SAMPLE_HEADING,
    MAX_SAMPLE_CHARS,
    MAX_SAMPLES_PER_BOOK,
    SAMPLE_CLIPPED,
    SAMPLE_CLOSING,
    SAMPLE_CONTEXT_LIMIT,
    SAMPLE_REMINDER,
    style_sample_context,
    style_sample_stats,
)
from core import prompt_defaults

GENRE_HEADING = "參考範文（本分類的預設文風範例，非作者提供，共 {count} 篇）："
BOOK_HEADING = "參考範文（作者提供的文風範例，共 {count} 篇）："


class GenreSampleFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="genre-sample-author", birth_date="1990-01-01")
        cls.fantasy = Genre.objects.create(name="奇幻")
        cls.mystery = Genre.objects.create(name="推理")
        cls.adult = Genre.objects.create(name="18禁")
        cls.book = Book.objects.create(owner=cls.user, title="分類範文測試", genre=cls.fantasy)
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="開場")


class GenreSampleContextTests(GenreSampleFixtureMixin, TestCase):
    def test_heading_wording(self):
        self.assertEqual(GENRE_SAMPLE_HEADING, GENRE_HEADING)

    def test_book_without_samples_uses_the_genre_samples_with_a_genre_heading(self):
        GenreStyleSample.objects.create(genre=self.fantasy, title="霧港", focus="短句開段", content="分類範文一。")
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文二。")
        context = style_sample_context(self.book)
        self.assertTrue(context.startswith(GENRE_HEADING.format(count=2) + "請學習範文的敘事視角與人稱"))
        self.assertNotIn("作者提供的文風範例", context)
        self.assertLess(
            context.index("〔範文一〕《霧港》（想學的重點：短句開段）\n分類範文一。"),
            context.index("〔範文二〕\n分類範文二。"),
        )
        self.assertTrue(context.endswith(SAMPLE_CLOSING))

    def test_book_samples_win_over_genre_samples(self):
        StyleSample.objects.create(book=self.book, content="作者的範文。")
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文。")
        context = style_sample_context(self.book)
        self.assertTrue(context.startswith(BOOK_HEADING.format(count=1)))
        self.assertIn("作者的範文。", context)
        self.assertNotIn("分類範文。", context)
        self.assertNotIn("本分類的預設文風範例", context)

    def test_only_inactive_book_samples_still_fall_back_to_the_genre(self):
        StyleSample.objects.create(book=self.book, content="停用的作者範文。", is_active=False)
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文。")
        context = style_sample_context(self.book)
        self.assertTrue(context.startswith(GENRE_HEADING.format(count=1)))
        self.assertIn("分類範文。", context)
        self.assertNotIn("停用的作者範文", context)

    def test_inactive_genre_samples_and_other_genres_are_never_used(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="停用的分類範文。", is_active=False)
        GenreStyleSample.objects.create(genre=self.mystery, content="推理的分類範文。")
        self.assertEqual(style_sample_context(self.book), "")
        GenreStyleSample.objects.create(genre=self.fantasy, content="啟用的分類範文。")
        context = style_sample_context(self.book)
        self.assertIn("啟用的分類範文。", context)
        self.assertNotIn("停用的分類範文", context)
        self.assertNotIn("推理的分類範文", context)

    def test_book_without_genre_gets_nothing_in_one_query(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文。")
        book = Book.objects.create(owner=self.user, title="無分類")
        with self.assertNumQueries(1):
            self.assertEqual(style_sample_context(book), "")

    def test_fallback_costs_one_extra_query(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文。")
        with self.assertNumQueries(2):
            self.assertIn("分類範文。", style_sample_context(self.book))

    def test_defensive_limits_apply_to_genre_samples(self):
        # 後台儲存時已擋下超量；這裡模擬繞過表單的寫入，組提示時仍守住篇數與單篇上限。
        GenreStyleSample.objects.create(genre=self.fantasy, content="嚕" * (MAX_SAMPLE_CHARS + 10))
        context = style_sample_context(self.book)
        self.assertIn("嚕" * MAX_SAMPLE_CHARS + SAMPLE_CLIPPED, context)
        self.assertEqual(context.count("嚕"), MAX_SAMPLE_CHARS)
        GenreStyleSample.objects.all().delete()
        for index in range(MAX_SAMPLES_PER_BOOK + 1):
            GenreStyleSample.objects.create(genre=self.fantasy, content=f"第{index}篇。")
        context = style_sample_context(self.book)
        self.assertTrue(context.startswith(GENRE_HEADING.format(count=MAX_SAMPLES_PER_BOOK)))
        self.assertIn("（另有 1 篇範文因篇數或長度上限未附上。）", context)

    def test_generation_and_expansion_carry_the_genre_samples_and_the_reminder(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文正文。")
        message = services.generation_messages(self.book, self.chapter, 3000)[-1]["content"]
        self.assertEqual(message.index(GENRE_HEADING.format(count=1)), 0)
        self.assertLess(message.index(SAMPLE_CLOSING), message.index("書名：《分類範文測試》"))
        reminder = message.index(SAMPLE_REMINDER)
        self.assertLess(message.index("現在請撰寫"), reminder)
        self.assertLess(reminder, message.index("篇幅：至少 3000 字"))

        Chapter.objects.filter(pk=self.chapter.pk).update(content="原文。", status=Chapter.Status.DONE)
        self.chapter.refresh_from_db()
        message = services.expansion_messages(self.book, self.chapter, 4000)[-1]["content"]
        self.assertEqual(message.index(GENRE_HEADING.format(count=1)), 0)
        self.assertLess(message.index("請整章擴寫加長"), message.index(SAMPLE_REMINDER))
        self.assertLess(message.index(SAMPLE_REMINDER), message.index("擴寫後的篇幅"))

    def test_adult_book_gets_genre_samples_then_sample_reminder_then_adult_reminder(self):
        GenreStyleSample.objects.create(genre=self.adult, content="成人分類範文。")
        book = Book.objects.create(owner=self.user, title="成人新書", genre=self.adult)
        chapter = Chapter.objects.create(book=book, order=1, title="開端")
        message = services.generation_messages(book, chapter, 8000)[-1]["content"]
        self.assertEqual(message.index(GENRE_HEADING.format(count=1)), 0)
        sample_reminder = message.index(SAMPLE_REMINDER)
        adult_reminder = message.index(prompt_defaults.GENERATE_ADULT_REMINDER_TEXT)
        self.assertLess(sample_reminder, adult_reminder)
        self.assertLess(adult_reminder, message.index("篇幅：至少 8000 字"))

    def test_stats_only_count_the_authors_own_samples(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="分類範文。")
        self.assertEqual(style_sample_stats(self.book), {"count": 0, "chars": 0})


class GenreSampleAdminTests(GenreSampleFixtureMixin, TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser(username="genre-root", password="x", birth_date="1980-01-01")
        self.client.force_login(self.root)
        self.add_url = reverse("admin:books_genrestylesample_add")

    def post(self, url, **data):
        payload = {"genre": self.fantasy.pk, "title": "", "focus": "", "content": "範文。", "is_active": "on"}
        payload.update(data)
        if payload.get("is_active") is None:
            payload.pop("is_active")
        return self.client.post(url, payload)

    def test_admin_paths(self):
        self.assertEqual(reverse("admin:books_genrestylesample_changelist"), "/admin/books/genrestylesample/")
        self.assertEqual(self.add_url, "/admin/books/genrestylesample/add/")
        self.assertEqual(self.client.get(self.add_url).status_code, 200)

    def test_superuser_can_add_change_and_delete(self):
        response = self.post(self.add_url, title="霧港", focus="短句", content="新的分類範文。")
        self.assertEqual(response.status_code, 302)
        sample = GenreStyleSample.objects.get()
        self.assertEqual((sample.genre, sample.title, sample.focus, sample.content, sample.is_active),
                         (self.fantasy, "霧港", "短句", "新的分類範文。", True))
        self.assertContains(self.client.get(reverse("admin:books_genrestylesample_changelist")), "新的分類範文")
        model_admin = django_admin.site._registry[GenreStyleSample]
        request = RequestFactory().get("/admin/")
        request.user = self.root
        self.assertTrue(model_admin.has_add_permission(request))
        self.assertTrue(model_admin.has_change_permission(request, sample))
        self.assertTrue(model_admin.has_delete_permission(request, sample))

    def test_single_sample_over_the_limit_is_rejected(self):
        response = self.post(self.add_url, content="長" * (MAX_SAMPLE_CHARS + 1))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"單篇範文最多 {MAX_SAMPLE_CHARS:,} 字")
        self.assertFalse(GenreStyleSample.objects.exists())
        self.assertEqual(self.post(self.add_url, content="長" * MAX_SAMPLE_CHARS).status_code, 302)

    def test_active_count_per_genre_is_limited_but_inactive_and_other_genres_are_not(self):
        for index in range(MAX_SAMPLES_PER_BOOK):
            GenreStyleSample.objects.create(genre=self.fantasy, content=f"第{index}篇。")
        response = self.post(self.add_url, content="多出來的一篇。")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"已有 {MAX_SAMPLES_PER_BOOK} 篇啟用中的分類範文")
        self.assertEqual(self.post(self.add_url, content="停用的一篇。", is_active=None).status_code, 302)
        self.assertEqual(self.post(self.add_url, genre=self.mystery.pk, content="別的分類。").status_code, 302)
        # 改寫既有的啟用篇不算新增一篇。
        existing = GenreStyleSample.objects.filter(genre=self.fantasy, is_active=True).first()
        change_url = reverse("admin:books_genrestylesample_change", args=[existing.pk])
        self.assertEqual(self.post(change_url, content="改寫既有的一篇。").status_code, 302)
        # 停用篇改成啟用時同樣受篇數限制。
        inactive = GenreStyleSample.objects.get(content="停用的一篇。")
        response = self.post(reverse("admin:books_genrestylesample_change", args=[inactive.pk]), content="停用的一篇。")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(GenreStyleSample.objects.get(pk=inactive.pk).is_active)

    def test_active_total_chars_per_genre_is_limited(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="甲" * (SAMPLE_CONTEXT_LIMIT - 10))
        response = self.post(self.add_url, content="乙" * 11)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"合計最多 {SAMPLE_CONTEXT_LIMIT:,} 字")
        self.assertEqual(self.post(self.add_url, content="乙" * 10).status_code, 302)
        self.assertEqual(self.post(self.add_url, content="丙" * 100, is_active=None).status_code, 302)

    def staff(self, *codenames, birth_date="1990-01-01"):
        user = User.objects.create_user(username=f"genre-staff-{len(codenames)}-{birth_date}", birth_date=birth_date,
                                        is_staff=True)
        for codename in codenames:
            user.user_permissions.add(Permission.objects.get(content_type__app_label="books", codename=codename))
        return user

    def test_staff_permissions_follow_django_model_permissions(self):
        GenreStyleSample.objects.create(genre=self.fantasy, content="既有範文。")
        viewer = self.staff("view_genrestylesample")
        self.client.force_login(viewer)
        self.assertContains(self.client.get(reverse("admin:books_genrestylesample_changelist")), "既有範文")
        self.assertEqual(self.client.get(self.add_url).status_code, 403)
        self.assertEqual(self.post(self.add_url, content="不該建立。").status_code, 403)
        self.assertFalse(GenreStyleSample.objects.filter(content="不該建立。").exists())

        editor = self.staff("view_genrestylesample", "add_genrestylesample", "change_genrestylesample")
        self.client.force_login(editor)
        self.assertEqual(self.post(self.add_url, content="編輯者新增。").status_code, 302)
        self.assertTrue(GenreStyleSample.objects.filter(content="編輯者新增。").exists())

        nobody = self.staff()
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("admin:books_genrestylesample_changelist")).status_code, 403)

    def test_under_20_admins_cannot_see_or_pick_restricted_genres(self):
        GenreStyleSample.objects.create(genre=self.adult, content="成人分類範文。")
        GenreStyleSample.objects.create(genre=self.fantasy, content="奇幻分類範文。")
        young = User.objects.create_superuser(username="young-root", password="x", birth_date="2015-01-01")
        self.client.force_login(young)
        page = self.client.get(reverse("admin:books_genrestylesample_changelist"))
        self.assertContains(page, "奇幻分類範文")
        self.assertNotContains(page, "成人分類範文")
        form = self.client.get(self.add_url).context["adminform"].form
        self.assertNotIn(self.adult, form.fields["genre"].queryset)
        self.assertIn(self.fantasy, form.fields["genre"].queryset)
        response = self.post(self.add_url, genre=self.adult.pk, content="不該建立。")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(GenreStyleSample.objects.filter(content="不該建立。").exists())

    def test_admin_index_lists_it_after_genres(self):
        books = next(app for app in django_admin.site.get_app_list(self._request()) if app["app_label"] == "books")
        names = [model["object_name"] for model in books["models"]]
        self.assertEqual(names.index("GenreStyleSample"), names.index("Genre") + 1)

    def _request(self):
        request = RequestFactory().get("/admin/")
        request.user = self.root
        return request
