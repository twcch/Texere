"""新增作品完成訊號驗證簽章與擁有者，不讓不同分頁互相清掉草稿。"""

from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, TestCase
from django.urls import reverse

from .models import Book, Chapter
from .utils import MAX_BLURB_CHARS
from .views import _NEWBOOK_DRAFT_SALT


class NewBookDraftTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="draft-author", birth_date="1990-01-01",
            password="New-Book-Draft-Password-2026!",
        )
        self.client.force_login(self.user)

    def create_draft(self, title="新作品", token="submitted-token", client=None):
        return (client or self.client).post(reverse("books:my_books"), {
            "title": title, "blurb": "原稿不進完成訊號", "newbook_draft_token": token,
        })

    def studio_url(self, book, signal):
        return reverse("books:studio_chapter", args=[book.pk, book.chapters.get().pk]) + "?" + urlencode({
            "created_draft": signal,
        })

    def extract_signal(self, response):
        return parse_qs(urlsplit(response.url).query)["created_draft"][0]

    def test_form_keeps_native_post_and_exposes_server_blurb_limit(self):
        response = self.client.get(reverse("books:new_book"))
        self.assertContains(response, f'action="{reverse("books:my_books")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'data-server-returned="false"')
        self.assertContains(response, f'maxlength="{MAX_BLURB_CHARS}"')
        self.assertContains(response, 'data-newbook-form')
        self.assertEqual(response.context["max_blurb_chars"], MAX_BLURB_CHARS)

    def test_signed_signal_survives_redirect_and_is_safe_to_refresh(self):
        created = self.create_draft()
        book = Book.objects.get(owner=self.user)
        self.assertFalse(book.is_public)
        signal = self.extract_signal(created)
        self.assertEqual(signing.loads(signal, salt=_NEWBOOK_DRAFT_SALT), {
            "book_id": book.pk, "user_id": self.user.pk, "token": "submitted-token",
        })
        response = self.client.get(created.url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.extract_signal(response), signal)
        chapter_url = response.url
        for _ in range(2):
            response = self.client.get(chapter_url)
            self.assertContains(response, f'data-newbook-created="{self.user.pk}"')
            self.assertContains(response, 'data-draft-token="submitted-token"')
        response = self.client.get(reverse("books:studio_chapter", args=[book.pk, book.chapters.get().pk]))
        self.assertNotContains(response, 'data-newbook-created=')
        self.assertNotIn("newbook_draft_created", self.client.session)

    def test_two_tabs_create_before_redirecting_and_keep_their_own_success_signal(self):
        second_tab = Client()
        second_tab.cookies = self.client.cookies.copy()
        first = self.create_draft(title="第一個分頁作品", token="first-tab-token")
        second = self.create_draft(title="第二個分頁作品", token="second-tab-token", client=second_tab)
        for client, created, token in [
            (self.client, first, "first-tab-token"), (second_tab, second, "second-tab-token"),
        ]:
            response = client.get(created.url, follow=True)
            self.assertContains(response, f'data-draft-token="{token}"')
            self.assertNotIn("newbook_draft_created", client.session)
        self.assertEqual(Book.objects.filter(owner=self.user).count(), 2)

    def test_failed_validation_preserves_fields_and_token_without_success_signal(self):
        response = self.client.post(reverse("books:my_books"), {
            "title": "   ", "blurb": "還沒填書名的構想", "newbook_draft_token": "unsaved-token",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Book.objects.filter(owner=self.user).exists())
        self.assertContains(response, "還沒填書名的構想")
        self.assertContains(response, 'value="unsaved-token"')
        self.assertContains(response, 'data-server-returned="true"')
        self.assertNotContains(response, 'data-newbook-created=')

    def test_tampered_or_other_salt_signature_cannot_clear_a_draft(self):
        created = self.create_draft()
        book = Book.objects.get(owner=self.user)
        valid = self.extract_signal(created)
        other_salt = signing.dumps({"book_id": book.pk, "user_id": self.user.pk, "token": "forged"}, salt="other")
        for signal in [valid + "-tampered", "not-a-signature", other_salt]:
            response = self.client.get(self.studio_url(book, signal))
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'data-newbook-created=')

    def test_expired_signature_cannot_clear_a_draft(self):
        with patch("django.core.signing.time.time", return_value=1_700_000_000):
            created = self.create_draft()
        book = Book.objects.get(owner=self.user)
        signal = self.extract_signal(created)
        with patch("django.core.signing.time.time", return_value=1_700_000_601):
            response = self.client.get(self.studio_url(book, signal))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-newbook-created=')

    def test_signature_for_another_work_or_user_does_not_emit_success(self):
        created = self.create_draft()
        book = Book.objects.get(owner=self.user)
        other = Book.objects.create(owner=self.user, title="既有作品")
        Chapter.objects.create(book=other, order=1)
        response = self.client.get(self.studio_url(other, self.extract_signal(created)))
        self.assertNotContains(response, 'data-newbook-created=')
        signal = signing.dumps({
            "book_id": book.pk, "user_id": self.user.pk + 1, "token": "other-user-token",
        }, salt=_NEWBOOK_DRAFT_SALT)
        response = self.client.get(self.studio_url(book, signal))
        self.assertNotContains(response, 'data-newbook-created=')

    def test_signature_does_not_grant_work_access_to_another_account(self):
        created = self.create_draft()
        book = Book.objects.get(owner=self.user)
        other_user = get_user_model().objects.create_user(
            username="other-draft-author", birth_date="1990-01-01",
        )
        self.client.force_login(other_user)
        response = self.client.get(self.studio_url(book, self.extract_signal(created)))
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, 'data-newbook-created=', status_code=404)

    def test_native_clients_without_token_keep_the_existing_redirect(self):
        response = self.client.post(reverse("books:my_books"), {"title": "無 JavaScript 作品"})
        book = Book.objects.get(owner=self.user)
        self.assertEqual(response.url, reverse("books:studio", args=[book.pk]))

    def test_invalid_payload_and_oversized_token_do_not_break_creation_or_studio(self):
        created = self.create_draft(token="x" * 101)
        book = Book.objects.get(owner=self.user)
        self.assertEqual(created.url, reverse("books:studio", args=[book.pk]))
        for payload in ["invalid payload", {}, {"book_id": book.pk, "user_id": self.user.pk, "token": 123}]:
            signal = signing.dumps(payload, salt=_NEWBOOK_DRAFT_SALT)
            response = self.client.get(self.studio_url(book, signal))
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'data-newbook-created=')
