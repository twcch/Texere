"""LLM 邊界回歸：資源釋放、失敗形狀與修補時的作者文字保全。"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import requests

from . import services
from .llm.contracts import LlmError
from .llm.parsers import parse_character_ai_note_updates, parse_prompt_fill, repair_json
from .llm.transport import OpenRouterClient


class OpenRouterClientTests(TestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            openrouter_api_key="test-key",
            openrouter_base_url="https://openrouter.ai/v1/",
            site_name_latin="Texere",
            llm_max_tokens=4096,
        )

    def response(self, status=200, content="完整文字"):
        response = MagicMock(spec=requests.Response)
        response.status_code = status
        response.json.return_value = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        }
        return response

    def stream_response(self, events):
        response = self.response()
        response.iter_lines.return_value = iter(
            "data: " + json.dumps(event, ensure_ascii=False) for event in events
        )
        return response

    def test_retry_closes_first_response_before_sending_again(self):
        rejected, accepted = self.response(422), self.response()

        def send(*args, **kwargs):
            if rejected.close.called:
                return accepted
            return rejected

        post = Mock(side_effect=send)
        client = OpenRouterClient(self.config, post=post)
        self.assertEqual(
            client.complete_chat("model", [], response_format={"type": "json_object"}),
            "完整文字",
        )
        self.assertEqual(post.call_count, 2)
        self.assertIn("response_format", post.call_args_list[0].args[1])
        self.assertNotIn("response_format", post.call_args_list[1].args[1])
        rejected.close.assert_called_once()
        accepted.close.assert_called_once()

    def test_retry_cannot_repeat_after_the_parameter_was_removed(self):
        replies = [self.response(400), self.response(400)]
        post = Mock(side_effect=replies)
        with self.assertRaises(LlmError):
            OpenRouterClient(self.config, post=post).complete_chat(
                "model", [], response_format={"type": "json_object"},
            )
        self.assertEqual(post.call_count, 2)
        for response in replies:
            response.close.assert_called_once()

    def test_invalid_completion_and_http_errors_always_close_response(self):
        for response in (self.response(429), self.response(content=None)):
            with self.subTest(status=response.status_code), self.assertRaises(LlmError):
                OpenRouterClient(self.config, post=Mock(return_value=response)).complete_chat("model", [])
            response.close.assert_called_once()

    def test_http_errors_carry_presentation_keys_and_keep_original_diagnostics(self):
        cases = {
            401: "errors.llm_key_invalid",
            402: "errors.llm_provider_credits",
            404: "errors.llm_model_missing",
            429: "errors.llm_rate_limited",
            503: "errors.llm_http",
        }
        for status, text_key in cases.items():
            response = self.response(status)
            response.json.return_value = {"error": {"message": "upstream detail {not_a_template}"}}
            with self.subTest(status=status), self.assertRaises(LlmError) as caught:
                OpenRouterClient(self.config, post=Mock(return_value=response)).complete_chat("model", [])
            error = caught.exception
            self.assertEqual(error.text_key, text_key)
            self.assertIn("OpenRouter", str(error))
            if status == 503:
                self.assertEqual(error.params, {"status": 503, "detail": "upstream detail {not_a_template}"})
                self.assertEqual(str(error), "OpenRouter 回應錯誤（503）upstream detail {not_a_template}")
            else:
                self.assertEqual(error.params, {})
            response.close.assert_called_once()

    def test_connection_failures_tag_only_the_public_error_type(self):
        with patch("books.llm.transport.requests.post", side_effect=requests.Timeout("private address")):
            with self.assertRaises(LlmError) as caught:
                OpenRouterClient(self.config).complete_chat("model", [])
        self.assertEqual(caught.exception.text_key, "errors.llm_connection")
        self.assertEqual(caught.exception.params, {"error_type": "Timeout"})
        self.assertNotIn("private address", str(caught.exception))

    def test_invalid_completions_distinguish_format_from_empty_content(self):
        for body, key in [
            ({}, "errors.llm_response_format"),
            ({"choices": [{"message": {"content": None}}]}, "errors.llm_empty_content"),
        ]:
            response = self.response()
            response.json.return_value = body
            with self.subTest(body=body), self.assertRaises(LlmError) as caught:
                OpenRouterClient(self.config, post=Mock(return_value=response)).complete_chat("model", [])
            self.assertEqual(caught.exception.text_key, key)

    def test_midstream_connection_failure_retains_received_text_and_closes(self):
        response = self.response()

        def lines():
            yield 'data: {"choices": [{"delta": {"content": "已收到"}}]}'
            raise requests.ConnectionError("private upstream connection detail")

        response.iter_lines.return_value = lines()
        record = Mock()
        stream = OpenRouterClient(self.config, post=Mock(return_value=response)).stream_chat(
            "model", [], record=record,
        )
        self.assertEqual(next(stream), "已收到")
        with self.assertRaisesRegex(LlmError, "串流連線中斷：ConnectionError") as caught:
            next(stream)
        self.assertEqual(caught.exception.text_key, "errors.llm_stream_connection")
        self.assertEqual(caught.exception.params, {"error_type": "ConnectionError"})
        self.assertNotIn("private upstream", str(caught.exception))
        record.append_delta.assert_called_once_with("已收到")
        response.close.assert_called_once()

    def test_stopping_the_consumer_closes_the_open_stream(self):
        response = self.stream_response([
            {"choices": [{"delta": {"content": "第一段"}}]},
            {"choices": [{"delta": {"content": "第二段"}}]},
        ])
        stream = OpenRouterClient(self.config, post=Mock(return_value=response)).stream_chat("model", [])
        self.assertEqual(next(stream), "第一段")
        stream.close()
        response.close.assert_called_once()

    def test_malformed_stream_shapes_raise_the_domain_error(self):
        events = [
            None,
            [],
            {"choices": 1},
            {"choices": [None]},
            {"choices": [{"delta": "not an object"}]},
            {"choices": [{"delta": {"content": ["not text"]}}]},
            {"error": "upstream error"},
        ]
        for event in events:
            response = self.stream_response([event])
            with self.subTest(event=event), self.assertRaises(LlmError) as caught:
                list(OpenRouterClient(self.config, post=Mock(return_value=response)).stream_chat("model", []))
            key = "errors.llm_stream_interrupted" if isinstance(event, dict) and "error" in event else "errors.llm_stream_format"
            self.assertEqual(caught.exception.text_key, key)
            response.close.assert_called_once()

    def test_stream_error_without_provider_detail_has_its_own_editable_copy(self):
        response = self.stream_response([{"error": {"code": 503}}])
        with self.assertRaises(LlmError) as caught:
            list(OpenRouterClient(self.config, post=Mock(return_value=response)).stream_chat("model", []))
        self.assertEqual(caught.exception.text_key, "errors.llm_stream_unknown")
        self.assertEqual(caught.exception.params, {})
        self.assertEqual(str(caught.exception), "模型回應中斷：未知錯誤")

    def test_usage_only_events_and_null_delta_remain_supported(self):
        response = self.stream_response([
            {"choices": [{"delta": {"content": "你好"}}]},
            {"choices": [{"delta": None, "finish_reason": "stop"}]},
            {"choices": None, "usage": {"total_tokens": 12}},
        ])
        record = Mock()
        result = list(OpenRouterClient(self.config, post=Mock(return_value=response)).stream_chat(
            "model", [], record=record,
        ))
        self.assertEqual(result, ["你好"])
        self.assertEqual(response.encoding, "utf-8")
        record.response_received.assert_called_with(meta={
            "finish_reason": "stop", "usage": {"total_tokens": 12},
        })

    def test_whitespace_api_key_fails_before_sending_the_http_request(self):
        self.config.openrouter_api_key = "  "
        with patch("books.llm.transport.requests.post") as post, self.assertRaises(LlmError) as caught:
            OpenRouterClient(self.config).complete_chat("model", [])
        self.assertEqual(caught.exception.text_key, "errors.no_api_key")
        post.assert_not_called()

    def test_facade_keeps_its_existing_transport_replacement_point(self):
        response = self.response()
        with patch("books.services._post", return_value=response) as post:
            self.assertEqual(services.complete_chat("model", [], self.config), "完整文字")
        self.assertEqual(post.call_args.args[0], "https://openrouter.ai/v1/chat/completions")

    def test_transport_and_parsers_import_without_loading_django(self):
        result = subprocess.run(
            [sys.executable, "-c", (
                "import sys; import books.llm.transport; import books.llm.parsers; "
                "assert not any(name == 'django' or name.startswith('django.') for name in sys.modules)"
            )],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_legacy_or_unknown_error_keeps_its_message_without_reading_copy(self):
        with patch("books.services.site_text") as read_copy:
            for error in [LlmError("舊訊息"), LlmError("舊訊息", text_key="unknown.error")]:
                self.assertEqual(services.llm_error_message(error), "舊訊息")
        read_copy.assert_not_called()


class JsonRepairContentTests(TestCase):
    def test_parser_errors_keep_diagnostics_and_expose_presentation_keys(self):
        for parse, args, key in [
            (parse_prompt_fill, ("invalid JSON",), "errors.llm_empty_fields"),
            # 角色註記錯誤只寫稽核，對外另有 studio.character_ai_notes_warning。
            (parse_character_ai_note_updates, ("invalid JSON", [1]), None),
        ]:
            with self.subTest(key=key), self.assertRaises(LlmError) as caught:
                parse(*args)
            self.assertEqual(caught.exception.text_key, key)
            self.assertIn("模型沒有回傳可用", str(caught.exception))

    def test_repair_keeps_commas_before_brackets_inside_author_text(self):
        value = '符號 ,] 與 , } 必須原樣保留；引號 " 及反斜線 \\ 也是。'
        raw = json.dumps({"fields": [{"label": "語法", "value": value}], "supplement": ""})
        broken = raw.replace('}], "supplement"', '}]], "supplement"')
        rows, _, _ = parse_prompt_fill(broken)
        self.assertEqual(rows, [{"label": "語法", "value": value}])

    def test_character_notes_use_the_same_content_preserving_repair(self):
        raw = '{"updates": [{"character_id": 8, "note": "記住 ,] 這組符號"}],}'
        self.assertEqual(parse_character_ai_note_updates(raw, [8]), {8: "記住 ,] 這組符號"})

    def test_invalid_character_ids_never_target_another_character_or_drop_valid_notes(self):
        invalid_ids = [True, False, 8.9, 8.0, float("inf"), float("nan"), None,
                       {}, [], "²", "8.9", "9" * 5000, -8, 0]
        for invalid_id in invalid_ids:
            raw = json.dumps({"updates": [
                {"character_id": invalid_id, "note": "不能指派這一筆"},
                {"character_id": 8, "note": "合法角色的新增事實"},
            ]})
            with self.subTest(character_id=repr(invalid_id)[:30]):
                self.assertEqual(parse_character_ai_note_updates(raw, [8]), {
                    8: "合法角色的新增事實",
                })

    def test_character_ids_accept_decimal_strings_in_lists_and_object_keys(self):
        for updates in ([{"character_id": " ８ ", "note": "有效增量"}], {"8": "有效增量"}):
            with self.subTest(updates=updates):
                self.assertEqual(parse_character_ai_note_updates(
                    json.dumps({"updates": updates}), [8],
                ), {8: "有效增量"})

    def test_invalid_allowed_character_ids_cannot_expand_the_roster(self):
        raw = '{"updates": [{"character_id": 8, "note": "不在合法角色清單"}]}'
        self.assertEqual(parse_character_ai_note_updates(raw, [8.9, True, "8.9"]), {})

    def test_structural_trailing_commas_are_still_removed(self):
        self.assertEqual(json.loads(repair_json('{"values": ["甲", ],}')), {"values": ["甲"]})

    def test_truncated_backslash_at_end_of_string_is_retained(self):
        raw = '{"fields": [{"label": "路徑", "value": "end' + "\\"
        rows, _, _ = parse_prompt_fill(raw)
        self.assertEqual(rows[0]["value"], "end\\")
