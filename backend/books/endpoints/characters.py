"""角色 CRUD、章節出場關聯與排序。"""
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST

from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import CharacterPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..field_versions import FieldPatch, field_versions
from ..models import Character
from ..utils import (
    MAX_CHARACTER_AI_NOTES_CHARS,
    MAX_CHARACTER_PROFILE_CHARS,
    MAX_CHARACTERS_PER_BOOK,
    own_book,
    own_character,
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


def _character_json(character) -> dict:
    """一個角色在 API 裡的形狀，含細項與出場章節。"""
    return part_json(character, "role", "name", "summary", "profile", "ai_notes")


def _character_fields(data: dict, character) -> list[str]:
    """把送來的欄位寫進角色，回傳實際更動的欄位名。"""
    fields = set_part_fields(data, character, MAX_CHARACTER_PROFILE_CHARS)
    if "ai_notes" in data:
        # 這是作者與章節生成後的 AI 共同維護欄位；不放進
        # _fill_request / character_profile_suggestions，所以「AI 補完提示」永遠不會動它。
        character.ai_notes = str(data["ai_notes"])[:MAX_CHARACTER_AI_NOTES_CHARS]
        fields.append("ai_notes")
    if "role" in data and data["role"] in Character.Role.values:
        character.role = data["role"]
        fields.append("role")
    return fields


def _lead_taken() -> JsonResponse:
    """一本書只能有一位主角；資料庫的部分唯一索引擋下時翻成這個回應。"""
    return api_error("lead_exists", site_text("errors.lead_exists"), 409)


def _another_lead_exists(character) -> bool:
    """這個角色要當主角，書裡卻已經有別的主角。

    存檔前先查，才回得出明確的錯誤；同時送到的兩個請求由資料庫的唯一索引擋下。
    """
    if character.role != Character.Role.LEAD:
        return False
    leads = character.book.characters.filter(role=Character.Role.LEAD)
    if character.pk is not None:  # 還沒存檔的新角色不在名單裡，不必排除自己
        leads = leads.exclude(pk=character.pk)
    return leads.exists()


@login_required
@require_POST
@transaction.atomic
def character_collection(request, book_id):
    """POST：新增一個角色。主角一本書只能有一個。"""
    book = own_book(request, book_id)
    if book.characters.count() >= MAX_CHARACTERS_PER_BOOK:
        return api_error(
            "too_many_characters",
            site_text("errors.too_many_characters", n=MAX_CHARACTERS_PER_BOOK),
            409,
        )
    data = json_body(request)
    character = Character(book=book, name=site_text("character.untitled"))
    _character_fields(data, character)
    character.sort_order = next_position(book.characters)
    if _another_lead_exists(character):
        return _lead_taken()
    try:
        character.save()
    except IntegrityError:      # 併發下兩個請求同時要當主角
        return _lead_taken()
    save_part_relations(data, character, chapters=not character.is_lead)
    audit_target(
        request, "character", character.pk, details={"book_id": book.pk, "role": character.role},
    )
    payload = _character_json(character)
    payload["field_versions"] = field_versions(character, current=payload)
    return JsonResponse(payload, status=201)


def _delete_character(request, character) -> JsonResponse:
    character_id, role = character.pk, character.role
    character.delete()
    audit_target(
        request, "character", character_id, details={"book_id": character.book_id, "role": role},
    )
    return JsonResponse({"id": character_id})


def _update_character(request, character) -> JsonResponse:
    patch = FieldPatch(character, json_body(request))
    if patch.conflict:
        return patch.conflict
    data = patch.data
    fields = _character_fields(data, character)
    if _another_lead_exists(character):
        return _lead_taken()
    if fields:
        try:
            character.save(update_fields=fields + ["updated_at"])
        except IntegrityError:
            return _lead_taken()
    if relations := save_part_relations(data, character, chapters=not character.is_lead):
        fields += relations
        character.save(update_fields=["updated_at"])
    audit_target(
        request,
        "character",
        character.pk,
        details={"book_id": character.book_id, "changed_fields": fields},
    )
    return JsonResponse(patch.result(_character_json(character)))


@login_required
@require_http_methods(["PATCH", "DELETE"])
@transaction.atomic
def character_detail(request, book_id, character_id):
    """PATCH 修改角色（送什麼改什麼）；DELETE 刪掉角色。"""
    character = own_character(request, book_id, character_id)
    if request.method == "DELETE":
        return _delete_character(request, character)
    return _update_character(request, character)


@login_required
@require_http_methods(["PUT"])
@transaction.atomic
def character_order(request, book_id):
    """PUT：整批調整主要角色順序；主角固定排最前，不在此列。順序即寫進提示的順序。"""
    book = own_book(request, book_id)
    data = json_body(request)
    ids = clean_order_ids(data.get("ids"))
    mains = book.characters.filter(role=Character.Role.MAIN)
    if error := check_order(data, ids, list(mains.values_list("pk", flat=True))):
        return error
    update_order(mains, ids)
    audit_target(request, "book", book.pk, details={"character_ids": ids})
    return JsonResponse({"ids": ids})


@login_required
@require_POST
def character_profile_suggestions(request, book_id, character_id):
    """補完角色設定，保留作者命名、出場章節與 AI 進程註記。"""
    character = own_character(request, book_id, character_id)
    return run_prompt_fill(request, CharacterPromptFill(character))
