"""端點共用的錯誤回應、導覽網址、ID 解析與批次排序。"""
from django.http import JsonResponse
from django.urls import reverse

from core.api import api_error, clean_id
from core.texts import site_text


def _busy() -> JsonResponse:
    """章節正在生成中的統一回應。

    幾個地方都靠條件式 UPDATE／DELETE 守門，搶不到就回這一個——
    409 而不是 400：這不是請求寫錯，是時機不對，等一下再來就好。
    """
    return api_error("chapter_busy", site_text("errors.busy"), 409)

def _chapter_url(book_id: int, chapter_id: int) -> str:
    """某一章在工作台的網址。前端拿到就直接跳過去。"""
    return reverse("books:studio_chapter", args=[book_id, chapter_id])

def _studio_url(book_id: int) -> str:
    """工作台入口。整本沒有章節可去時退到這裡，由它補一章。"""
    return reverse("books:studio", args=[book_id])

def _clean_id(raw) -> int | None:
    """接受整數及十進位字串；排除 bool 與超出 BigAutoField 範圍的輸入（共用 core.api.clean_id）。"""
    return clean_id(raw)

def _clean_chapter_ids(raw) -> set[int] | None:
    """章節勾選允許忽略無效項；未提供陣列時保留既有關聯。"""
    if not isinstance(raw, list):
        return None
    return {pk for item in raw if (pk := _clean_id(item)) is not None}

def _clean_order_ids(raw) -> list[int] | None:
    """順序清單：必須是整數 id 的陣列且不重複，其他一律當作格式不對。"""
    if not isinstance(raw, list):
        return None
    ids = []
    for item in raw:
        pk = _clean_id(item)
        if pk is None:
            return None
        ids.append(pk)
    if len(ids) != len(set(ids)):
        return None
    return ids

def _update_order(queryset, ids: list[int], *, field: str = "sort_order") -> None:
    """依已驗證的完整清單批次寫入 1..n，保留 QuerySet 的擁有者／作品範圍。

    呼叫端負責交易及唯一章次的暫存位移；bulk_update 依資料庫參數上限分批。
    排序不改正文或 updated_at，也不需要先載入整份作品／章節內容。
    """
    rows = [
        queryset.model(pk=pk, **{field: position})
        for position, pk in enumerate(ids, start=1)
    ]
    queryset.bulk_update(rows, [field])
