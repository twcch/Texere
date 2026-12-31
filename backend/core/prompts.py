"""系統提示詞讀取：後台資料優先，缺鍵或留空時退回程式內建的預設值。"""
from .models import SystemPrompt
from .prompt_defaults import (  # noqa: F401  —— 呼叫端一併從這裡取 key
    CHAPTER_EXPAND,
    CHAPTER_EXPAND_ADULT,
    CHAPTER_GENERATE,
    CHAPTER_GENERATE_ADULT,
    CHAPTER_GENERATE_ADULT_REMINDER,
    CHAPTER_RECAP,
    CHAPTER_RECAP_ADULT,
    CHARACTER_AI_NOTES,
    CHARACTER_AI_NOTES_ADULT,
    CHAT_ASSISTANT,
    CHAT_BOOK,
    DEFAULT_SYSTEM_PROMPTS,
    PROMPT_FILL,
    PROMPT_FILL_ADULT,
)


def system_prompt(key: str) -> str:
    """取一則 system 提示。

    後台把內容清空時退回預設值——寧可送出內建提示，也不要送出空的 system 訊息，
    那會讓模型失去身分與輸出格式的約束，整章的品質當場走樣。
    """
    text = (SystemPrompt.all_prompts().get(key) or "").strip()
    if text:
        return text
    return DEFAULT_SYSTEM_PROMPTS.get(key, ("", "", ""))[2]
