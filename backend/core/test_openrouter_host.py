"""OpenRouter 位址主機白名單：後台存不進去、傳輸層也送不出去，金鑰只會到允許的主機。"""
from types import SimpleNamespace
from unittest.mock import Mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from books.llm.contracts import LlmError
from books.llm.transport import OpenRouterClient

from .hosts import openrouter_url_problem
from .models import SiteConfiguration


class OpenRouterHostAllowlistTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_site_configuration_rejects_urls_outside_the_allowlist(self):
        config = SiteConfiguration.get()
        for url in (
            "https://evil.example/api/v1",
            "http://openrouter.ai/api/v1",
            "https://openrouter.ai.evil.example/api/v1",
            "https://evil.example/?x=openrouter.ai",
            "https://user@openrouter.ai.evil.example/",
        ):
            with self.subTest(url=url):
                config.openrouter_base_url = url
                with self.assertRaises(ValidationError) as caught:
                    config.full_clean()
                self.assertIn("openrouter_base_url", caught.exception.message_dict)
        config.openrouter_base_url = "https://openrouter.ai/api/v1"
        config.full_clean()

    def test_the_allowlist_can_be_extended_by_settings(self):
        config = SiteConfiguration.get()
        config.openrouter_base_url = "https://proxy.example/v1"
        with override_settings(OPENROUTER_ALLOWED_HOSTS=("proxy.example",)):
            config.full_clean()
        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_local_addresses_are_only_allowed_in_debug(self):
        with override_settings(DEBUG=True):
            self.assertEqual(openrouter_url_problem("http://127.0.0.1:1234/v1"), "")
        with override_settings(DEBUG=False):
            self.assertNotEqual(openrouter_url_problem("http://127.0.0.1:1234/v1"), "")

    def test_transport_refuses_to_send_the_key_elsewhere(self):
        config = SimpleNamespace(
            openrouter_api_key="secret-key", openrouter_base_url="https://evil.example/v1",
            site_name_latin="Texere", llm_max_tokens=100,
        )
        post = Mock()
        with self.assertRaises(LlmError) as caught:
            OpenRouterClient(config, post=post).complete_chat("model", [])
        self.assertEqual(caught.exception.text_key, "errors.llm_base_url_blocked")
        post.assert_not_called()
