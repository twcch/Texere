"""正文完成後的角色進程註記：獨立結算、稽核，失敗不回滾正文。"""
from typing import NamedTuple

from django.db import transaction

from accounts.models import CreditReservation
from accounts.reservations import refund, renew, settle
from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event
from core.texts import site_text

from .. import services
from ..models import Chapter, Character
from ..setting_history import record_note_change
from ..utils import MAX_CHARACTER_AI_NOTES_CHARS, count_chars

CHARACTER_AI_NOTES_ESTIMATE_CHARS = 1_000
CHARACTER_AI_NOTES_MAX_TOKENS = 2_048


class NotesOutcome(NamedTuple):
    """一次角色檢查的結果；warning 有值表示檢查失敗、註記的預扣已退回。"""

    updates: list[dict]
    warning: str
    cost: int


class _Addition(NamedTuple):
    """某位角色這一次實際增補的註記。"""

    character: Character
    before: str
    after: str
    appended: str

    def snapshot(self, ai_notes: str) -> dict:
        return {"id": self.character.pk, "name": self.character.name, "ai_notes": ai_notes}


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


def _require_author_reservation(user, book, chapter, characters, hold) -> None:
    """生成流程才有資格呼叫：作者本人、已預扣，角色與章節都屬於同一本作品。"""
    if (
        not isinstance(hold, CreditReservation)
        or hold.purpose != CreditReservation.Purpose.NOTES
        or hold.user_id != user.pk
        or hold.target_id != chapter.pk
        or user.pk is None
        or user.pk != book.owner_id
        or chapter.book_id != book.pk
        or not characters
        or any(character.pk is None or character.book_id != book.pk for character in characters)
    ):
        raise ValueError("角色 AI 註記必須由作品作者持有有效預扣，且角色與章節屬於同一作品。")


def _append_proposed_notes(book, chapter, proposed: dict) -> list[_Addition]:
    """重讀被點名的角色後逐一增補；呼叫端負責交易。"""
    characters = {
        character.pk: character
        for character in Character.objects.filter(book=book, pk__in=proposed)
    }
    additions = []
    for character_id, note in proposed.items():
        character = characters.get(character_id)
        if character is None:
            continue
        before = character.ai_notes
        combined, appended = _append_character_ai_note(before, chapter, note)
        if not appended:
            continue
        character.ai_notes = combined
        character.save(update_fields=["ai_notes", "updated_at"])
        additions.append(_Addition(character, before, combined, appended))
    return additions


class _Checked(NamedTuple):
    additions: list[_Addition]
    cost: int
    output_note_chars: int


