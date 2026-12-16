"""舊會員須先補生日；頁面、API 與過期分頁不能繞過伺服器檢查。"""

from datetime import date
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from books.models import Book, Chapter

from .forms import BirthDateForm, ProfileForm
from .middleware import BirthDateRequiredMiddleware
from .models import User


class BirthDateCompletionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("legacy-birthday", birth_date=None, credits=300)
        self.book = Book.objects.create(owner=self.user, title="原始作品名稱")
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="第一章", status=Chapter.Status.DONE,
            content="尚未補填生日不得取得的內文",
        )
        self.url = reverse("accounts:complete_birth_date")
        self.client.force_login(self.user)

    def test_authenticated_missing_birthday_redirects_all_ordinary_pages(self):
        urls = (
            reverse("books:home"),
            reverse("books:shelf") + "?q=%E6%97%85%E7%A8%8B",
            reverse("books:studio", args=[self.book.pk]),
            reverse("accounts:account"),
            reverse("admin:index"),
        )
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                destination = urlsplit(response["Location"])
                self.assertEqual(destination.path, self.url)
                self.assertEqual(parse_qs(destination.query)["next"], [url])
                self.assertIn("no-store", response["Cache-Control"])
                self.assertNotContains(response, self.chapter.content, status_code=302)

    def test_post_to_ordinary_page_cannot_mutate_and_returns_to_safe_get_page(self):
        response = self.client.post(reverse("books:my_books"), {"title": "不應建立"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            parse_qs(urlsplit(response["Location"]).query)["next"], [reverse("books:my_books")],
        )
        self.assertEqual(self.user.books.count(), 1)

    def test_api_returns_json_403_without_reading_content_or_mutating_book(self):
        responses = (
            self.client.get(reverse("api:book_content", args=[self.book.pk])),
            self.client.patch(
                reverse("api:book", args=[self.book.pk]), {"title": "不應變更"},
                content_type="application/json",
            ),
        )
        for response in responses:
            with self.subTest(method=response.request["REQUEST_METHOD"]):
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "birth_date_required")
                self.assertEqual(response.json()["error"]["redirect_url"], self.url)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertNotContains(response, self.chapter.content, status_code=403)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "原始作品名稱")

    def test_completion_only_asks_for_birthday_and_accepts_legacy_blank_email(self):
        next_url = reverse("books:studio", args=[self.book.pk]) + "?tab=book"
        page = self.client.get(self.url, {"next": next_url})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(set(page.context["form"].fields), {"birth_date"})
        self.assertIn("no-store", page["Cache-Control"])
        response = self.client.post(self.url, {"birth_date": "2006-09-30", "next": next_url})
        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birth_date, date(2006, 9, 30))
        self.assertEqual(self.user.email, "")
        self.assertEqual(self.user.credits, 300)
        self.assertEqual(self.client.get(reverse("books:home")).status_code, 200)

    def test_missing_invalid_and_future_dates_keep_member_on_completion_page(self):
        for payload, code in (
            ({}, "required"),
            ({"birth_date": ""}, "required"),
            ({"birth_date": "2006-02-30"}, "invalid"),
            ({"birth_date": "9999-01-01"}, "birth_date_future"),
        ):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"].errors.as_data()["birth_date"][0].code, code)
                self.user.refresh_from_db()
                self.assertIsNone(self.user.birth_date)

    def test_external_redirect_targets_are_replaced_with_the_library(self):
        for target in ("https://elsewhere.example/path", "//elsewhere.example/path", "javascript:alert(1)"):
            with self.subTest(target=target):
                page = self.client.get(self.url, {"next": target})
                self.assertEqual(page.context["next_url"], reverse("books:my_books"))
        response = self.client.post(self.url, {
            "birth_date": "1990-01-01", "next": "https://elsewhere.example/path",
        })
        self.assertRedirects(response, reverse("books:my_books"), fetch_redirect_response=False)

    def test_completed_member_cannot_resubmit_to_overwrite_birthday(self):
        User.objects.filter(pk=self.user.pk).update(birth_date=date(2010, 1, 1))
        response = self.client.post(self.url, {"birth_date": "1990-01-01"})
        self.assertRedirects(response, reverse("books:my_books"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birth_date, date(2010, 1, 1))

    def test_competing_completion_preserves_first_date_and_current_balances(self):
        original_valid = BirthDateForm.is_valid

        def another_request_completes(form):
            valid = original_valid(form)
            User.objects.filter(pk=self.user.pk).update(birth_date=date(2010, 1, 1), credits=888)
            return valid

        with patch.object(BirthDateForm, "is_valid", another_request_completes):
            response = self.client.post(self.url, {"birth_date": "1990-01-01"})
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birth_date, date(2010, 1, 1))
        self.assertEqual(self.user.credits, 888)

    def test_profile_tampering_cannot_change_birthday_or_overwrite_a_concurrent_admin_correction(self):
        User.objects.filter(pk=self.user.pk).update(birth_date=date(2010, 1, 1))
        original_valid = ProfileForm.is_valid

        def administrator_corrects_date(form):
            valid = original_valid(form)
            User.objects.filter(pk=self.user.pk).update(birth_date=date(2010, 2, 1), credits=777)
            return valid

        with patch.object(ProfileForm, "is_valid", administrator_corrects_date):
            response = self.client.post(reverse("accounts:account"), {
                "form_type": "profile", "email": "corrected@example.com", "pen_name": "新筆名",
                "birth_date": "1990-01-01",
            })
        self.assertRedirects(response, reverse("accounts:account"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birth_date, date(2010, 2, 1))
        self.assertEqual(self.user.credits, 777)
        self.assertEqual(self.user.email, "corrected@example.com")
        self.assertEqual(self.user.pen_name, "新筆名")

    def test_missing_birthday_does_not_prevent_login_redirect_or_logout(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertRedirects(response, reverse("books:home"), fetch_redirect_response=False)
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("books:home"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("accounts:login")).status_code, 200)

    def test_anonymous_visitors_can_browse_public_pages_but_completion_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("books:home")).status_code, 200)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response["Location"]).path, reverse("accounts:login"))


class BirthDateMiddlewareExemptionTests(TestCase):
    def test_account_login_logout_and_payment_callbacks_reach_their_view(self):
        # 只驗證 middleware 放行，不執行回呼、不連付款服務。
        paths = [reverse(name) for name in (
            "accounts:complete_birth_date", "accounts:login", "accounts:logout",
            "admin:login", "admin:logout", "payments:ecpay_notification",
            "payments:ecpay_result", "payments:ecpay_payment_info",
        )]
        for path in paths:
            with self.subTest(path=path):
                request = RequestFactory().post(path)
                request.user = User(username="missing-birthday", birth_date=None)
                request.resolver_match = resolve(path)
                response = HttpResponse("mock view")
                get_response = Mock(return_value=response)
                middleware = BirthDateRequiredMiddleware(get_response)
                self.assertIsNone(middleware.process_view(request, Mock(), (), {}))
                self.assertIs(middleware(request), response)
                get_response.assert_called_once_with(request)

    def test_anonymous_requests_do_not_require_a_birth_date(self):
        request = RequestFactory().get(reverse("books:home"))
        request.user = AnonymousUser()
        request.resolver_match = resolve(request.path)
        middleware = BirthDateRequiredMiddleware(Mock())
        self.assertIsNone(middleware.process_view(request, Mock(), (), {}))
