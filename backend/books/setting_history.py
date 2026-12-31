"""AI 設定補完的前後快照與明確撤回；不退款、不重跑模型、不修改正文。"""
import hashlib
import json

from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.utils import timezone

from core.texts import site_text

from .experience_models import SettingChange
from .models import Book, Chapter, Character, Prop
from .utils import replace_prompt_details

LIMIT = 20
FIELDS = {
    "book": ("global_prompt",),
    "chapter": ("prompt", "title"),
    "character": ("profile", "name", "summary"),
    "prop": ("profile", "name", "summary"),
}
MODELS = {"book": Book, "chapter": Chapter, "character": Character, "prop": Prop, "notes": Chapter}


class SettingConflict(Exception):
    """現況已不是作者預覽時的樣子，或這筆紀錄目前不能撤回。"""


def capture(resource, scope):
    """對象目前的設定欄位與提示細項；歷史紀錄的前後快照都是這個格式，可以直接比對。"""
    return {
        "fields": {field: getattr(resource, field) for field in FIELDS[scope]},
        "details": list(resource.prompt_details.values("label", "value")),
    }


def fingerprint(state):
    """快照的指紋。撤回表單帶著它送回來，確認要還原的就是作者預覽時看到的現況。"""
    canonical = json.dumps(state, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _record(book, scope, resource_id, before, after, cost):
    """存一筆前後快照；同一個對象只留最近 LIMIT 筆。"""
    change = SettingChange.objects.create(
        book=book, scope=scope, resource_id=resource_id,
        before=before, after=after, charged_credits=cost,
    )
    history = SettingChange.objects.filter(book=book, scope=scope, resource_id=resource_id)
    recent = list(history.order_by("-pk").values_list("pk", flat=True)[:LIMIT])
    history.exclude(pk__in=recent).delete()
    return change


def record_change(target, before, cost):
    """記下一次 AI 補完：before 是補完前拍的快照，補完後的樣子在這裡拍。"""
    resource, scope = target.resource, target.target_type
    return _record(target.book, scope, resource.pk, before, capture(resource, scope), cost)


def record_note_change(book, chapter_id, before, after, cost):
    """記下一章生成後整批更新的角色註記；依角色編號排序，日後才能和現況逐列比對。"""
    return _record(
        book, "notes", chapter_id,
        {"notes": sorted(before, key=lambda row: row["id"])},
        {"notes": sorted(after, key=lambda row: row["id"])},
        cost,
    )


def state_for_change(change, resource, *, lock=False):
    """這筆紀錄的對象現在的樣子，格式與它的快照相同。"""
    if change.scope != "notes":
        return capture(resource, change.scope)
    characters = Character.objects.filter(
        book_id=change.book_id, pk__in=[row["id"] for row in change.after["notes"]],
    )
    if lock:
        characters = characters.select_for_update()
    return {"notes": list(characters.order_by("pk").values("id", "name", "ai_notes"))}


def resource_for(change, *, lock=False):
    """這筆紀錄改的對象，只載入比對與撤回用得到的欄位；已經刪掉時回 None。

    角色註記的紀錄掛在帶出它的那一章上。
    """
    model = MODELS.get(change.scope)
    if model is None:
        raise Http404
    fields = ["pk", "updated_at", *FIELDS.get(change.scope, ())]
    if model is Book:
        where = {"pk": change.book_id}
    else:
        where = {"pk": change.resource_id, "book_id": change.book_id}
        fields.append("book_id")
    if model is Chapter:
        fields.append("status")
    query = model.objects.select_for_update() if lock else model.objects
    return query.only(*fields).filter(**where).first()


def undo_blocked(change, resource) -> bool:
    """對象已刪除、這筆已撤回過，或所屬章節正在生成時，都不能撤回。"""
    if resource is None or change.undone_at:
        return True
    return isinstance(resource, Chapter) and resource.status == Chapter.Status.GENERATING


def _details_text(rows) -> str:
    return "\n\n".join(row["label"] + "：\n" + row["value"] for row in rows)


def _notes_diff(before, after) -> list:
    old = {row["id"]: row for row in before["notes"]}
    return [
        {
            "label": site_text("settings.field_ai_notes") + " · " + row["name"],
            "before": old[row["id"]]["ai_notes"],
            "after": row["ai_notes"],
        }
        for row in after["notes"] if old[row["id"]]["ai_notes"] != row["ai_notes"]
    ]


def diff_rows(change) -> list:
    """這筆紀錄實際改了哪些地方：每項是顯示名稱與前後內容，沒變的不列。"""
    before, after = change.before, change.after
    if change.scope == "notes":
        return _notes_diff(before, after)
    rows = [
        {
            "label": site_text("settings.field_" + field),
            "before": before["fields"][field],
            "after": after["fields"][field],
        }
        for field in FIELDS[change.scope] if before["fields"][field] != after["fields"][field]
    ]
    if before["details"] != after["details"]:
        rows.append({
            "label": site_text("settings.field_details"),
            "before": _details_text(before["details"]),
            "after": _details_text(after["details"]),
        })
    return rows


def _restore_notes(change) -> None:
    for row in change.before["notes"]:
        Character.objects.filter(pk=row["id"], book_id=change.book_id).update(
            ai_notes=row["ai_notes"], updated_at=timezone.now(),
        )


def _restore_settings(change, resource) -> None:
    for field, value in change.before["fields"].items():
        setattr(resource, field, value)
    replace_prompt_details(resource.prompt_details, change.before["details"])
    resource.save(update_fields=[*FIELDS[change.scope], "updated_at"])


@transaction.atomic
def undo_change(change_id, user, expected):
    """把設定改回補完前的樣子。expected 是作者預覽時的指紋，現況對不上就拒絕，不蓋掉之後的修改。"""
    change = SettingChange.objects.get(pk=change_id, book__owner=user)
    # 讀快照前先以不改值的 UPDATE 鎖住作品列，下面再鎖目標資源。
    book_row = Book.objects.for_age(user).filter(pk=change.book_id, owner=user)
    if not book_row.update(updated_at=F("updated_at")):
        raise Http404
    change = SettingChange.objects.select_for_update().get(pk=change.pk)
    resource = resource_for(change, lock=True)
    if undo_blocked(change, resource):
        raise SettingConflict
    current = state_for_change(change, resource, lock=True)
    if expected != fingerprint(current) or current != change.after:
        raise SettingConflict
    if change.scope == "notes":
        _restore_notes(change)
    else:
        _restore_settings(change, resource)
    change.undone_at = timezone.now()
    change.save(update_fields=["undone_at"])
    return change
