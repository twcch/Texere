"""JSON／SSE API 的路由（namespace: api）。

依資源組織，與畫面路由分開；動作由 HTTP 方法表達：

    PUT    /api/books/order/
    PATCH  /api/books/<id>/
    DELETE /api/books/<id>/
    POST   /api/books/<id>/duplicate/
    POST   /api/books/<id>/workspace-visit/
    PUT    /api/books/<id>/chapters/order/
    PUT    /api/books/<id>/characters/order/
    POST   /api/books/<id>/prompt-suggestions/
    POST   /api/books/<id>/prompt-ideas/
    GET    /api/books/<id>/content/
    POST   /api/books/<id>/characters/
    PATCH  /api/books/<id>/characters/<id>/
    DELETE /api/books/<id>/characters/<id>/
    POST   /api/books/<id>/characters/<id>/profile-suggestions/
    PUT    /api/books/<id>/props/order/
    POST   /api/books/<id>/props/
    PATCH  /api/books/<id>/props/<id>/
    DELETE /api/books/<id>/props/<id>/
    POST   /api/books/<id>/props/<id>/profile-suggestions/
    POST   /api/books/<id>/chapters/
    PATCH  /api/books/<id>/chapters/<id>/
    GET    /api/books/<id>/chapters/<id>/sync/
    DELETE /api/books/<id>/chapters/<id>/
    POST   /api/books/<id>/chapters/<id>/prompt-suggestions/
    POST   /api/books/<id>/chapters/<id>/generations/
    GET    /api/books/<id>/chapters/<id>/publication/
    POST   /api/books/<id>/chapters/<id>/publication/
    GET    /api/books/<id>/chapters/<id>/revisions/
    GET    /api/books/<id>/chapters/<id>/revisions/<id>/
    POST   /api/books/<id>/chapters/<id>/revisions/<id>/restore/
    PATCH  /api/books/<id>/samples/<id>/

讀者端的閱讀進度與通知匣的未讀數：

    GET    /api/reading/books/<id>/progress/
    PUT    /api/reading/books/<id>/progress/
    DELETE /api/reading/books/<id>/progress/
    GET    /api/inbox/summary/

右下角的 AI 對話另成一組：

    GET    /api/chat/
    POST   /api/chat/conversations/
    GET    /api/chat/conversations/<id>/
    DELETE /api/chat/conversations/<id>/
    POST   /api/chat/conversations/<id>/messages/
"""
from django.urls import path

from books import api as books_api
from books import (
    inbox,
    journeys,
    publication_views,
    reader_library,
    revision_views,
    sample_views,
    story_ai,
)
from books.endpoints import chapters
from books.endpoints.ideas import prompt_ideas
from chat import api as chat_api
from ops.queue import generation_queue

app_name = "api"

urlpatterns = [
    path("ai/queue/", generation_queue, name="generation_queue"),
    path("books/<int:book_id>/chapters/<int:chapter_id>/preview/", story_ai.preview, name="generation_preview"),
    path("books/<int:book_id>/chapters/<int:chapter_id>/assist/", story_ai.assist, name="story_assist"),
    path("books/<int:book_id>/chapters/volumes/", chapters.chapter_volumes, name="chapter_volumes"),
    path("inbox/summary/", inbox.inbox_summary, name="inbox_summary"),
    path("books/<int:book_id>/workspace-visit/", journeys.workspace_visit, name="workspace_visit"),
    path("reading/books/<int:book_id>/progress/", reader_library.reading_progress, name="reading_progress"),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/publication/",
        publication_views.chapter_publication, name="chapter_publication",
    ),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/sync/",
        revision_views.chapter_sync, name="chapter_sync",
    ),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/revisions/",
        revision_views.chapter_revisions, name="chapter_revisions",
    ),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/revisions/<int:revision_id>/",
        revision_views.chapter_revision, name="chapter_revision",
    ),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/revisions/<int:revision_id>/restore/",
        revision_views.chapter_revision_restore, name="chapter_revision_restore",
    ),
    # 固定字串的路徑要排在 <int:book_id> 前面，才不會被當成書號
    path("books/order/", books_api.book_order, name="book_order"),
    path("books/<int:book_id>/", books_api.book_detail, name="book"),
    path("books/<int:book_id>/prompt-ideas/", prompt_ideas, name="prompt_ideas"),
    path("books/<int:book_id>/duplicate/", books_api.book_duplicate, name="book_duplicate"),
    path(
        "books/<int:book_id>/prompt-suggestions/",
        books_api.book_prompt_suggestions,
        name="book_prompt_suggestions",
    ),
    path("books/<int:book_id>/content/", books_api.book_content, name="book_content"),
    path(
        "books/<int:book_id>/characters/order/",
        books_api.character_order,
        name="character_order",
    ),
    path("books/<int:book_id>/characters/", books_api.character_collection, name="characters"),
    path(
        "books/<int:book_id>/characters/<int:character_id>/",
        books_api.character_detail,
        name="character",
    ),
    path(
        "books/<int:book_id>/characters/<int:character_id>/profile-suggestions/",
        books_api.character_profile_suggestions,
        name="character_profile_suggestions",
    ),
    path("books/<int:book_id>/props/order/", books_api.prop_order, name="prop_order"),
    path("books/<int:book_id>/props/", books_api.prop_collection, name="props"),
    path("books/<int:book_id>/props/<int:prop_id>/", books_api.prop_detail, name="prop"),
    path("books/<int:book_id>/samples/<int:sample_id>/", sample_views.sample_detail, name="sample"),
    path(
        "books/<int:book_id>/props/<int:prop_id>/profile-suggestions/",
        books_api.prop_profile_suggestions,
        name="prop_profile_suggestions",
    ),
    path(
        "books/<int:book_id>/chapters/order/",
        books_api.chapter_order,
        name="chapter_order",
    ),
    path("books/<int:book_id>/chapters/", books_api.chapter_collection, name="chapters"),
    path("books/<int:book_id>/chapters/<int:chapter_id>/", books_api.chapter_detail, name="chapter"),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/prompt-suggestions/",
        books_api.prompt_suggestions,
        name="prompt_suggestions",
    ),
    path(
        "books/<int:book_id>/chapters/<int:chapter_id>/generations/",
        books_api.generations,
        name="generations",
    ),
    path("chat/", chat_api.session, name="chat_session"),
    path("chat/conversations/", chat_api.conversation_collection, name="conversations"),
    path(
        "chat/conversations/<int:conversation_id>/",
        chat_api.conversation_detail,
        name="conversation",
    ),
    path(
        "chat/conversations/<int:conversation_id>/messages/",
        chat_api.message_collection,
        name="conversation_messages",
    ),
]
