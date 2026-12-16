"""工作台 JSON／SSE API 的相容匯入入口。

路由維持使用 books.api；實作按資源放在 endpoints，跨資源的 AI 補完流程
放在 application。這裡僅重匯出公開端點，避免 API 相容性綁住檔案大小。
services 保留同一模組物件，既有 books.api.services.* 測試替身仍有效。
"""
from . import services
from .endpoints.chapters import (
    chapter_collection,
    chapter_detail,
    chapter_order,
    prompt_suggestions,
)
from .endpoints.characters import (
    character_collection,
    character_detail,
    character_order,
    character_profile_suggestions,
)
from .endpoints.generation import generations
from .endpoints.library import (
    book_content,
    book_detail,
    book_duplicate,
    book_order,
    book_prompt_suggestions,
)
from .endpoints.props import (
    prop_collection,
    prop_detail,
    prop_order,
    prop_profile_suggestions,
)

__all__ = [
    "book_content", "book_detail", "book_duplicate", "book_order", "book_prompt_suggestions",
    "chapter_collection", "chapter_detail", "chapter_order", "prompt_suggestions",
    "character_collection", "character_detail", "character_order", "character_profile_suggestions",
    "prop_collection", "prop_detail", "prop_order", "prop_profile_suggestions",
    "generations", "services",
]
