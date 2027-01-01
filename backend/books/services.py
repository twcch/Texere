"""作品 LLM 的單一入口。

呼叫端只認 books.services；具體實作分別位於 llm.context、llm.messages、
llm.parsers、llm.transport。HTTP 傳送函式在這裡注入 OpenRouter adapter，
測試換掉 services._post 就能攔下所有對外請求。
"""
from collections.abc import Iterator

from core.db_errors import drop_lost_connection
from core.defaults import DEFAULT_SITE_TEXTS
from core.texts import site_text
from finops.budget import attempt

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
    """只在對外回應時套用後台文案；沒有對應文案的錯誤直接用原訊息。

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
    yield from OpenRouterClient(config, post=_post, budget=attempt).stream_chat(model_id, messages, record=record)


def complete_chat(
    model_id: str, messages: list[dict], config: LlmConfiguration,
    max_tokens: int | None = None, record: CallRecord | None = None,
    response_format: dict | None = None,
) -> str:
    """回傳完整文字；等待期間斷掉的資料庫連線先丟掉，之後才結算。"""
    try:
        return OpenRouterClient(config, post=_post, budget=attempt).complete_chat(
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
