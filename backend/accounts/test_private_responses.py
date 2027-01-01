"""回應快取界線與會員表單的機密欄位。"""
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, StreamingHttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter

from .middleware import PrivateResponseMiddleware
from .models import User


class PrivateResponseMiddlewareTests(SimpleTestCase):
    """不讀取會員、資料庫或串流內容。"""

    def setUp(self):
        self.factory = RequestFactory()

    def test_public_content_and_cacheable_files_keep_their_cache_policy(self):
        def public(request):
            return HttpResponse(headers={"Cache-Control": "public, max-age=300"})

        middleware = PrivateResponseMiddleware(public)
        self.assertEqual(middleware(self.factory.get("/"))["Cache-Control"], "public, max-age=300")
        for prefix in (settings.STATIC_URL, settings.MEDIA_URL):
            request = self.factory.get(prefix + "example.webp")
            request.COOKIES[settings.SESSION_COOKIE_NAME] = "session"
            self.assertEqual(middleware(request)["Cache-Control"], "public, max-age=300")

    def test_session_cookie_set_on_the_way_out_overrides_a_public_response(self):
        def response(request):
            result = HttpResponse(headers={"Cache-Control": "public, max-age=300"})
            result.set_cookie(settings.SESSION_COOKIE_NAME, "session")
            return result

        result = PrivateResponseMiddleware(response)(self.factory.get("/"))
        self.assertIn("private", result["Cache-Control"])
        self.assertIn("no-store", result["Cache-Control"])
        self.assertNotIn("public", result["Cache-Control"])
        self.assertIn("max-age=0", result["Cache-Control"])

    def test_streaming_response_remains_unbuffered(self):
        response = StreamingHttpResponse([b"one", b"two"], headers={"Cache-Control": "no-cache"})
        result = PrivateResponseMiddleware(lambda request: response)(self.factory.get("/api/events/"))
        self.assertIn("no-store", result["Cache-Control"])
        self.assertIn("no-cache", result["Cache-Control"])
        self.assertEqual(list(result.streaming_content), [b"one", b"two"])


class PrivateResponseTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_member_pages_and_common_header_are_private(self):
        self.client.force_login(User.objects.create_user("private-member", birth_date="1990-01-01"))
        for name in ("books:home", "accounts:account", "books:my_books", "api:inbox_summary"):
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertIn("private", response["Cache-Control"])

    def test_anonymous_forms_redirects_and_api_errors_are_not_cached(self):
        for path in (reverse("accounts:register"), reverse("accounts:account"), "/api/not-found/"):
            with self.subTest(path=path):
                self.assertIn("no-store", self.client.get(path)["Cache-Control"])
        response = Client(enforce_csrf_checks=True).post(reverse("accounts:register"), {})
        self.assertEqual(response.status_code, 403)
        self.assertIn("no-store", response["Cache-Control"])

    def test_credential_and_profile_post_data_are_cleansed_for_exception_reports(self):
        self.assertFalse(settings.DEBUG)
        reporter = SafeExceptionReporterFilter()
        user = User.objects.create_user("private-member", birth_date="1990-01-01")
        for name, field in (
            ("register", "invite_code"), ("account", "old_password"), ("deactivate", "password"),
        ):
            with self.subTest(name=name):
                if name != "register":
                    self.client.force_login(user)
                response = self.client.post(reverse(f"accounts:{name}"), {field: "private-form-value"})
                filtered = reporter.get_post_parameters(response.wsgi_request)
                self.assertEqual(filtered[field], reporter.cleansed_substitute)
