"""JSON over SSE 的傳輸契約與生命週期；生成與對話共用，退款與還原由各服務提供。"""
import json
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager

from django.http import StreamingHttpResponse

from .db_errors import drop_lost_connection


def sse_event(payload: dict) -> str:
    """一個 JSON payload 對應一個 SSE data event，中文保持可讀。"""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def event_stream_response(events: Iterable[str]) -> StreamingHttpResponse:
    """禁止快取與代理緩衝；可關閉的 iterator 由 Django 在 response.close 時釋放。"""
    response = StreamingHttpResponse(events, content_type="text/event-stream; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@contextmanager
def closing_upstream(upstream, logger, label: str):
    """離開時明確關閉模型串流；for 不會把 close 轉給上游，不關就要等 GC 才釋放 HTTP 連線。

    關閉失敗只記 log：不能蓋掉模型錯誤，也不能取代 GeneratorExit 而跳過已交付片段的結算。
    等待期間斷掉的資料庫連線也在這裡丟掉，之後的結算才會重新連線。
    """
    try:
        yield
    finally:
        try:
            close = getattr(upstream, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.exception("Unable to close upstream %s stream", label)
        drop_lost_connection()


class OwnedEventStream:
    """持有預扣、佔位與並行名額的 SSE 串流；讀完、讀到一半或還沒開始就關閉，都恰好收尾一次。

    generator 沒有 next() 過的話，close() 不會執行它的 finally，所以「還沒開始」要由 abandon 另外
    退款與還原。release_slot 必須冪等：正常讀完會先放掉名額，之後 Django 仍會呼叫 close()。
    """

    def __init__(
        self, stream: Callable[[], Generator[str, None, None]], abandon: Callable[[], None],
        release_slot: Callable[[], None] | None = None,
    ):
        self._stream, self._abandon, self.release_slot = stream, abandon, release_slot
        self._events = None
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._closed:
            raise StopIteration
        if self._events is None:
            self._events = self._stream()
        try:
            return next(self._events)
        except StopIteration:
            self._free_slot()
            raise

    def close(self):
        """可重複關閉。"""
        if self._closed:
            return
        self._closed = True
        try:
            if self._events is None:
                self._abandon()
            else:
                self._events.close()
        finally:
            self._free_slot()

    def _free_slot(self):
        if self.release_slot is not None:
            self.release_slot()
