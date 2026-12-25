"""誰看得到哪些作品：公開書列、公開或本人作品與「最近更新」日期，全部共用 BookQuerySet 的同一組規則。"""
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.utils import timezone

from accounts.models import User

from .models import Book, Chapter, Genre
from .testing import publish_chapters


class BookVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user("visible-author", birth_date="1990-01-01")
        cls.reader = User.objects.create_user("visible-reader", birth_date="1990-01-01")
        cls.minor = User.objects.create_user("visible-minor", birth_date="2015-01-01")
        gone = User.objects.create_user("gone-author", birth_date="1990-01-01", is_active=False)
        restricted = Genre.objects.create(name="限制級分類", is_age_restricted=True)
        cls.books = {
            "公開": cls.book(cls.author, "公開"),
            "限制級": cls.book(cls.author, "限制級", genre=restricted),
            "私人": cls.book(cls.author, "私人", is_public=False),
            "停用作者": cls.book(gone, "停用作者"),
            "只有草稿": cls.book(cls.author, "只有草稿", published=False),
            "沒有章節": Book.objects.create(owner=cls.author, title="沒有章節", is_public=True),
        }

    @staticmethod
    def book(owner, title, *, published=True, **kwargs):
        book = Book.objects.create(owner=owner, title=title, **{"is_public": True, **kwargs})
        chapter = Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="正文", word_count=2)
        if published:
            publish_chapters(chapter)
        return book

    def titles(self, books):
        return set(books.values_list("title", flat=True))

    def test_listed_books_are_public_published_active_and_age_appropriate(self):
        for user, expected in (
            (self.reader, {"公開", "限制級"}), (self.author, {"公開", "限制級"}),
            (self.minor, {"公開"}), (AnonymousUser(), {"公開"}),
        ):
            with self.subTest(user=str(user)):
                self.assertEqual(self.titles(Book.objects.listed_for(user)), expected)

    def test_readable_books_add_only_the_members_own_private_work(self):
        others = {"公開", "限制級", "只有草稿", "沒有章節"}
        self.assertEqual(self.titles(Book.objects.readable_by(self.reader)), others)
        self.assertEqual(self.titles(Book.objects.readable_by(AnonymousUser())), others)
        self.assertEqual(self.titles(Book.objects.readable_by(self.author)), others | {"私人"})
        self.assertEqual(
            self.titles(Book.objects.readable_by(self.author).with_published_chapter()), {"公開", "限制級", "私人"},
        )

    def test_the_update_date_is_the_later_of_book_and_last_published_chapter(self):
        day = timezone.now().replace(microsecond=0)
        book, bare = self.books["公開"], self.books["沒有章節"]
        Book.objects.filter(pk__in=[book.pk, bare.pk]).update(updated_at=day)

        def shown(target):
            return Book.objects.with_discovery_date().get(pk=target.pk).discovery_updated_at

        for published in (day - timedelta(days=1), day + timedelta(days=1)):
            Chapter.objects.filter(book=book).update(published_at=published)
            self.assertEqual(shown(book), max(day, published))
        self.assertEqual(shown(bare), day)