class _NotesCheck:
    """一次角色檢查：哪一章、哪些角色、用哪個模型、預扣了多少。"""

    def __init__(self, request, user, book, chapter, model, characters: list, hold: CreditReservation):
        self.request = request
        self.user = user
        self.book = book
        self.chapter = chapter
        self.model = model
        self.characters = characters
        self.hold = hold
        self.reserved = hold.amount

    def still_current(self):
        return Chapter.objects.filter(
            pk=self.chapter.pk, book_id=self.book.pk, book__owner_id=self.user.pk,
            status=Chapter.Status.DONE, content=self.chapter.content,
        ).exists()

    def run(self, config, ai_record) -> _Checked:
        """請模型檢查本章角色並寫入增補；註記、帳本與設定歷程一起提交。"""
        book, chapter, model = self.book, self.chapter, self.model
        raw = services.complete_chat(
            model.openrouter_id,
            services.character_ai_note_messages(book, chapter, self.characters),
            config,
            max_tokens=min(config.llm_max_tokens, CHARACTER_AI_NOTES_MAX_TOKENS),
            record=ai_record,
            response_format=services.JSON_OBJECT_FORMAT,
        )
        proposed = services.parse_character_ai_note_updates(
            raw, allowed_ids={character.pk for character in self.characters}, record=ai_record,
        )
        output_note_chars = sum(count_chars(note) for note in proposed.values())
        cost = min(model.cost_for_chars(output_note_chars), self.reserved)
        with transaction.atomic():
            if not self.still_current():
                raise ValueError("正文已變更，略過本次角色註記。")
            additions = _append_proposed_notes(book, chapter, proposed)
            settle(
                self.user, self.hold, cost,
                site_text("tx.character_ai_notes", no=chapter.display_no, title=chapter.title),
                model.name,
            )
            if additions:
                record_note_change(
                    book, chapter.pk,
                    [item.snapshot(item.before) for item in additions],
                    [item.snapshot(item.after) for item in additions],
                    cost,
                )
        return _Checked(additions, cost, output_note_chars)

    def log(self, *, succeeded: bool, **details) -> None:
        """AI 註記是章節生成後的第二個生命週期，獨立留下安全稽核資訊。"""
        chapter = self.chapter
        log_event(
            request=self.request,
            actor=self.user,
            source=ActivityLog.Source.SYSTEM,
            category=ActivityLog.Category.AI,
            action="ai.character_ai_notes_updated" if succeeded else "ai.character_ai_notes_update_failed",
            description="已檢查並更新角色 AI 進程註記" if succeeded else "角色 AI 進程註記更新失敗",
            succeeded=succeeded,
            target_type="chapter",
            target_id=chapter.pk,
            target_repr=f"章節 #{chapter.pk}",
            details={
                "book_id": self.book.pk,
                "model_id": self.model.pk,
                "characters_checked": len(self.characters),
                "estimated_credits": self.reserved,
                **details,
            },
        )


def update_character_ai_notes(
    request, user, book, chapter, model, config, characters, *, hold,
) -> NotesOutcome:
    """用一次 JSON 呼叫檢查本章角色，原子性增補必要的進程註記。

    生成流程持有唯一生成權，並已一併預扣本次註記額度；本函式只結算它，
    不再預扣。有效的空 updates 也已完成一次模型檢查，仍依模型收最低費用。
    模型或註記資料庫失敗時退回註記預扣，已完成、已結算的正文不回滾。
    """
    characters = list(characters)
    _require_author_reservation(user, book, chapter, characters, hold)
    check = _NotesCheck(request, user, book, chapter, model, characters, hold)
    ai_record = None
    try:
        if not check.still_current() or not renew(hold):
            raise ValueError("正文已變更或預扣已結束，略過本次角色註記。")
        ai_record = start_call(
            request=request, actor=user, purpose=AiCallLog.Purpose.CHARACTER_AI_NOTES, model=model,
            target_type="chapter", target_id=chapter.pk,
            target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉的角色 AI 註記",
            estimated_credits=hold.amount,
        )
        additions, cost, output_note_chars = check.run(config, ai_record)
    except Exception as exc:
        # 註記失敗只影響註記，不破壞已完成且已結算的正文。
        refund(user, hold)
        if ai_record is not None:
            ai_record.finish(
                status=AiCallLog.Status.FAILED, charged_credits=0,
                error_type=type(exc).__name__, error_message=str(exc),
            )
        check.log(succeeded=False, error_type=type(exc).__name__, charged_credits=0)
        return NotesOutcome([], site_text("studio.character_ai_notes_warning"), 0)

    ai_record.finish(
        status=AiCallLog.Status.SUCCEEDED,
        charged_credits=cost,
        meta={
            "characters_checked": len(characters),
            "characters_updated": len(additions),
            "output_note_chars": output_note_chars,
        },
    )
    check.log(
        succeeded=True,
        characters_updated=len(additions),
        character_ids=[item.character.pk for item in additions],
        charged_credits=cost,
    )
    updates = [
        {"id": item.character.pk, "before": item.before, "ai_notes": item.after, "appended": item.appended}
        for item in additions
    ]
    return NotesOutcome(updates, "", cost)
