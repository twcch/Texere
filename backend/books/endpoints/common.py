"""端點共用的錯誤回應、活動紀錄標記、導覽網址、ID 解析與排序位置。"""
from django.db.models import Max
from django.http import JsonResponse
from django.urls import reverse

from audit.services import set_audit_context
from core.api import api_error, clean_id
from core.texts import site_text

from ..revisions import content_version
from ..utils import clean_prompt_details, replace_prompt_details

_TARGET_LABELS = {"book": "作品", "chapter": "章節", "character": "角色", "prop": "物件"}


def audit_target(request, target_type: str, target_id: int, **context) -> None:
    """記下這次請求動到哪一筆資料；活動紀錄一律用「類別 #編號」稱呼它。

    action、details 等其餘欄位原樣轉交。編號另外傳而不是傳物件：
    刪除之後物件身上已經沒有主鍵。
    """
    set_audit_context(
        request,
        target_type=target_type,
        target_id=target_id,
        target_repr=f"{_TARGET_LABELS[target_type]} #{target_id}",
        **context,
    )


def chapter_busy() -> JsonResponse:
    """章節正在生成中的統一回應。

    幾個地方都靠條件式 UPDATE／DELETE 守門，搶不到就回這一個——
    409 而不是 400：這不是請求寫錯，是時機不對，等一下再來就好。
    """
    return api_error("chapter_busy", site_text("errors.busy"), 409)


def check_content(chapter, data):
    """手動存檔及重新生成都不能蓋過別頁的新稿。串流未回版本時使用原文核對。"""
    if "expected_content_version" in data:
        if data["expected_content_version"] == content_version(chapter):
            return None
    elif "expected_content" not in data or data["expected_content"] == chapter.content:
        return None
    return api_error(
        "content_conflict", site_text("studio.content_conflict"), 409,
        current_version=content_version(chapter), current_content=chapter.content,
    )


def chapter_url(book_id: int, chapter_id: int) -> str:
    """某一章在工作台的網址。前端拿到就直接跳過去。"""
    return reverse("books:studio_chapter", args=[book_id, chapter_id])


def studio_url(book_id: int) -> str:
    """工作台入口。整本沒有章節可去時退到這裡，由它補一章。"""
    return reverse("books:studio", args=[book_id])


def _clean_chapter_ids(raw) -> set[int] | None:
    """章節勾選允許忽略無效項；未提供陣列時保留既有關聯。"""
    if not isinstance(raw, list):
        return None
    return {pk for item in raw if (pk := clean_id(item)) is not None}


def clean_order_ids(raw) -> list[int] | None:
    """順序清單：必須是整數 id 的陣列且不重複，其他一律當作格式不對。"""
    if not isinstance(raw, list):
        return None
    ids = []
    for item in raw:
        pk = clean_id(item)
        if pk is None:
            return None
        ids.append(pk)
    if len(ids) != len(set(ids)):
        return None
    return ids


def check_order(data, ids, existing):
    """必須在交易內按畫面順序讀出目前清單。其他分頁增刪或重排後，禁止套用舊順序。"""
    if "expected_ids" in data and ids != existing and clean_order_ids(data["expected_ids"]) != existing:
        return api_error(
            "order_conflict", site_text("studio.field_order_changed"), 409, current_ids=existing,
        )
    if ids is None or set(ids) != set(existing):
        return api_error("invalid_order", site_text("errors.invalid_order"), 400)
    return None


def part_json(part, *fields: str) -> dict:
    """角色或物件在 API 裡的形狀：指定的欄位，加上細項與出場章節。"""
    return {
        "id": part.pk,
        **{field: getattr(part, field) for field in fields},
        "prompt_details": [{"label": d.label, "value": d.value} for d in part.prompt_details.all()],
        "chapter_ids": list(part.chapters.values_list("pk", flat=True)),
    }


def set_part_fields(data: dict, part, max_profile: int) -> list[str]:
    """把送來的名字、簡介與補充內容寫進角色或物件，回傳實際更動的欄位名。"""
    fields = []
    if "name" in data:
        name = str(data["name"]).strip()[:60]
        if name:   # 名字不能清空
            part.name = name
            fields.append("name")
    if "summary" in data:
        part.summary = str(data["summary"]).strip()[:200]
        fields.append("summary")
    if "profile" in data:
        part.profile = str(data["profile"])[:max_profile]
        fields.append("profile")
    return fields


def save_part_relations(data: dict, part, *, chapters: bool = True) -> list[str]:
    """細項與出場章節不能走 update_fields，另外存；回傳這次動到的部分。

    只認得同一本書的章節，其餘一律忽略；chapters=False 表示不接受指定（主角每一章都會帶）。
    """
    changed = []
    details = clean_prompt_details(data.get("prompt_details"))
    if details is not None:
        replace_prompt_details(part.prompt_details, details)
        changed.append("prompt_details")
    wanted = _clean_chapter_ids(data.get("chapter_ids")) if chapters else None
    if wanted is not None:
        part.chapters.set(part.book.chapters.filter(pk__in=wanted).values_list("pk", flat=True))
        changed.append("chapters")
    return changed


def next_position(queryset, *, field: str = "sort_order") -> int:
    """排在現有最後一筆之後的位置，空的從 1 起算。

    併發的請求可能算出同一個數字；撞號要不要緊、要不要重試由呼叫端決定。
    """
    return (queryset.aggregate(m=Max(field))["m"] or 0) + 1


def update_order(queryset, ids: list[int], *, field: str = "sort_order") -> None:
    """依已驗證的完整清單批次寫入 1..n，保留 QuerySet 的擁有者／作品範圍。

    呼叫端負責交易及唯一章次的暫存位移；bulk_update 依資料庫參數上限分批。
    排序不改正文或 updated_at，也不需要先載入整份作品／章節內容。
    """
    rows = [
        queryset.model(pk=pk, **{field: position})
        for position, pk in enumerate(ids, start=1)
    ]
    queryset.bulk_update(rows, [field])
