"""公開書櫃的搜尋：書名、簡介、標籤與署名的子字串比對，權限仍由探索查詢把關。"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.catalog_models import BookTag, BookTagLink
from books.models import Book, Chapter
from books.testing import publish_chapters

User = get_user_model()


def _published(owner, title, **kwargs):
    book = Book.objects.create(owner=owner, title=title, is_public=True, **kwargs)
    publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="正文", word_count=2))
    return book


class BookSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username="searcher", pen_name="林夏", birth_date="1990-01-01")
        self.space = _published(self.author, "星海孤舟", blurb="一個人在太空漂流的故事")
        self.mystery = _published(self.author, "古城夜話", blurb="偵探與密室")
        tag, _ = BookTag.objects.get_or_create(name="科幻")
        BookTagLink.objects.create(book=self.space, tag=tag)
        self.private = Book.objects.create(owner=self.author, title="太空私密稿", is_public=False)

    def ids(self, query):
        response = self.client.get(reverse("books:shelf"), {"q": query})
        self.assertEqual(response.status_code, 200)
        return [book.pk for book in response.context["books"]]

    def test_two_character_queries_match_title_blurb_tags_and_author_but_never_private_books(self):
        self.assertEqual(self.ids("太空"), [self.space.pk])
        self.assertEqual(self.ids("密室"), [self.mystery.pk])
        self.assertEqual(self.ids("科幻"), [self.space.pk])
        self.assertCountEqual(self.ids("林夏"), [self.space.pk, self.mystery.pk])
        self.assertEqual(self.ids("searcher"), [])  # 有筆名時不以帳號比對
        self.assertEqual(self.ids("漂流的故事"), [self.space.pk])
        self.assertEqual(self.ids("私密"), [])

    def test_single_character_queries_match_and_special_characters_are_literal(self):
        self.assertEqual(self.ids("舟"), [self.space.pk])
        for query in ("%", "_", "\\", "'", '"OR"', "(x)", "a*"):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [])
        self.assertCountEqual(self.ids("   "), [self.space.pk, self.mystery.pk])  # 只有空白等於沒有搜尋

    def test_latin_queries_ignore_case(self):
        book = _published(self.author, "Royal Road")
        self.assertEqual(self.ids("rOYAL r"), [book.pk])

    def test_results_follow_title_tag_and_pen_name_changes(self):
        self.space.title = "深海孤舟"
        self.space.save(update_fields=["title"])
        self.assertEqual(self.ids("深海"), [self.space.pk])
        self.assertEqual(self.ids("星海"), [])
        BookTagLink.objects.filter(book=self.space).delete()
        self.assertEqual(self.ids("科幻"), [])
        self.author.pen_name = "陳冬"
        self.author.save(update_fields=["pen_name"])
        self.assertCountEqual(self.ids("陳冬"), [self.space.pk, self.mystery.pk])
        self.assertEqual(self.ids("林夏"), [])
