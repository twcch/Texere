"""SSE 共用傳輸契約，避免兩個功能各自演化出不同格式。"""
import json
from unittest.mock import Mock

from django.test import SimpleTestCase

from .streaming import event_stream_response, sse_event


class EventStreamTests(SimpleTestCase):
    def test_payload_newlines_do_not_split_the_event(self):
        payload = {"delta": "繁體中文\n第二行\r\n第三行"}
        event = sse_event(payload)
        self.assertTrue(event.endswith("\n\n"))
        self.assertEqual(event.count("\n\n"), 1)
        self.assertEqual(json.loads(event.removeprefix("data: ")), payload)

    def test_response_closes_owned_iterator_even_without_reading(self):
        class Events:
            close = Mock()

            def __iter__(self):
                return iter(())

        events = Events()
        response = event_stream_response(events)
        self.assertEqual(response["Content-Type"], "text/event-stream; charset=utf-8")
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        response.close()
        events.close.assert_called_once_with()
