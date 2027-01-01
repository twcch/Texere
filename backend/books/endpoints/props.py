"""物件 CRUD、章節出場關聯與排序。"""
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST

from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import PropPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..field_versions import FieldPatch, field_versions
from ..models import Prop
from ..utils import (
    MAX_PROP_PROFILE_CHARS,
    MAX_PROPS_PER_BOOK,
    own_book,
    own_prop,
)
from .common import (
    audit_target,
    check_order,
    clean_order_ids,
    next_position,
    part_json,
    save_part_relations,
    set_part_fields,
    update_order,
)


def _prop_json(prop) -> dict:
    """一個物件在 API 裡的形狀。物件沒有定位也沒有 AI 註記，比角色單純。"""
    return part_json(prop, "name", "summary", "profile")


@login_required
@require_POST
@transaction.atomic
def prop_collection(request, book_id):
    """POST：新增一個物件。"""
    book = own_book(request, book_id)
    if book.props.count() >= MAX_PROPS_PER_BOOK:
        return api_error(
            "too_many_props", site_text("errors.too_many_props", n=MAX_PROPS_PER_BOOK), 409,
        )
    data = json_body(request)
    prop = Prop(book=book, name=site_text("prop.untitled"))
    set_part_fields(data, prop, MAX_PROP_PROFILE_CHARS)
    prop.sort_order = next_position(book.props)
    prop.save()
    save_part_relations(data, prop)
    audit_target(request, "prop", prop.pk, details={"book_id": book.pk})
    payload = _prop_json(prop)
    payload["field_versions"] = field_versions(prop, current=payload)
    return JsonResponse(payload, status=201)


def _delete_prop(request, prop) -> JsonResponse:
    prop_id = prop.pk
    prop.delete()
    audit_target(request, "prop", prop_id, details={"book_id": prop.book_id})
    return JsonResponse({"id": prop_id})


def _update_prop(request, prop) -> JsonResponse:
    patch = FieldPatch(prop, json_body(request))
    if patch.conflict:
        return patch.conflict
    data = patch.data
    fields = set_part_fields(data, prop, MAX_PROP_PROFILE_CHARS)
    if fields:
        prop.save(update_fields=fields + ["updated_at"])
    if relations := save_part_relations(data, prop):
        fields += relations
        prop.save(update_fields=["updated_at"])
    audit_target(
        request, "prop", prop.pk, details={"book_id": prop.book_id, "changed_fields": fields},
    )
    return JsonResponse(patch.result(_prop_json(prop)))


@login_required
@require_http_methods(["PATCH", "DELETE"])
@transaction.atomic
def prop_detail(request, book_id, prop_id):
    """PATCH 修改物件（送什麼改什麼）；DELETE 刪掉物件。"""
    prop = own_prop(request, book_id, prop_id)
    if request.method == "DELETE":
        return _delete_prop(request, prop)
    return _update_prop(request, prop)


@login_required
@require_http_methods(["PUT"])
@transaction.atomic
def prop_order(request, book_id):
    """PUT：整批調整物件順序；順序即寫進提示的順序。"""
    book = own_book(request, book_id)
    data = json_body(request)
    ids = clean_order_ids(data.get("ids"))
    if error := check_order(data, ids, list(book.props.values_list("pk", flat=True))):
        return error
    update_order(book.props.all(), ids)
    audit_target(request, "book", book.pk, details={"prop_ids": ids})
    return JsonResponse({"ids": ids})


@login_required
@require_POST
def prop_profile_suggestions(request, book_id, prop_id):
    """補完物件設定；上下文僅包含作品簡介與其他物件。"""
    prop = own_prop(request, book_id, prop_id)
    return run_prompt_fill(request, PropPromptFill(prop))
