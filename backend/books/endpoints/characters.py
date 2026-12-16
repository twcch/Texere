"""角色 CRUD、章節出場關聯與排序。"""
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import set_audit_context
from core.api import api_error, json_body
from core.texts import site_text

from ..application.fill_targets import CharacterPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..models import Character
from ..utils import (
    MAX_CHARACTER_AI_NOTES_CHARS,
    MAX_CHARACTER_PROFILE_CHARS,
    MAX_CHARACTERS_PER_BOOK,
    clean_prompt_details,
    own_book,
    own_character,
    replace_prompt_details,
)
from .common import _clean_chapter_ids, _clean_order_ids, _update_order


def _character_json(character) -> dict:
    """一個角色在 API 裡的形狀，含細項與出場章節。"""
    return {
        "id": character.pk,
        "role": character.role,
        "name": character.name,
        "summary": character.summary,
        "profile": character.profile,
        "ai_notes": character.ai_notes,
        "prompt_details": [
            {"label": d.label, "value": d.value} for d in character.prompt_details.all()
        ],
        "chapter_ids": list(character.chapters.values_list("pk", flat=True)),
    }

def _character_fields(data: dict, character) -> list[str]:
    """把送來的欄位寫進角色，回傳實際更動的欄位名。"""
    fields = []
    if "name" in data:
        name = str(data["name"]).strip()[:60]
        if name:   # 角色名不能清空
            character.name = name
            fields.append("name")
    if "summary" in data:
        character.summary = str(data["summary"]).strip()[:200]
        fields.append("summary")
    if "profile" in data:
        character.profile = str(data["profile"])[:MAX_CHARACTER_PROFILE_CHARS]
        fields.append("profile")
    if "ai_notes" in data:
        # 這是作者與章節生成後的 AI 共同維護欄位；不放進
        # _fill_request / character_profile_suggestions，所以「AI 補完提示」永遠不會動它。
        character.ai_notes = str(data["ai_notes"])[:MAX_CHARACTER_AI_NOTES_CHARS]
        fields.append("ai_notes")
    if "role" in data and data["role"] in Character.Role.values:
        character.role = data["role"]
        fields.append("role")
    return fields

def _save_character_details(data: dict, character) -> bool:
    """角色的細項獨立於欄位存，回傳這次有沒有動到。"""
    details = clean_prompt_details(data.get("prompt_details"))
    if details is None:
        return False
    replace_prompt_details(character.prompt_details, details)
    return True

def _save_character_chapters(data: dict, character) -> bool:
    """角色出現在哪幾章。M2M 不能走 update_fields，另外存。

    主角每一章都會帶，不接受指定；只認得同一本書的章節，其餘一律忽略。
    """
    if character.role == Character.Role.LEAD:
        return False
    wanted = _clean_chapter_ids(data.get("chapter_ids"))
    if wanted is None:
        return False
    character.chapters.set(
        character.book.chapters.filter(pk__in=wanted).values_list("pk", flat=True)
    )
    return True

def _lead_taken() -> JsonResponse:
    """一本書只能有一位主角；資料庫的部分唯一索引擋下時翻成這個回應。"""
    return api_error("lead_exists", site_text("errors.lead_exists"), 409)

@login_required
@require_POST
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
    character.sort_order = (book.characters.aggregate(m=Max("sort_order"))["m"] or 0) + 1
    if character.role == Character.Role.LEAD and book.characters.filter(role=Character.Role.LEAD).exists():
        return _lead_taken()
    try:
        character.save()
    except IntegrityError:      # 併發下兩個請求同時要當主角
        return _lead_taken()
    _save_character_details(data, character)
    _save_character_chapters(data, character)
    set_audit_context(
        request,
        target_type="character",
        target_id=character.pk,
        target_repr=f"角色 #{character.pk}",
        details={"book_id": book.pk, "role": character.role},
    )
    return JsonResponse(_character_json(character), status=201)

@login_required
@require_http_methods(["PATCH", "DELETE"])
def character_detail(request, book_id, character_id):
    """PATCH 修改角色（送什麼改什麼）；DELETE 刪掉角色。"""
    character = own_character(request, book_id, character_id)
    if request.method == "DELETE":
        role = character.role
        character.delete()
        set_audit_context(
            request,
            target_type="character",
            target_id=character_id,
            target_repr=f"角色 #{character_id}",
            details={"book_id": book_id, "role": role},
        )
        return JsonResponse({"id": character_id})
    data = json_body(request)
    fields = _character_fields(data, character)
    if (
        character.role == Character.Role.LEAD
        and character.book.characters.filter(role=Character.Role.LEAD).exclude(pk=character.pk).exists()
    ):
        return _lead_taken()
    if fields:
        try:
            character.save(update_fields=fields + ["updated_at"])
        except IntegrityError:
            return _lead_taken()
    if _save_character_details(data, character):
        fields.append("prompt_details")
    if _save_character_chapters(data, character):
        fields.append("chapters")
    if "prompt_details" in fields or "chapters" in fields:
        character.save(update_fields=["updated_at"])
    set_audit_context(
        request,
        target_type="character",
        target_id=character.pk,
        target_repr=f"角色 #{character.pk}",
        details={"book_id": book_id, "changed_fields": fields},
    )
    return JsonResponse(_character_json(character))

@login_required
@require_http_methods(["PUT"])
def character_order(request, book_id):
    """PUT：整批調整主要角色順序；主角固定排最前，不在此列。順序即寫進提示的順序。"""
    book = own_book(request, book_id)
    ids = _clean_order_ids(json_body(request).get("ids"))
    mains = set(
        book.characters.filter(role=Character.Role.MAIN).values_list("pk", flat=True)
    )
    if ids is None or set(ids) != mains:
        return api_error("invalid_order", site_text("errors.invalid_order"), 400)
    with transaction.atomic():
        _update_order(book.characters.filter(role=Character.Role.MAIN), ids)
    set_audit_context(
        request,
        target_type="book",
        target_id=book.pk,
        target_repr=f"作品 #{book.pk}",
        details={"character_ids": ids},
    )
    return JsonResponse({"ids": ids})


@login_required
@require_POST
def character_profile_suggestions(request, book_id, character_id):
    """補完角色設定，保留作者命名、出場章節與 AI 進程註記。"""
    character = own_character(request, book_id, character_id)
    return run_prompt_fill(request, CharacterPromptFill(character))
