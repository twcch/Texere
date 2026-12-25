"""作品 LLM 的穩定入口。

呼叫端沿用 books.services；具體實作分別位於 llm.context、llm.messages、
llm.parsers、llm.transport。HTTP 傳送函式在此注入，既有整合測試仍可替換
services._post 或 services.requests.post，不需更動業務程式。
"""
from collections.abc import Iterator

import requests as requests  # 保留既有 HTTP 測試的 patch 入口。

from core.db_errors import drop_lost_connection
from core.defaults import DEFAULT_SITE_TEXTS
from core.texts import site_text

from .llm.context import (
    PROP_HEADING,
    REFERENCE_CONTEXT_LIMIT,
    book_basics_context,
    book_chat_context,
    book_identity_context,
    chapter_characters,
    chapters_context,
    characters_context,
    generation_character_blocks,
    props_context,
)
from .llm.contracts import CallRecord, LlmConfiguration, LlmError
from .llm.messages import (
    character_ai_note_messages,
    expansion_messages,
    generation_messages,
    prompt_fill_messages,
)
from .llm.parsers import (
    EMPTY_FILL_ERROR,
    load_prompt_fill,
    parse_character_ai_note_updates,
    parse_prompt_fill,
)
from .llm.transport import (
    JSON_OBJECT_FORMAT,
    OpenRouterClient,
    _post,
)


def llm_error_message(error: LlmError) -> str:
    """只在對外回應時套用後台文案；未知錯誤仍保留舊訊息與測試替身契約。

    稽核記錄繼續使用 str(error)，不會因管理員改文案而失去供應商診斷。
    """
    if error.text_key not in DEFAULT_SITE_TEXTS:
        return str(error)
    return site_text(error.text_key, **error.params)


def stream_chat(
    model_id: str, messages: list[dict], config: LlmConfiguration,
    record: CallRecord | None = None,
) -> Iterator[str]:
    """逐段產生文字；HTTP 與稽核生命週期交給 OpenRouter adapter。"""
    yield from OpenRouterClient(config, post=_post).stream_chat(model_id, messages, record=record)


def complete_chat(
    model_id: str, messages: list[dict], config: LlmConfiguration,
    max_tokens: int | None = None, record: CallRecord | None = None,
    response_format: dict | None = None,
) -> str:
    """回傳完整文字，保留所有呼叫端既有的參數與替換入口；等待期間斷掉的資料庫連線先丟掉，之後才結算。"""
    try:
        return OpenRouterClient(config, post=_post).complete_chat(
            model_id, messages, max_tokens=max_tokens, record=record, response_format=response_format,
        )
    finally:
        drop_lost_connection()


__all__ = [
    "LlmError",
    "llm_error_message",
    "stream_chat",
    "complete_chat",
    "JSON_OBJECT_FORMAT",
    "PROP_HEADING",
    "REFERENCE_CONTEXT_LIMIT",
    "chapter_characters",
    "generation_character_blocks",
    "book_identity_context",
    "book_basics_context",
    "characters_context",
    "props_context",
    "chapters_context",
    "book_chat_context",
    "generation_messages",
    "expansion_messages",
    "character_ai_note_messages",
    "prompt_fill_messages",
    "EMPTY_FILL_ERROR",
    "parse_character_ai_note_updates",
    "load_prompt_fill",
    "parse_prompt_fill",
]
