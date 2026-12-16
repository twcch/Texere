"""正文完成後的角色進程註記：獨立結算、稽核，失敗不回滾正文。"""
from django.db import transaction

from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event
from core.texts import site_text

from .. import services
from ..models import Character
from ..setting_history import record_note_change
from ..utils import MAX_CHARACTER_AI_NOTES_CHARS, count_chars

CHARACTER_AI_NOTES_ESTIMATE_CHARS = 1_000


def _append_character_ai_note(current: str, chapter, note: str) -> tuple[str, str]:
    """把本章新增的角色進程接到作者目前的註記後面。

    AI 只回「新增段落」，不回寫整欄：即使作者在章節生成期間有編輯，
    上鎖後取到的最新文字仍會原樣保留。相同的增補不重複追加。
    """
    current = str(current or "")
    note = str(note or "").strip()
    if not note:
        return current, ""
    entry = f"【{chapter.prompt_no}〈{chapter.title}〉】\n{note}"
    if entry in current:
        return current, ""
    prefix = "\n\n" if current.strip() else ""
    available = MAX_CHARACTER_AI_NOTES_CHARS - len(current) - len(prefix)
    if available <= 0:
        return current, ""
    appended = entry[:available].rstrip()
    if not appended:
        return current, ""
    return current + prefix + appended, appended

def _character_ai_notes_event(request, user, book, chapter, *, succeeded, details):
    """AI 註記是章節生成後的第二個生命週期，獨立留下安全稽核資訊。"""
    log_event(
        request=request,
        actor=user,
        source=ActivityLog.Source.SYSTEM,
        category=ActivityLog.Category.AI,
        action=(
            "ai.character_ai_notes_updated"
            if succeeded else "ai.character_ai_notes_update_failed"
        ),
        description=(
            "已檢查並更新角色 AI 進程註記"
            if succeeded else "角色 AI 進程註記更新失敗"
        ),
        succeeded=succeeded,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk}",
        details={"book_id": book.pk, **details},
    )

def _update_character_ai_notes(
    request, user, book, chapter, model, config, characters, *, reserved_credits,
):
    """用一次 JSON 呼叫檢查本章角色，原子性增補必要的進程註記。

    生成流程持有唯一生成權，並已一併預扣本次註記額度；本函式只結算它，
    不再預扣。有效的空 updates 也已完成一次模型檢查，仍依模型收最低費用。
    模型或註記資料庫失敗時退回註記預扣，已完成、已結算的正文不回滾。
    """
    characters = list(characters)
    if (
        isinstance(reserved_credits, bool)
        or not isinstance(reserved_credits, int)
        or reserved_credits <= 0
        or user.pk is None
        or user.pk != book.owner_id
        or chapter.book_id != book.pk
        or not characters
        or any(character.pk is None or character.book_id != book.pk for character in characters)
    ):
        raise ValueError("角色 AI 註記必須由作品作者持有有效預扣，且角色與章節屬於同一作品。")
    allowed_ids = {character.pk for character in characters}
    ai_record = start_call(
        request=request,
        actor=user,
        purpose=AiCallLog.Purpose.CHARACTER_AI_NOTES,
        model=model,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉的角色 AI 註記",
        estimated_credits=reserved_credits,
    )
    try:
        raw = services.complete_chat(
            model.openrouter_id,
            services.character_ai_note_messages(book, chapter, characters),
            config,
            max_tokens=min(config.llm_max_tokens, 2048),
            record=ai_record,
            response_format=services.JSON_OBJECT_FORMAT,
        )
        proposed = services.parse_character_ai_note_updates(
            raw, allowed_ids=allowed_ids, record=ai_record,
        )
        output_note_chars = sum(count_chars(note) for note in proposed.values())
        cost = min(model.cost_for_chars(output_note_chars), reserved_credits)
        updates = []
        before_notes, after_notes = [], []
        with transaction.atomic():
            locked = {
                character.pk: character
                for character in Character.objects.select_for_update().filter(
                    book=book, pk__in=proposed,
                )
            }
            for character_id, note in proposed.items():
                character = locked.get(character_id)
                if character is None:
                    continue
                before = character.ai_notes
                combined, appended = _append_character_ai_note(before, chapter, note)
                if not appended:
                    continue
                before_notes.append({"id": character.pk, "name": character.name, "ai_notes": before})
                after_notes.append({"id": character.pk, "name": character.name, "ai_notes": combined})
                character.ai_notes = combined
                character.save(update_fields=["ai_notes", "updated_at"])
                updates.append(
                    {
                        "id": character.pk,
                        "before": before,
                        "ai_notes": combined,
                        "appended": appended,
                    }
                )
            user.settle_credits(
                reserved_credits, cost,
                site_text("tx.character_ai_notes", no=chapter.display_no, title=chapter.title),
                model.name,
            )
            if updates:
                record_note_change(book, chapter.pk, before_notes, after_notes, cost)
    except Exception as exc:
        # 註記失敗只影響註記，不破壞已完成且已結算的正文。
        user.settle_credits(reserved_credits, 0, "")
        ai_record.finish(
            status=AiCallLog.Status.FAILED, charged_credits=0,
            error_type=type(exc).__name__, error_message=str(exc),
        )
        _character_ai_notes_event(
            request, user, book, chapter,
            succeeded=False,
            details={
                "model_id": model.pk,
                "characters_checked": len(characters),
                "error_type": type(exc).__name__,
                "estimated_credits": reserved_credits,
                "charged_credits": 0,
            },
        )
        return [], site_text("studio.character_ai_notes_warning"), 0

    ai_record.finish(
        status=AiCallLog.Status.SUCCEEDED,
        charged_credits=cost,
        meta={
            "characters_checked": len(characters),
            "characters_updated": len(updates),
            "output_note_chars": output_note_chars,
        },
    )
    _character_ai_notes_event(
        request, user, book, chapter,
        succeeded=True,
        details={
            "model_id": model.pk,
            "characters_checked": len(characters),
            "characters_updated": len(updates),
            "character_ids": [item["id"] for item in updates],
            "estimated_credits": reserved_credits,
            "charged_credits": cost,
        },
    )
    return updates, "", cost
