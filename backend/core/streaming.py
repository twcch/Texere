"""JSON over SSE 的傳輸契約；生成與對話共用，業務清理由各服務負責。"""
import json
from collections.abc import Iterable

from django.http import StreamingHttpResponse


def sse_event(payload: dict) -> str:
    """一個 JSON payload 對應一個 SSE data event，中文保持可讀。"""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def event_stream_response(events: Iterable[str]) -> StreamingHttpResponse:
    """禁止快取與代理緩衝；可關閉的 iterator 由 Django 在 response.close 時釋放。"""
    response = StreamingHttpResponse(events, content_type="text/event-stream; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
