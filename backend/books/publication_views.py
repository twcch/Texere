"""作者限定的草稿預覽、明確發布與排程發布 API。

    GET  …/publication/   預覽目前草稿、發布狀態與排程狀態
    POST …/publication/   {"expected_token"}                         立即發布（預設 action）
                          {"action": "schedule", "expected_token", "publish_at"}  排程發布（ISO 8601）
                          {"action": "cancel_schedule"}               取消排程
"""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.api import api_error, json_body

from .chapter_publication import (
    PublicationError,
    cancel_schedule,
    draft_matches_publication,
    draft_publication_token,
    publish_chapter,
    schedule_publication,
)
from .endpoints.common import audit_target
from .models import Chapter
from .utils import own_chapter


def _parse_publish_at(raw):
    """接受 ISO 8601；沒有時區就當成網站時區（作者在工作台選的本地時間）。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        value = parse_datetime(raw.strip())
    except ValueError:
        return None
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return value


def _schedule_json(chapter):
    return {
        "scheduled_publish_at": chapter.scheduled_publish_at.isoformat() if chapter.scheduled_publish_at else None,
        "schedule_note": chapter.schedule_note,
    }


def _preview_json(chapter):
    return {
        "chapter": {
            "id": chapter.pk, "title": chapter.title, "content": chapter.content,
            "word_count": chapter.word_count, "status": chapter.status,
            "published_at": chapter.published_at.isoformat() if chapter.published_at else None,
            "has_unpublished_changes": not draft_matches_publication(chapter),
            **_schedule_json(chapter),
        },
        "expected_token": draft_publication_token(chapter),
        "can_publish": (
            chapter.status != Chapter.Status.GENERATING and bool(chapter.content.strip())
        ),
    }


def _publish(request, chapter, data):
    result = publish_chapter(
        user=request.user, book_id=chapter.book_id, chapter_id=chapter.pk,
        expected_token=data.get("expected_token"),
    )
    audit_target(
        request, "chapter", chapter.pk,
        category="chapter", action="chapter.published", description="發布章節",
        details={"book_id": chapter.book_id, "unchanged": result.unchanged},
    )
    return JsonResponse({
        "chapter_id": result.chapter.pk, "published_at": result.chapter.published_at.isoformat(),
        "unchanged": result.unchanged, **_schedule_json(result.chapter),
    })


def _schedule(request, chapter, data):
    scheduled = schedule_publication(
        user=request.user, book_id=chapter.book_id, chapter_id=chapter.pk,
        expected_token=data.get("expected_token"),
        publish_at=_parse_publish_at(data.get("publish_at")),
    )
    audit_target(
        request, "chapter", chapter.pk,
        category="chapter", action="chapter.schedule_set", description="排程發布章節",
        details={
            "book_id": chapter.book_id,
            "scheduled_publish_at": scheduled.scheduled_publish_at.isoformat(),
        },
    )
    return JsonResponse({"chapter_id": scheduled.pk, **_schedule_json(scheduled)})


def _cancel_schedule(request, chapter, data):
    cancelled = cancel_schedule(user=request.user, book_id=chapter.book_id, chapter_id=chapter.pk)
    audit_target(
        request, "chapter", chapter.pk,
        category="chapter", action="chapter.schedule_cancelled", description="取消排程發布",
        details={"book_id": chapter.book_id},
    )
    return JsonResponse({"chapter_id": cancelled.pk, **_schedule_json(cancelled)})


_ACTION_HANDLERS = {"publish": _publish, "schedule": _schedule, "cancel_schedule": _cancel_schedule}


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def chapter_publication(request, book_id, chapter_id):
    chapter = own_chapter(request, book_id, chapter_id)
    if request.method == "GET":
        return JsonResponse(_preview_json(chapter))
    data = json_body(request)
    action = data.get("action", "publish")
    # action 來自 JSON，可能是陣列或物件；不是字串就不拿去查表。
    handler = _ACTION_HANDLERS.get(action) if isinstance(action, str) else None
    if handler is None:
        return api_error("publication_action", "未知的發布動作。", 400)
    try:
        return handler(request, chapter, data)
    except PublicationError as error:
        return api_error(error.code, str(error), error.status)
