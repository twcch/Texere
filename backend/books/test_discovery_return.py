"""每種探索卡片入口都延續篩選，拒絕站外或未列明的返回位置。"""
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Book, Chapter
from .navigation import reader_return_url


class DiscoveryReturnTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="return-author", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="可讀作品", is_public=True)
        Chapter.objects.create(book=cls.book, order=1, title="第一章", content="作者草稿", status="done",
                               published_at=timezone.now(), published_title="發布章名", published_content="發布正文")
        cls.empty = Book.objects.create(owner=cls.author, title="未發布作品", is_public=True)
        Chapter.objects.create(book=cls.empty, order=1, title="只有草稿", content="草稿", status="done")

    def test_all_card_entry_points_preserve_filtered_source(self):
        from html.parser import HTMLParser

        class Links(HTMLParser):
            def __init__(self):
                super().__init__()
                self.links = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "a" and attrs.get("class") in {"book-cover-stage", "book-card-title-link", "book-card-read"}:
                    self.links.append(attrs["href"])

        source = reverse("books:shelf") + "?" + urlencode({"price":"free", "sort":"newest", "q":"可讀", "page":1})
        response = self.client.get(source)
        parser = Links()
        parser.feed(response.content.decode())
        self.assertEqual(len(parser.links), 3)
        for link in parser.links:
            self.assertEqual(parse_qs(urlsplit(link).query), {"return_to": [source]})
        self.assertNotContains(response, self.empty.title)

    def test_overview_and_all_chapter_links_continue_source(self):
        source = reverse("books:shelf") + "?price=free&sort=newest&page=2"
        response = self.client.get(reverse("books:book_detail", args=[self.book.pk]), {"return_to": source})
        self.assertEqual(response.context["reader_return_url"], source)
        targets = [response.context["first_chapter_url"]] + [entry["url"] for entry in response.context["chapter_entries"]]
        for target in targets:
            self.assertEqual(parse_qs(urlsplit(target).query), {"return_to": [source]})
            reader = self.client.get(target)
            self.assertEqual(reader.context["reader_return_url"], source)
        self.assertNotContains(response, "作者草稿")

    def test_unsafe_sources_are_ignored_by_both_entry_points(self):
        for source in ["https://evil.example/books/", "//evil.example/books/", "/login/", "/books/#x", "/books/\\bad", "/books/\nx"]:
            with self.subTest(source=source):
                self.assertEqual(reader_return_url(source), "")
                response = self.client.get(reverse("books:book_detail", args=[self.book.pk]), {"return_to": source})
                self.assertEqual(response.context["reader_return_url"], "")
                self.assertNotIn("?", response.context["first_chapter_url"])
