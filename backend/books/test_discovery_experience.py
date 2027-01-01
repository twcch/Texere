"""會員偏好、快取隔離、公開標籤與限定欄位搜尋。"""
from urllib.parse import parse_qs

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.lifecycle import account_export

from .catalog_models import BookTag, BookTagLink, DiscoveryPreference
from .homepage import member_collections, recommended_books
from .models import Book, Chapter, Genre
from .reader_models import BookBookmark
from .recommendations import ReadingTaste, saved_preferences
from .testing import publish_chapters


@override_settings(CATALOG_CACHE_SECONDS=120)
class DiscoveryExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.author = users.create_user(username="hidden-login", pen_name="霧港", birth_date="1990-02-03")
        cls.other = users.create_user(username="discovery-other", birth_date="1990-02-03")
        cls.reader = users.create_user(username="explorer", birth_date="2015-02-03")
        cls.genre = Genre.objects.create(name="想像")
        cls.private_genre = Genre.objects.create(name="分級", is_age_restricted=True)
        cls.mine = cls.book(cls.author, "列車", cls.genre, "星星", "冒險")
        cls.fresh = cls.book(cls.other, "霧港", None, "星星", "冒險", "溫馨")
        cls.last = cls.book(cls.other, "星星", None, "溫馨")
        cls.hidden = cls.book(cls.other, "限制作品", cls.private_genre, "私人標籤")

    @staticmethod
    def book(owner, title, genre, *tags):
        book = Book.objects.create(owner=owner, title=title, genre=genre, is_public=True, is_finished=True)
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE))
        for tag in tags:
            BookTagLink.objects.create(book=book, tag=BookTag.objects.get_or_create(name=tag)[0])
        return book

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.prefs = reverse("books:discovery_preferences")
        self.shelf = reverse("books:shelf")
        self.client.force_login(self.reader)

    def books(self, **params):
        return self.client.get(self.shelf, params).context["books"]

    def test_taste_loads_only_visible_bookmark_tags_in_the_candidate_query(self):
        BookBookmark.objects.create(user=self.reader, book=self.mine)
        BookBookmark.objects.create(user=self.reader, book=self.hidden)
        with self.assertNumQueries(3):
            taste = ReadingTaste.for_user(self.reader)
        self.assertEqual(taste.authors, {self.author.pk})
        self.assertEqual(taste.genres, {self.genre.pk})
        self.assertSetEqual(taste.tags, set(self.mine.tag_links.values_list("tag_id", flat=True)))

    def test_manual_genre_preference_orders_both_rails_without_polluting_shared_ids(self):
        self.assertRedirects(
            self.client.post(self.prefs, {"enabled": "1", "genres": [self.genre.pk]}),
            reverse("books:home"),
        )
        response = self.client.get(reverse("books:home"))
        self.assertContains(response, 'id="home-preferences"')
        self.assertContains(response, 'class="home-reason"')
        self.assertEqual(response.context["recommended_books"], [self.mine])
        for key in ("featured", "completed_books"):
            self.assertEqual(response.context[key][0], self.mine)
            self.assertEqual(member_collections(self.other)[key][0], self.hidden)
        self.assertEqual(self.books(sort="personal"), [self.mine, self.last, self.fresh])
        self.assertEqual(self.books(sort="updated"), [self.last, self.fresh, self.mine])
        self.assertEqual(account_export(self.reader)["discovery_preferences"],
                         {"enabled": True, "genre_ids": [self.genre.pk]})
        self.client.logout()
        page = self.client.get(reverse("books:home"))
        self.assertEqual(page.context["featured"][0], self.last)
        self.assertNotContains(page, "home-preferences")
        self.assertEqual(self.client.get(self.shelf, {"sort": "personal"}).context["current_sort"], "updated")

    def test_preference_opt_out_keeps_choices_and_ignores_bookmarks(self):
        self.assertContains(self.client.get(self.shelf), 'value="personal"')
        BookBookmark.objects.create(user=self.reader, book=self.mine)
        self.client.post(self.prefs, {"genres": [self.genre.pk]})
        self.assertEqual(saved_preferences(self.reader), (False, {self.genre.pk}))
        self.assertEqual(recommended_books(self.reader), [])
        with CaptureQueriesContext(connection) as queries:
            self.assertNotContains(self.client.get(self.shelf), 'value="personal"')
        self.assertFalse(any("books_discoverypreference_genres" in q["sql"] for q in queries))
        self.assertEqual(self.books(sort="personal"), [self.last, self.fresh, self.mine])
        self.client.post(self.prefs, {"enabled": "1"})
        self.assertEqual(saved_preferences(self.reader), (True, set()))

    def test_tag_based_recommendation_loses_ineligible_source(self):
        BookBookmark.objects.create(user=self.reader, book=self.mine)
        selected = recommended_books(self.reader)
        self.assertEqual(selected, [self.fresh])
        self.assertEqual(selected[0].recommendation_reason, "discovery.match_tag")
        Book.objects.filter(pk=self.mine.pk).update(is_public=False)
        self.assertEqual(recommended_books(self.reader), [])

    def test_only_visible_genres_can_be_saved_and_revalidated_on_read(self):
        self.assertEqual(self.client.get(self.prefs).status_code, 405)
        inactive = Genre.objects.create(name="已停用", is_active=False)
        for bad_id in [self.private_genre.pk, inactive.pk, "x", "9" * 100]:
            self.client.post(self.prefs, {"genres": [self.genre.pk, bad_id]})
            self.assertFalse(DiscoveryPreference.objects.filter(user=self.reader).exists())
        self.client.post(self.prefs, {"enabled": "1", "genres": [self.genre.pk]})
        Genre.objects.filter(pk=self.genre.pk).update(is_age_restricted=True)
        self.assertEqual(saved_preferences(self.reader), (True, set()))
        self.assertEqual(recommended_books(self.reader), [])
        self.client.logout()
        self.assertEqual(self.client.post(self.prefs).status_code, 302)

    def test_scope_matches_only_public_requested_field(self):
        self.assertEqual(self.books(scope="title", q="霧港"), [self.fresh])
        self.assertEqual(self.books(scope="author", q="霧港"), [self.mine])
        self.assertFalse(self.books(scope="author", q="hidden-login"))
        self.assertEqual(self.books(scope="tag", q="星星"), [self.fresh, self.mine])
        self.assertFalse(self.books(scope="tag", q="私人"))
        self.assertEqual(self.books(scope="prompt", q="霧港"), [self.fresh, self.mine])

    def test_tag_shortcuts_and_individual_removal_preserve_other_filters(self):
        response = self.client.get(self.shelf, {"tag": "星星， 星星", "q": "星", "scope": "tag"})
        self.assertNotContains(response, "私人標籤")
        self.assertContains(response, 'name="scope" value="tag"')
        tag = response.context["popular_tags"][0]
        self.assertEqual((tag["name"], tag["count"]), ("冒險", 2))
        params = parse_qs(tag["query"])
        self.assertEqual(params["tag"], ["星星,冒險"])
        self.assertEqual(params["scope"], ["tag"])
        card_tags = {link.tag.name: link.explore_query for link in response.context["books"][0].public_tag_links}
        self.assertEqual(card_tags["冒險"], tag["query"])
        self.assertEqual(parse_qs(card_tags["星星"])["tag"], ["星星"])
        response = self.client.get(self.shelf, {**params, "exclude_tag": "溫馨,鬼怪"})
        self.assertEqual(response.context["books"], [self.mine])
        chips = {item["label"]: parse_qs(item["query"]) for item in response.context["active_filters"]}
        self.assertEqual(chips["星星"]["tag"], ["冒險"])
        self.assertEqual(chips["冒險"]["exclude_tag"], ["溫馨,鬼怪"])
        self.assertEqual(self.books(exclude_tag="星星,溫馨"), [])

    def test_personal_sort_without_preference_or_activity_preserves_update_order(self):
        self.assertEqual(self.books(sort="personal"), self.books(sort="updated"))
