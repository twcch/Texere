"""LLM 模組共用的最小合約，不依賴 Django 或資料庫。"""
from collections.abc import Mapping
from typing import Protocol


class LlmError(Exception):
    """保留原始診斷，並提供可由展示層轉換的文案識別；不讀取資料庫。"""

    def __init__(self, message: str, *, text_key: str | None = None, params: Mapping | None = None):
        super().__init__(message)
        self.text_key = text_key
        self.params = dict(params or {})


class LlmConfiguration(Protocol):
    """由 SiteConfiguration 提供；測試也能傳入簡單的設定物件。"""

    openrouter_api_key: str
    openrouter_base_url: str
    site_name_latin: str
    llm_max_tokens: int


class CallRecord(Protocol):
    """Transport 只發送稽核事件，不負責事件的資料庫儲存。"""

    def request_sent(self, **kwargs) -> None: ...

    def append_delta(self, delta: str) -> None: ...

    def response_received(self, **kwargs) -> None: ...
