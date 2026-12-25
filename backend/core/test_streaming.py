"""SSE 共用傳輸契約，避免兩個功能各自演化出不同格式。"""
import json
from unittest.mock import Mock

from django.test import SimpleTestCase

from .streaming import OwnedEventStream, event_stream_response, sse_event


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


class OwnedEventStreamTests(SimpleTestCase):
    """預扣、佔位與名額各自只能收尾一次，不論串流在哪個時間點結束。"""

    def setUp(self):
        self.log = []

    def stream(self, *, close_error=None):
        def events():
            try:
                yield "一"
                yield "二"
            finally:
                self.log.append("settled")
                if close_error:
                    raise close_error

        return OwnedEventStream(
            events, abandon=lambda: self.log.append("abandoned"), release_slot=lambda: self.log.append("released"),
        )

    def test_closed_before_the_first_event_is_abandoned_instead_of_settled(self):
        stream = self.stream()
        stream.close()
        stream.close()
        self.assertEqual(self.log, ["abandoned", "released"])
        self.assertEqual(list(stream), [])

    def test_closed_halfway_settles_what_was_delivered(self):
        stream = self.stream()
        self.assertEqual(next(stream), "一")
        stream.close()
        self.assertEqual(self.log, ["settled", "released"])
        self.assertEqual(list(stream), [])

    def test_read_to_the_end_frees_the_slot_without_waiting_for_close(self):
        stream = self.stream()
        self.assertEqual(list(stream), ["一", "二"])
        self.assertEqual(self.log, ["settled", "released"])
        stream.close()   # Django 之後仍會關一次；釋放名額本身是冪等的
        self.assertEqual(set(self.log[2:]), {"released"})

    def test_a_failure_while_closing_still_frees_the_slot(self):
        for started in (False, True):
            with self.subTest(started=started):
                self.log.clear()
                stream = self.stream(close_error=RuntimeError("結算失敗"))
                if started:
                    next(stream)
                else:
                    stream._abandon = Mock(side_effect=RuntimeError("還原失敗"))
                with self.assertRaises(RuntimeError):
                    stream.close()
                self.assertEqual(self.log[-1], "released")
