"""會員與年齡授權後，取得四個補完範圍的構想建議。"""
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core.api import api_error, clean_id, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.texts import site_text

from ..application.prompt_ideas import run_prompt_ideas
from ..idea_models import PromptIdeaBatch
from ..utils import own_book, own_chapter, own_character, own_prop


@login_required
@require_POST
@never_cache
def prompt_ideas(request, book_id):
    book = own_book(request, book_id)
    data = json_body(request)
    scope = data.get("scope")
    resource_id = clean_id(data.get("resource_id"))
    if scope not in PromptIdeaBatch.Scope.values or resource_id is None:
        return api_error("ideas_request_invalid", site_text("ideas.request_invalid"), 400, billing_state="not_charged")
    if scope == PromptIdeaBatch.Scope.GLOBAL:
        if resource_id != book.pk:
            raise Http404
        resource = book
    else:
        resolve = {"chapter": own_chapter, "character": own_character, "prop": own_prop}[scope]
        resource = resolve(request, book.pk, resource_id)
    try:
        release_slot = acquire_generation_slot(request.user.pk, request)
    except SlotUnavailable as exc:
        return busy_response(exc, billing_state="not_charged")
    try:
        return run_prompt_ideas(request, book=book, resource=resource, scope=scope, data=data)
    finally:
        release_slot()
