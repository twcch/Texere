from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from core.api import api_error, json_body
from core.concurrency import slots
from core.texts import site_text


@login_required
@require_POST
def generation_queue(request):
    data = json_body(request)
    token = data.get("token")
    if isinstance(token, str) and len(token) <= 64 and data.get("action") in ("poll", "cancel"):
        result = slots.poll(request.user.pk, token, cancel=data["action"] == "cancel")
        if result is not None:
            return JsonResponse(result)
    return api_error("ai_queue_expired", site_text("queue.expired"), 409)
