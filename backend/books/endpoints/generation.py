"""章節生成端點：成功時回 SSE 串流，其餘回 JSON 錯誤。流程本身在 application.generation。"""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from audit.services import set_audit_context
from core.api import api_error
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.streaming import OwnedEventStream, event_stream_response

from ..application.generation import GenerationRejected, plan_generation, start_generation
from ..models import Chapter
from ..utils import own_chapter


def _rejection(refusal: GenerationRejected) -> JsonResponse:
    return api_error(refusal.code, refusal.message, refusal.status, **refusal.extra)


@login_required
@require_POST
def generations(request, book_id, chapter_id):
    """POST：生成本章。成功時回 text/event-stream 逐段串流，失敗時回 JSON 錯誤。"""
    chapter = own_chapter(request, book_id, chapter_id)
    try:
        plan = plan_generation(request, chapter)
    except GenerationRejected as refusal:
        return _rejection(refusal)
    set_audit_context(
        request,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk}",
        details={
            **plan.audit_details(),
            "recap_estimated_credits": plan.estimates.recap,
            "is_regeneration": chapter.status == Chapter.Status.DONE,
            "mode": plan.mode.name,
        },
    )
    brief = plan.brief()

    # 名額滿時不能改動章節、版本或預扣；先取得名額，再搶佔生成權。
    try:
        release_slot = acquire_generation_slot(request.user.pk)
    except SlotUnavailable as exc:
        return busy_response(exc)
    try:
        generation = start_generation(request, plan, brief)
    except GenerationRejected as refusal:
        release_slot()
        return _rejection(refusal)
    except Exception:
        release_slot()
        raise
    return event_stream_response(OwnedEventStream(generation.events, generation.abandon, release_slot))
