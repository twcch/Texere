"""搜尋、續寫入口與可設定頁尾的畫面契約。"""
import re
from datetime import timedelta
from importlib import import_module

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from core.models import SiteConfiguration, SiteText

from .models import Book, Chapter, Genre
from .testing import publish_chapters


class LibraryDiscoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="discovery-author")
        cls.other = get_user_model().objects.create_user(birth_date="1990-01-01", username="discovery-other")
        cls.genre = Genre.objects.create(name="介面測試分類")
        cls.first = Book.objects.create(owner=cls.author, title="星河紀事", blurb="旅途", genre=cls.genre)
        cls.finished = Book.objects.create(owner=cls.author, title="歸途", blurb="星河", is_finished=True)
        cls.public = Book.objects.create(owner=cls.other, title="公開星河", is_public=True, genre=cls.genre)
        publish_chapters(Chapter.objects.create(book=cls.public, status=Chapter.Status.DONE, content="公開正文"))
        cls.private = Book.objects.create(owner=cls.other, title="秘密星河", genre=cls.genre)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_public_search_combines_genre_and_query_without_exposing_private_books(self):
        response = self.client.get(reverse("books:shelf"), {"q": "星河", "genre": self.genre.name})
        self.assertEqual(list(response.context["books"]), [self.public])
        self.assertNotContains(response, self.private.title)
        self.assertNotContains(response, self.first.title)

    def test_library_search_and_state_remain_owner_scoped_and_disable_partial_reordering(self):
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:my_books"), {"q": " 星河 ", "state": "finished"})
        self.assertEqual(list(response.context["books"]), [self.finished])
        self.assertFalse(response.context["ordering_enabled"])
        self.assertIsNone(response.context["latest_book"])
        self.assertContains(response, 'data-ordering-enabled="false"')
        self.assertContains(response, "data-shelf-layout")
        self.assertNotContains(response, "data-book-move=")
        self.assertContains(response, 'value="星河"')
        self.assertNotContains(response, self.private.title)

    def test_resume_link_uses_latest_update_even_after_custom_reordering(self):
        Book.objects.filter(pk=self.first.pk).update(
            sort_order=2, updated_at=self.finished.updated_at + timedelta(minutes=1),
        )
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:my_books"))
        self.assertEqual(list(response.context["books"]), [self.finished, self.first])
        self.assertEqual(response.context["latest_book"], self.first)
        self.assertContains(response, f'library-resume" href="{reverse("books:studio", args=[self.first.pk])}"')

    def test_library_card_actions_place_buttons_before_text_links(self):
        publish_chapters(Chapter.objects.create(book=self.first, status=Chapter.Status.DONE, content="已完成正文"))
        self.client.force_login(self.author)
        html = self.client.get(reverse("books:my_books")).content.decode()
        blocks = re.findall(r'<div class="book-row-actions">(.*?)</div>', html, re.S)
        block = next(b for b in blocks if f"/books/{self.first.pk}/?from=mine" in b)
        self.assertEqual(re.findall(r'class="btn (btn-[a-z]+)"', block),
                         ["btn-primary", "btn-secondary", "btn-ghost"])

    def test_read_link_needs_a_published_chapter(self):
        """閱讀頁只列已發布的章節：生成了還沒發布時不給點進去沒有內容的連結，也不再說「完成首章後」。"""
        def actions():
            html = self.client.get(reverse("books:my_books")).content.decode()
            blocks = re.findall(r'<div class="book-row-actions">(.*?)</div>', html, re.S)
            block = next(b for b in blocks if reverse("books:studio", args=[self.first.pk]) in b)
            return f"/books/{self.first.pk}/?from=mine" in block, "book-read-hint" in block

        self.client.force_login(self.author)
        self.assertEqual(actions(), (False, True))
        chapter = Chapter.objects.create(book=self.first, status=Chapter.Status.DONE, content="已完成正文")
        self.assertEqual(actions(), (False, False))
        publish_chapters(chapter)
        self.assertEqual(actions(), (True, False))

    def test_full_library_ignores_invalid_state_and_offers_keyboard_reordering(self):
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:my_books"), {"state": "unknown"})
        self.assertEqual(set(response.context["books"]), {self.first, self.finished})
        self.assertTrue(response.context["ordering_enabled"])
        self.assertContains(response, 'data-shelf-scope="author"')
        for mode in ("grid", "list", "compact", "shelf"):
            self.assertContains(response, f'data-layout="{mode}" aria-controls="shelf-results"', count=1)
        self.assertContains(response, 'id="shelf-results"', count=1)
        self.assertContains(response, 'data-book-item=', count=2)
        self.assertContains(response, 'data-book-grip', count=2)
        self.assertContains(response, 'data-book-move="up"')
        self.assertContains(response, 'data-book-move="down"')

    def test_empty_search_preserves_query_and_offers_reset_without_creation_empty_state(self):
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:my_books"), {"q": '<script>alert("x")</script>'})
        self.assertEqual(list(response.context["books"]), [])
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, '<script>alert("x")</script>')
        self.assertNotContains(response, "data-shelf-layout")
        self.assertNotContains(response, "data-book-move=")

    def test_resume_is_the_authors_most_recent_work_and_absent_for_anonymous_visitors(self):
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(reverse("books:home")).context["resume_book"], self.finished)
        self.client.logout()
        response = self.client.get(reverse("books:home"))
        self.assertIsNone(response.context["resume_book"])
        self.assertNotContains(response, self.finished.title)


class InterfaceSettingsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_footer_omits_unconfigured_links_and_renders_configured_http_urls(self):
        config = SiteConfiguration.get()
        response = self.client.get(reverse("books:home"))
        self.assertNotContains(response, 'href="#"')
        config.terms_url = "https://example.com/terms?a=1&b=2"
        config.privacy_url = "https://example.com/privacy"
        config.support_url = "https://example.com/support"
        config.save()
        response = self.client.get(reverse("books:home"))
        self.assertContains(response, 'href="https://example.com/terms?a=1&amp;b=2"')
        self.assertContains(response, 'href="https://example.com/privacy"')
        self.assertContains(response, 'href="https://example.com/support"')

    def test_footer_rejects_non_web_url_schemes(self):
        config = SiteConfiguration.get()
        for field in ("terms_url", "privacy_url", "support_url"):
            with self.subTest(field=field):
                model_field = config._meta.get_field(field)
                for value in ("javascript:alert(1)", "ftp://example.com/legal"):
                    with self.assertRaises(ValidationError):
                        model_field.clean(value, config)

    def test_ui_migration_preserves_existing_custom_text_and_only_fills_missing_keys(self):
        migration = import_module("core.migrations.0036_interface_settings")
        SiteText.objects.filter(key="ui.nav_menu").update(text="管理員的選單名稱", description="自訂說明")
        SiteText.objects.filter(key="ui.skip_content").delete()
        from django.apps import apps
        migration.seed_texts(apps, type("Editor", (), {"connection": connection})())
        configured = SiteText.objects.get(key="ui.nav_menu")
        self.assertEqual((configured.text, configured.description), ("管理員的選單名稱", "自訂說明"))
        self.assertTrue(SiteText.objects.filter(key="ui.skip_content").exists())
