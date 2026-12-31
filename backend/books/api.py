"""工作台的 JSON／SSE 端點總表：路由（config.api_urls）只從這裡取 view。

實作按資源放在 endpoints；跨資源的生成、AI 補完與構想流程在 application。
"""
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
    "generations",
]
