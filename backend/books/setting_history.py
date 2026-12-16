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
FIELDS = {"book": ("global_prompt",), "chapter": ("prompt", "title"),
          "character": ("profile", "name", "summary"), "prop": ("profile", "name", "summary")}
MODELS = {"book": Book, "chapter": Chapter, "character": Character, "prop": Prop, "notes": Chapter}


class SettingConflict(Exception):
    pass


def capture(resource, scope):
    return {"fields": {field: getattr(resource, field) for field in FIELDS[scope]},
            "details": list(resource.prompt_details.values("label", "value"))}


def fingerprint(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def record_change(target, before, cost):
    change = SettingChange.objects.create(book=target.book, scope=target.target_type, resource_id=target.resource.pk,
                                          before=before, after=capture(target.resource, target.target_type), charged_credits=cost)
    recent = list(SettingChange.objects.filter(book=target.book, scope=change.scope, resource_id=change.resource_id)
                  .order_by("-pk").values_list("pk", flat=True)[:LIMIT])
    SettingChange.objects.filter(book=target.book, scope=change.scope, resource_id=change.resource_id).exclude(pk__in=recent).delete()
    return change


def record_note_change(book, chapter_id, before, after, cost):
    change = SettingChange.objects.create(book=book, scope="notes", resource_id=chapter_id,
        before={"notes": sorted(before, key=lambda row: row["id"])},
        after={"notes": sorted(after, key=lambda row: row["id"])}, charged_credits=cost)
    recent = list(SettingChange.objects.filter(book=book, scope="notes", resource_id=chapter_id).order_by("-pk").values_list("pk", flat=True)[:LIMIT])
    SettingChange.objects.filter(book=book, scope="notes", resource_id=chapter_id).exclude(pk__in=recent).delete()
    return change


def state_for_change(change, resource, *, lock=False):
    if change.scope != "notes":
        return capture(resource, change.scope)
    query = Character.objects.filter(book_id=change.book_id, pk__in=[row["id"] for row in change.after["notes"]])
    if lock:
        query = query.select_for_update()
    return {"notes": list(query.order_by("pk").values("id", "name", "ai_notes"))}


def resource_for(change, *, lock=False):
    model = MODELS.get(change.scope)
    if model is None:
        raise Http404
    query = model.objects
    if lock:
        query = query.select_for_update()
    filters = {"pk": change.resource_id}
    if change.scope == "book":
        filters["pk"] = change.book_id
    else:
        filters["book_id"] = change.book_id
    fields = ["pk", "updated_at", *FIELDS.get(change.scope, ())]
    if change.scope != "book":
        fields.append("book_id")
    if change.scope in {"chapter", "notes"}:
        fields.append("status")
    return query.only(*fields).filter(**filters).first()


def changes(change):
    result = []
    before, after = change.before, change.after
    if change.scope == "notes":
        old = {row["id"]: row for row in before["notes"]}
        return [{"label": site_text("settings.field_ai_notes") + " · " + row["name"], "before": old[row["id"]]["ai_notes"], "after": row["ai_notes"]}
                for row in after["notes"] if old[row["id"]]["ai_notes"] != row["ai_notes"]]
    for field in FIELDS[change.scope]:
        if before["fields"][field] != after["fields"][field]:
            result.append({"label": site_text("settings.field_" + field), "before": before["fields"][field], "after": after["fields"][field]})
    if before["details"] != after["details"]:
        result.append({"label": site_text("settings.field_details"),
                       "before": "\n\n".join(row["label"] + "：\n" + row["value"] for row in before["details"]),
                       "after": "\n\n".join(row["label"] + "：\n" + row["value"] for row in after["details"])})
    return result


@transaction.atomic
def undo_change(change_id, user, expected):
    change = SettingChange.objects.get(pk=change_id, book__owner=user)
    # 讀快照前先以不改值的 UPDATE 鎖住作品列，下面再鎖目標資源。
    if not Book.objects.for_age(user).filter(pk=change.book_id, owner=user).update(updated_at=F("updated_at")):
        raise Http404
    change = SettingChange.objects.select_for_update().get(pk=change.pk)
    resource = resource_for(change, lock=True)
    if resource is None or change.undone_at or (change.scope in {"chapter", "notes"} and resource.status == "generating"):
        raise SettingConflict
    current = state_for_change(change, resource, lock=True)
    if expected != fingerprint(current) or current != change.after:
        raise SettingConflict
    if change.scope == "notes":
        for row in change.before["notes"]:
            Character.objects.filter(pk=row["id"], book_id=change.book_id).update(ai_notes=row["ai_notes"], updated_at=timezone.now())
    else:
        for field, value in change.before["fields"].items():
            setattr(resource, field, value)
        replace_prompt_details(resource.prompt_details, change.before["details"])
        resource.save(update_fields=[*FIELDS[change.scope], "updated_at"])
    change.undone_at = timezone.now()
    change.save(update_fields=["undone_at"])
    return change
