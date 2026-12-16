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

from audit.services import set_audit_context
from core.api import api_error, json_body

from .chapter_publication import (
    PublicationError,
    cancel_schedule,
    draft_matches_publication,
    draft_publication_token,
    publish_chapter,
    schedule_publication,
)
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


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def chapter_publication(request, book_id, chapter_id):
    chapter = own_chapter(request, book_id, chapter_id)
    if request.method == "GET":
        return JsonResponse({
            "chapter": {
                "id": chapter.pk, "title": chapter.title, "content": chapter.content,
                "word_count": chapter.word_count, "status": chapter.status,
                "published_at": chapter.published_at.isoformat() if chapter.published_at else None,
                "has_unpublished_changes": not draft_matches_publication(chapter),
                **_schedule_json(chapter),
            },
            "expected_token": draft_publication_token(chapter),
            "can_publish": chapter.status != Chapter.Status.GENERATING and bool(chapter.content.strip()),
        })
    data = json_body(request)
    action = data.get("action", "publish")
    try:
        if action == "schedule":
            scheduled = schedule_publication(
                user=request.user, book_id=book_id, chapter_id=chapter_id,
                expected_token=data.get("expected_token"), publish_at=_parse_publish_at(data.get("publish_at")),
            )
            set_audit_context(
                request, category="chapter", action="chapter.schedule_set", description="排程發布章節",
                target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
                details={"book_id": book_id, "scheduled_publish_at": scheduled.scheduled_publish_at.isoformat()},
            )
            return JsonResponse({"chapter_id": scheduled.pk, **_schedule_json(scheduled)})
        if action == "cancel_schedule":
            cancelled = cancel_schedule(user=request.user, book_id=book_id, chapter_id=chapter_id)
            set_audit_context(
                request, category="chapter", action="chapter.schedule_cancelled", description="取消排程發布",
                target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
                details={"book_id": book_id},
            )
            return JsonResponse({"chapter_id": cancelled.pk, **_schedule_json(cancelled)})
        if action != "publish":
            return api_error("publication_action", "未知的發布動作。", 400)
        result = publish_chapter(
            user=request.user, book_id=book_id, chapter_id=chapter_id,
            expected_token=data.get("expected_token"),
        )
    except PublicationError as error:
        return api_error(error.code, str(error), error.status)
    set_audit_context(
        request, category="chapter", action="chapter.published", description="發布章節",
        target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
        details={"book_id": book_id, "unchanged": result.unchanged},
    )
    return JsonResponse({
        "chapter_id": result.chapter.pk, "published_at": result.chapter.published_at.isoformat(),
        "unchanged": result.unchanged, **_schedule_json(result.chapter),
    })
