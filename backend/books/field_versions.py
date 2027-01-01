"""工作台逐欄比對。資料及細項在同一筆 IMMEDIATE 交易內讀取、檢查與寫回。

正文沿用 content_version。其餘欄位只看該欄的值，改章名不影響提示，
也不會因後台改了預設提示列，讓尚未填寫的作者設定誤判衝突。
"""
import hashlib
import json

from core.api import api_error, clean_id
from core.texts import site_text

from .utils import clean_prompt_details

_FIELDS = {
    "book": ("title", "global_prompt", "prompt_details", "blurb", "genre_id",
             "default_model_id", "is_public", "is_finished"),
    "chapter": ("title", "prompt", "prompt_details"),
    "character": ("role", "name", "summary", "profile", "ai_notes", "prompt_details", "chapter_ids"),
    "prop": ("name", "summary", "profile", "prompt_details", "chapter_ids"),
}


def field_values(resource, names):
    """只讀取指定欄位。出場章節是集合，重新排序章節不影響勾選狀態。"""
    values = {}
    for name in names:
        if name == "prompt_details":
            values[name] = [
                {"label": row.label, "value": row.value} for row in resource.prompt_details.all()
            ]
        elif name == "chapter_ids":
            # 工作台已預載各卡片的出場章節，直接使用畫面上同一份資料。
            ids = getattr(resource, "chapter_ids", None)
            values[name] = sorted(ids if ids is not None else resource.chapters.values_list("pk", flat=True))
        else:
            values[name] = getattr(resource, name)
    return values


def field_versions(resource, names=None, *, current=None):
    """雜湊包含資源、主鍵與欄位，避免把另一張同名卡片的版本誤用於此處。"""
    kind = resource._meta.model_name
    if names is None:
        names = _FIELDS[kind]
    if current is None:
        current = field_values(resource, names)
    versions = {}
    for name in names:
        value = sorted(current[name]) if name == "chapter_ids" else current[name]
        raw = json.dumps([kind, resource.pk, name, value], ensure_ascii=False, sort_keys=True)
        versions[name] = hashlib.sha256(raw.encode()).hexdigest()
    return versions


def _same(name, value, current):
    if name in ("title", "name", "summary") and isinstance(value, str):
        return value.strip() == current
    if name == "chapter_ids" and isinstance(value, list):
        ids = {clean_id(item) for item in value}
        return None not in ids and sorted(ids) == current
    if name == "prompt_details":
        return clean_prompt_details(value) == current
    if name in ("genre_id", "default_model_id") and isinstance(value, str):
        return (not value and current is None) or (current is not None and clean_id(value) == current)
    return type(value) is type(current) and value == current


def _guarded(data):
    return "expected_versions" in data or "expected_fields" in data


def check_fields(resource, data, names, *, current=None, unchanged=()):
    """舊版客戶端可以不帶版本。一旦啟用比對，每個要寫入的欄位都須符合原版本或原值。"""
    if not _guarded(data) or not names:
        return None
    if current is None:
        current = field_values(resource, names)
    versions = field_versions(resource, names, current=current)
    expected = data.get("expected_versions", {})
    originals = data.get("expected_fields", {})
    conflicts = {}
    for name in names:
        if name in unchanged:
            continue
        if isinstance(expected, dict) and name in expected:
            if expected[name] == versions[name]:
                continue
        elif isinstance(originals, dict) and name in originals:
            if _same(name, originals[name], current[name]):
                continue
        conflicts[name] = current[name]
    if not conflicts:
        return None
    return api_error(
        "field_conflict", site_text("studio.field_conflict"), 409,
        current_values=conflicts, current_versions={name: versions[name] for name in conflicts},
    )


class FieldPatch:
    """在套用 PATCH 之前核對整批資料。重送成功的變更時不再寫入、留版本或替換細項。"""

    def __init__(self, resource, data):
        self.resource = resource
        self.data = data
        self.conflict = None
        self.names = ()
        if not _guarded(data):
            return
        self.names = tuple(name for name in _FIELDS[resource._meta.model_name] if name in data)
        current = field_values(resource, self.names)
        same = {name for name, value in current.items() if _same(name, data[name], value)}
        self.conflict = check_fields(resource, data, self.names, current=current, unchanged=same)
        self.data = {name: value for name, value in data.items() if name not in same}

    def result(self, payload):
        """成功後只推進此次送出的欄位，避免順便承認其他分頁修改過的內容。"""
        if self.names:
            # 角色、物件回應本來就包含關聯資料，不需為了計算版本重查一次。
            current = payload if all(name in payload for name in self.names) else None
            payload["field_versions"] = field_versions(self.resource, self.names, current=current)
        return payload
