"""登入與註冊之間切換時保留原目的地，跨站或 HTTPS 降級目的地不得沿用。"""
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.models import Book, Chapter
from books.testing import publish_chapters
from core.models import SiteConfiguration

from .models import User


class _AuthNavigation(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.links = []
        self.header_links = []
        self.next_values = []
        self.in_auth_switch = False
        self.in_site_header = False
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "header" and "site-header" in attributes.get("class", "").split():
            self.in_site_header = True
        if tag == "p" and "auth-switch" in attributes.get("class", "").split():
            self.in_auth_switch = True
        if tag == "a" and "href" in attributes and self.in_auth_switch:
            self.links.append(attributes["href"])
        if tag == "a" and "href" in attributes and self.in_site_header:
            self.header_links.append(attributes["href"])
        if tag == "input" and attributes.get("name") == "next":
            self.next_values.append(attributes.get("value", ""))

    def handle_endtag(self, tag):
        if tag == "p":
            self.in_auth_switch = False
        if tag == "header":
            self.in_site_header = False

    def switch_url(self, name):
        path = reverse(name)
        return [url for url in self.links if urlsplit(url).path == path][-1]


class AuthenticationReturnTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.registration_mode = SiteConfiguration.RegistrationMode.OPEN
        self.config.save(update_fields=["registration_mode"])
        self.author = User.objects.create_user("return-author", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.author, title="目的地作品", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=self.book, order=1, title="讀者深連結", status=Chapter.Status.DONE,
            content="完成註冊後仍然可以繼續閱讀這一章。",
        ))
        self.destination = reverse("books:reader_chapter", args=[self.book.pk, 1]) + "?resume=1#reader-prose"
        self.register_url = reverse("accounts:register")
        self.login_url = reverse("accounts:login")

    def payload(self, **overrides):
        fields = {
            "username": "return-reader", "email": "return-reader@example.com",
            "birth_date": "1990-01-01", "password1": "River-Train-Passphrase-2026!",
            "password2": "River-Train-Passphrase-2026!", "next": self.destination,
        }
        fields.update(overrides)
        return fields

    def assert_switch_destination(self, response, name, destination):
        url = _AuthNavigation(response).switch_url(name)
        self.assertEqual(parse_qs(urlsplit(url).query).get("next", [""]), [destination])
        return url

    def test_reader_deep_link_survives_login_registration_and_account_creation(self):
        login_page = self.client.get(self.login_url, {"next": self.destination})
        self.assertEqual(login_page.status_code, 200)
        register_link = self.assert_switch_destination(login_page, "accounts:register", self.destination)

        register_page = self.client.get(register_link)
        self.assertEqual(register_page.status_code, 200)
        next_values = _AuthNavigation(register_page).next_values
        self.assertEqual(next_values, [self.destination])
        self.assert_switch_destination(register_page, "accounts:login", self.destination)

        response = self.client.post(self.register_url, self.payload(next=next_values[0]))
        self.assertRedirects(response, self.destination, fetch_redirect_response=False)
        reader_page = self.client.get(response["Location"])
        self.assertContains(reader_page, "讀者深連結")
        self.assertEqual(reader_page.context["chapter"].order, 1)
        self.assertEqual(self.client.session["_auth_user_id"], str(User.objects.get(username="return-reader").pk))

    def test_header_links_between_auth_pages_keep_only_safe_destinations(self):
        for name, target_name in (("accounts:login", "accounts:register"), ("accounts:register", "accounts:login")):
            for destination in (self.destination, "https://evil.example/path"):
                with self.subTest(name=name, destination=destination):
                    page = self.client.get(reverse(name), {"next": destination})
                    link = next(url for url in _AuthNavigation(page).header_links if urlsplit(url).path == reverse(target_name))
                    expected = "" if destination.startswith("https://evil.") else destination
                    self.assertEqual(parse_qs(urlsplit(link).query).get("next", [""]), [expected])

    def test_registration_validation_failure_preserves_return_url_for_retry(self):
        response = self.client.post(self.register_url, self.payload(password2="different-password"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("password2", response.context["form"].errors)
        self.assertEqual(_AuthNavigation(response).next_values, [self.destination])
        self.assert_switch_destination(response, "accounts:login", self.destination)
        self.assertFalse(User.objects.filter(username="return-reader").exists())

        retry = self.client.post(self.register_url, self.payload(next=_AuthNavigation(response).next_values[0]))
        self.assertRedirects(retry, self.destination, fetch_redirect_response=False)

    def test_return_to_login_also_preserves_a_credit_pack_destination_and_failed_login(self):
        destination = reverse("books:support_packs") + "?source=nav&pack=7#pack-7"
        register_page = self.client.get(self.register_url, {"next": destination})
        login_link = self.assert_switch_destination(register_page, "accounts:login", destination)
        login_page = self.client.get(login_link)
        self.assertEqual(_AuthNavigation(login_page).next_values, [destination])
        self.assert_switch_destination(login_page, "accounts:register", destination)

        failed_login = self.client.post(self.login_url, {
            "username": "unknown-reader", "password": "wrong", "next": destination,
        })
        self.assertEqual(failed_login.status_code, 200)
        self.assert_switch_destination(failed_login, "accounts:register", destination)

    def test_registration_closed_keeps_safe_login_destination_without_creating_accounts(self):
        self.config.registration_mode = SiteConfiguration.RegistrationMode.CLOSED
        self.config.save(update_fields=["registration_mode"])
        for method in ("get", "post"):
            with self.subTest(method=method):
                data = {"next": self.destination} if method == "get" else self.payload()
                response = getattr(self.client, method)(self.register_url, data)
                self.assertEqual(response.status_code, 403)
                self.assertIsNone(response.context["form"])
                self.assert_switch_destination(response, "accounts:login", self.destination)
                self.assertFalse(User.objects.filter(username="return-reader").exists())

    def test_external_and_disguised_redirects_are_removed_from_both_auth_pages(self):
        for destination in (
            "https://evil.example/path", "//evil.example/path", "///evil.example/path",
            "https://testserver@evil.example/path", "/\\evil.example/path", "javascript:alert(1)",
        ):
            with self.subTest(destination=destination):
                register_page = self.client.get(self.register_url, {"next": destination})
                self.assertEqual(register_page.context["next_url"], "")
                self.assertEqual(_AuthNavigation(register_page).next_values, [""])
                self.assert_switch_destination(register_page, "accounts:login", "")
                login_page = self.client.get(self.login_url, {"next": destination})
                self.assert_switch_destination(login_page, "accounts:register", "")

        response = self.client.post(self.register_url, self.payload(next="https://evil.example/path"))
        self.assertRedirects(response, reverse("books:home"), fetch_redirect_response=False)

    def test_secure_registration_rejects_same_host_http_downgrade(self):
        destination = "http://testserver" + self.destination
        register_page = self.client.get(self.register_url, {"next": destination}, secure=True)
        self.assertEqual(register_page.context["next_url"], "")
        self.assert_switch_destination(register_page, "accounts:login", "")

        secure_destination = "https://testserver" + self.destination
        secure_page = self.client.get(self.register_url, {"next": secure_destination}, secure=True)
        self.assertEqual(_AuthNavigation(secure_page).next_values, [secure_destination])
        response = self.client.post(self.register_url, self.payload(next=secure_destination), secure=True)
        self.assertRedirects(response, secure_destination, fetch_redirect_response=False)

    def test_already_authenticated_registration_uses_safe_destination_or_default(self):
        self.client.force_login(self.author)
        response = self.client.get(self.register_url, {"next": self.destination})
        self.assertRedirects(response, self.destination, fetch_redirect_response=False)
        unsafe = self.client.get(self.register_url, {"next": "https://evil.example/path"})
        self.assertRedirects(unsafe, reverse("books:home"), fetch_redirect_response=False)

    def test_throttled_registration_retains_safe_destination_and_does_not_create_account(self):
        with patch("accounts.views.is_blocked", return_value=True):
            response = self.client.post(self.register_url, self.payload())
        self.assertEqual(response.status_code, 429)
        self.assertEqual(_AuthNavigation(response).next_values, [self.destination])
        self.assert_switch_destination(response, "accounts:login", self.destination)
        self.assertFalse(User.objects.filter(username="return-reader").exists())

    def test_post_can_use_the_safe_query_destination_and_no_destination_keeps_default(self):
        register_page = self.client.get(self.register_url)
        self.assertEqual(_AuthNavigation(register_page).next_values, [""])
        self.assert_switch_destination(register_page, "accounts:login", "")
        payload = self.payload()
        del payload["next"]
        target = self.register_url + "?next=" + reverse("books:support_packs")
        response = self.client.post(target, payload)
        self.assertRedirects(response, reverse("books:support_packs"), fetch_redirect_response=False)

        self.client.logout()
        payload.update(username="default-reader", email="default-reader@example.com")
        default_response = self.client.post(self.register_url, payload)
        self.assertRedirects(default_response, reverse("books:home"), fetch_redirect_response=False)
