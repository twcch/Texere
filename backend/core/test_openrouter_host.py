"""OpenRouter 位址主機白名單：後台存不進去、傳輸層也送不出去，金鑰只會到允許的主機。"""
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
        config.openrouter_base_url = "https://PROXY.example:8443/custom/api/v1/"
        with override_settings(OPENROUTER_ALLOWED_HOSTS=("proxy.example",)):
            config.full_clean()
            post = Mock()
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
            OpenRouterClient(config, post=post).complete_chat("model", [])
            self.assertEqual(post.call_args.args[0], config.openrouter_base_url + "chat/completions")
        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_local_addresses_are_only_allowed_in_debug(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            url = f"http://{host}:1234/v1"
            with self.subTest(host=host):
                with override_settings(DEBUG=True):
                    self.assertEqual(openrouter_url_problem(url), "")
                with override_settings(DEBUG=False):
                    self.assertNotEqual(openrouter_url_problem(url), "")

    @override_settings(DEBUG=True)
    def test_invalid_base_urls_are_rejected_before_saving_or_sending(self):
        config = SiteConfiguration.get()
        config.openrouter_api_key = "secret-key"
        post = Mock()
        for url in (
            "https://user:password@openrouter.ai/v1",
            "https://@openrouter.ai/v1",
            "https://openrouter.ai/v1?key=private",
            "https://openrouter.ai/v1?",
            "https://openrouter.ai/v1#private",
            "https://openrouter.ai/v1#",
            r"https://proxy.example\@openrouter.ai/v1",
            r"https://openrouter.ai/api\v1",
            "https://openrouter.\nai/v1",
            "https://openrouter.ai/v1\x00",
            "https://openrouter.ai:/v1",
            "https://openrouter.ai:abc/v1",
            "https://openrouter.ai:65536/v1",
            "http://localhost:0/v1",
            "http://[::1/v1",
            "http://[::1]extra:1234/v1",
        ):
            with self.subTest(url=url):
                config.openrouter_base_url = url
                with self.assertRaises(ValidationError) as caught:
                    config.full_clean()
                self.assertIn("openrouter_base_url", caught.exception.message_dict)
                with self.assertRaises(LlmError) as blocked:
                    OpenRouterClient(config, post=post).complete_chat("model", [])
                self.assertEqual(blocked.exception.text_key, "errors.llm_base_url_blocked")
                post.assert_not_called()

    def test_redirects_are_never_followed_or_read(self):
        config = SiteConfiguration.get()
        config.openrouter_api_key = "secret-key"
        client = OpenRouterClient(config)
        messages = [{"role": "user", "content": "會員作品"}]
        for streaming in (False, True):
            for status in (300, 301, 302, 303, 307, 308, 399):
                with self.subTest(streaming=streaming, status=status), patch(
                    "books.llm.transport.requests.post"
                ) as post:
                    response = post.return_value
                    response.status_code = status
                    response.headers = {"Location": "https://other.example/private"}
                    response.json.return_value = {"error": {"message": "private response"}}
                    record = Mock()
                    with self.assertRaises(LlmError) as caught:
                        if streaming:
                            list(client.stream_chat("model", messages, record=record))
                        else:
                            client.complete_chat(
                                "model", messages, record=record, response_format={"type": "json_object"},
                            )
                    error = caught.exception
                    self.assertEqual(error.text_key, "errors.llm_http")
                    self.assertEqual(error.params, {"status": status, "detail": ""})
                    self.assertNotIn("private", str(error))
                    post.assert_called_once()
                    self.assertIs(post.call_args.kwargs["allow_redirects"], False)
                    response.close.assert_called_once()
                    response.json.assert_not_called()
                    response.iter_lines.assert_not_called()
                    record.response_received.assert_called_once_with(http_status=status)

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
