"""物件 CRUD、章節出場關聯與排序。"""
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import set_audit_context
from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import PropPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..models import Prop
from ..utils import (
    MAX_PROP_PROFILE_CHARS,
    MAX_PROPS_PER_BOOK,
    clean_prompt_details,
    own_book,
    own_prop,
    replace_prompt_details,
)
from .common import _clean_chapter_ids, _clean_order_ids, _update_order


def _prop_json(prop) -> dict:
    """一個物件在 API 裡的形狀。物件沒有定位也沒有 AI 註記，比角色單純。"""
    return {
        "id": prop.pk,
        "name": prop.name,
        "summary": prop.summary,
        "profile": prop.profile,
        "prompt_details": [
            {"label": d.label, "value": d.value} for d in prop.prompt_details.all()
        ],
        "chapter_ids": list(prop.chapters.values_list("pk", flat=True)),
    }

def _prop_fields(data: dict, prop) -> list[str]:
    """把送來的欄位寫進物件，回傳實際更動的欄位名。"""
    fields = []
    if "name" in data:
        name = str(data["name"]).strip()[:60]
        if name:   # 物件名不能清空
            prop.name = name
            fields.append("name")
    if "summary" in data:
        prop.summary = str(data["summary"]).strip()[:200]
        fields.append("summary")
    if "profile" in data:
        prop.profile = str(data["profile"])[:MAX_PROP_PROFILE_CHARS]
        fields.append("profile")
    return fields

def _save_prop_details(data: dict, prop) -> bool:
    """物件的細項獨立於欄位存，回傳這次有沒有動到。"""
    details = clean_prompt_details(data.get("prompt_details"))
    if details is None:
        return False
    replace_prompt_details(prop.prompt_details, details)
    return True

def _save_prop_chapters(data: dict, prop) -> bool:
    """物件出現在哪幾章。M2M 不能走 update_fields，另外存。

    只認得同一本書的章節，其餘一律忽略。
    """
    wanted = _clean_chapter_ids(data.get("chapter_ids"))
    if wanted is None:
        return False
    prop.chapters.set(prop.book.chapters.filter(pk__in=wanted).values_list("pk", flat=True))
    return True

@login_required
@require_POST
def prop_collection(request, book_id):
    """POST：新增一個物件。"""
    book = own_book(request, book_id)
    if book.props.count() >= MAX_PROPS_PER_BOOK:
        return api_error(
            "too_many_props", site_text("errors.too_many_props", n=MAX_PROPS_PER_BOOK), 409,
        )
    data = json_body(request)
    prop = Prop(book=book, name=site_text("prop.untitled"))
    _prop_fields(data, prop)
    prop.sort_order = (book.props.aggregate(m=Max("sort_order"))["m"] or 0) + 1
    prop.save()
    _save_prop_details(data, prop)
    _save_prop_chapters(data, prop)
    set_audit_context(
        request,
        target_type="prop",
        target_id=prop.pk,
        target_repr=f"物件 #{prop.pk}",
        details={"book_id": book.pk},
    )
    return JsonResponse(_prop_json(prop), status=201)

@login_required
@require_http_methods(["PATCH", "DELETE"])
def prop_detail(request, book_id, prop_id):
    """PATCH 修改物件（送什麼改什麼）；DELETE 刪掉物件。"""
    prop = own_prop(request, book_id, prop_id)
    if request.method == "DELETE":
        prop.delete()
        set_audit_context(
            request,
            target_type="prop",
            target_id=prop_id,
            target_repr=f"物件 #{prop_id}",
            details={"book_id": book_id},
        )
        return JsonResponse({"id": prop_id})
    data = json_body(request)
    fields = _prop_fields(data, prop)
    if fields:
        prop.save(update_fields=fields + ["updated_at"])
    if _save_prop_details(data, prop):
        fields.append("prompt_details")
    if _save_prop_chapters(data, prop):
        fields.append("chapters")
    if "prompt_details" in fields or "chapters" in fields:
        prop.save(update_fields=["updated_at"])
    set_audit_context(
        request,
        target_type="prop",
        target_id=prop.pk,
        target_repr=f"物件 #{prop.pk}",
        details={"book_id": book_id, "changed_fields": fields},
    )
    return JsonResponse(_prop_json(prop))

@login_required
@require_http_methods(["PUT"])
def prop_order(request, book_id):
    """PUT：整批調整物件順序；順序即寫進提示的順序。"""
    book = own_book(request, book_id)
    ids = _clean_order_ids(json_body(request).get("ids"))
    existing = set(book.props.values_list("pk", flat=True))
    if ids is None or set(ids) != existing:
        return api_error("invalid_order", site_text("errors.invalid_order"), 400)
    with transaction.atomic():
        _update_order(book.props.all(), ids)
    set_audit_context(
        request,
        target_type="book",
        target_id=book.pk,
        target_repr=f"作品 #{book.pk}",
        details={"prop_ids": ids},
    )
    return JsonResponse({"ids": ids})


@login_required
@require_POST
def prop_profile_suggestions(request, book_id, prop_id):
    """補完物件設定；上下文僅包含作品簡介與其他物件。"""
    prop = own_prop(request, book_id, prop_id)
    return run_prompt_fill(request, PropPromptFill(prop))
