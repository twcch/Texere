"""登入／註冊依明確來源接續；無來源回首頁，不強迫選角色。"""
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from core.models import SiteConfiguration

from .models import User


class AuthIntentTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="intent-member", password="Intent-secret-913!", birth_date="1990-01-01")
        config = SiteConfiguration.get()
        config.registration_mode = "open"
        config.save()

    def test_login_respects_explicit_intent_and_safe_next_wins(self):
        for intent, route in [("read", "books:shelf"), ("write", "books:my_books"), ("invalid", "books:home")]:
            response = self.client.post(reverse("accounts:login"), {"username": self.user.username, "password": "Intent-secret-913!", "intent": intent})
            self.assertRedirects(response, reverse(route), fetch_redirect_response=False)
            self.client.logout()
        response = self.client.post(reverse("accounts:login"), {"username": self.user.username, "password": "Intent-secret-913!", "intent": "write", "next": reverse("books:reading_library")})
        self.assertRedirects(response, reverse("books:reading_library"), fetch_redirect_response=False)

    def test_registration_keeps_intent_through_errors_and_uses_intended_destination(self):
        for intent, route in [("read", "books:shelf"), ("write", "books:my_books")]:
            response = self.client.post(reverse("accounts:register"), {"intent": intent})
            self.assertEqual(response.context["auth_intent"], intent)
            self.assertContains(response, 'name="intent" value="' + intent + '"')
            response = self.client.post(reverse("accounts:register"), {"intent": intent, "username": "new-" + intent,
                "email": intent + "@example.com", "birth_date": "1990-01-01", "password1": "Intent-secret-913!", "password2": "Intent-secret-913!"})
            self.assertRedirects(response, reverse(route), fetch_redirect_response=False)
            self.client.logout()

    def test_all_creator_ctas_and_header_switches_keep_write_intent_and_invite_notice(self):
        from html.parser import HTMLParser
        from urllib.parse import parse_qs, urlsplit

        class Links(HTMLParser):
            def __init__(self, content):
                super().__init__()
                self.hrefs = []
                self.feed(content.decode())
            def handle_starttag(self, tag, attrs):
                if tag == 'a':
                    self.hrefs.append(dict(attrs).get('href', ''))

        config = SiteConfiguration.get()
        config.registration_mode = 'invite'
        config.save()
        response = self.client.get('/')
        expected = reverse('accounts:register') + '?intent=write'
        self.assertGreaterEqual(Links(response.content).hrefs.count(expected), 3)
        self.assertContains(response, '目前註冊採邀請制', count=1)
        for route in ['accounts:register', 'accounts:login']:
            response = self.client.get(reverse(route), {'intent': 'write', 'next': '/books/?state=finished'})
            for link in Links(response.content).hrefs:
                if link != expected and urlsplit(link).path in [reverse('accounts:login'), reverse('accounts:register')]:
                    query = parse_qs(urlsplit(link).query)
                    self.assertEqual(query.get('intent'), ['write'])
                    self.assertEqual(query.get('next'), ['/books/?state=finished'])
        response = self.client.get(reverse('accounts:register'), {'intent': 'write', 'next': 'https://evil.example/'})
        self.assertNotContains(response, 'evil.example')
        self.assertEqual(response.context['creator_entry_url'], expected)
