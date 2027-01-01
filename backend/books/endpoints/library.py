"""作品設定、複製、刪除、全文與書櫃排序。"""
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import set_audit_context
from core.api import api_error, clean_id, json_body
from core.db_errors import is_lock_conflict
from core.models import SiteConfiguration
from core.texts import site_text

from ..age_access import enforce_genre_access
from ..application.fill_targets import BookPromptFill
from ..application.prompt_fill import run_prompt_fill
from ..duplication import BookCopyBusy, duplicate_book
from ..field_versions import FieldPatch
from ..models import Book, Chapter, Genre
from ..utils import (
    MAX_BLURB_CHARS,
    MAX_GLOBAL_PROMPT_CHARS,
    active_models,
    clean_prompt_details,
    own_book,
    replace_prompt_details,
)
from .common import audit_target, chapter_busy, clean_order_ids, studio_url, update_order


class _BookBusy(Exception):
    """刪整本時發現有章節在生成中；擲出讓交易整體回滾。"""


def _delete_book(request, book) -> JsonResponse:
    """整本刪除：章節、角色與提示細項一併帶走；credits 流水掛在會員身上，不受影響。

    有章節在生成中時不可刪，免得串流結束時寫回已刪的列。先讀後刪擋不住
    與生成搶佔的競態，所以用條件式 DELETE 讓資料庫當守門：非生成中的章節
    先原子性刪光，還有章節剩下就表示有人正在生成，整筆回滾。生成端的搶佔
    也是條件式 UPDATE，兩個方向哪個先到都安全。
    """
    deleted_id, title = book.pk, book.title
    try:
        with transaction.atomic():
            book.chapters.exclude(status=Chapter.Status.GENERATING).delete()
            if book.chapters.exists():
                raise _BookBusy
            book.delete()
    except _BookBusy:
        return chapter_busy()
    audit_target(request, "book", deleted_id, details={"title": title})
    return JsonResponse({"next": reverse("books:my_books")})


@login_required
@require_POST
def book_duplicate(request, book_id):
    """POST：複製自己的小說本，成功後前端開啟副本的工作台。"""
    book = own_book(request, book_id)
    try:
        copied = duplicate_book(book)
    except BookCopyBusy:
        return api_error("chapter_busy", site_text("book.duplicate_generating"), 409)
    except Book.DoesNotExist:
        raise Http404
    except OperationalError as exc:
        # 等候寫入逾時，副本已整筆回滾，請作者稍後再試。
        if not is_lock_conflict(exc):
            raise
        return api_error("book_busy", site_text("book.duplicate_error"), 409)
    audit_target(request, "book", copied.pk, details={"source_book_id": book.pk})
    return JsonResponse(
        {"id": copied.pk, "title": copied.title, "url": studio_url(copied.pk)},
        status=201,
    )


def _assign_genre(book, raw, user) -> bool:
    """依送來的分類編號改掛分類，留空就是不分類；回傳有沒有換成。

    看不懂的編號、不存在的分類都當作沒送；年齡不符卻選了限制級分類，
    由年齡檢查擲出例外，整個請求到此為止。
    """
    if raw in ("", None):
        book.genre = None
        return True
    genre_id = clean_id(raw)
    if genre_id is None:
        return False
    genre = Genre.objects.filter(pk=genre_id).first()
    # 後台停用的分類不能新選，但作品原本就掛著的那個要留得住。
    if genre is None or not (genre.is_active or genre.pk == book.genre_id):
        return False
    enforce_genre_access(genre, user)
    book.genre = genre
    return True


def _assign_default_model(book, raw) -> bool:
    """換預設模型；只認得目前開放選用的，其餘當作沒送。"""
    model_id = clean_id(raw)
    if model_id is None:
        return False
    model = active_models().filter(pk=model_id).first()
    if model is None:
        return False
    book.default_model = model
    return True


def _apply_book_settings(book, data: dict, user) -> list[str]:
    """把送來的設定寫到作品上，回傳實際更動的欄位名；作品這一列還沒存。"""
    fields = []
    # 分類授權必須在任何寫入之前驗證，避免拒絕改分類時已替換了提示細項。
    if "genre_id" in data and _assign_genre(book, data["genre_id"], user):
        fields.append("genre")
    if "title" in data:
        title = str(data["title"]).strip()[:100]
        if title:   # 書名不能清空，留白就當作沒改
            book.title = title
            fields.append("title")
    if "global_prompt" in data:
        book.global_prompt = str(data["global_prompt"])[:MAX_GLOBAL_PROMPT_CHARS]
        fields.append("global_prompt")
    details = clean_prompt_details(data.get("prompt_details"))
    if details is not None:
        replace_prompt_details(book.prompt_details, details)
        fields.append("prompt_details")
    if "default_model_id" in data and _assign_default_model(book, data["default_model_id"]):
        fields.append("default_model")
    if "blurb" in data:
        book.blurb = str(data["blurb"])[:MAX_BLURB_CHARS]
        fields.append("blurb")
    for flag in ("is_public", "is_finished"):
        if flag in data:
            setattr(book, flag, bool(data[flag]))
            fields.append(flag)
    return fields


def _settings_json(book) -> dict:
    """設定存好後工作台要跟著更新的部分：公開狀態的說明，以及換模型後的費率與估價。"""
    config = SiteConfiguration.get()
    model = book.default_model
    return {
        "id": book.pk,
        "title": book.title,
        "is_public": book.is_public,
        "is_finished": book.is_finished,
        "genre": book.genre.name if book.genre else "",
        "publish_note": site_text(
            "studio.public_note" if book.is_public else "studio.private_note"
        ),
        "rate": model.rate_per_kchars if model else 0,
        "estimate": model.estimate_cost(config.default_chapter_chars) if model else 0,
    }


def _update_book(request, book) -> JsonResponse:
    """PATCH：送什麼改什麼，沒有任何欄位生效時不寫入。"""
    patch = FieldPatch(book, json_body(request))
    if patch.conflict:
        return patch.conflict
    fields = _apply_book_settings(book, patch.data, request.user)
    if fields:
        # 提示細項存在另一張表；只動細項時也要讓作品的更新時間跟上。
        columns = [field for field in fields if field != "prompt_details"]
        book.save(update_fields=columns + ["updated_at"])
    audit_target(request, "book", book.pk, details={"changed_fields": fields})
    return JsonResponse(patch.result(_settings_json(book)))


@login_required
@require_http_methods(["PATCH", "DELETE"])
@transaction.atomic
def book_detail(request, book_id):
    """PATCH：局部更新作品設定（工作台側邊欄逐欄即時儲存）；DELETE：整本刪除。"""
    book = own_book(request, book_id)
    if request.method == "DELETE":
        return _delete_book(request, book)
    return _update_book(request, book)


@login_required
@require_http_methods(["GET"])
@never_cache
def book_content(request, book_id):
    """GET：整本書的內文，給工作台的「瀏覽全文」用。
    章數多的時候整份很大，所以不預先塞進頁面，切過去才抓。"""
    book = own_book(request, book_id)
    chapters = [
        {
            "id": c.pk,
            "display_no": c.display_no,
            "title": c.title,
            "status": c.status,
            "word_count": c.word_count,
            "paragraphs": c.paragraphs,
        }
        for c in book.chapters.defer("prompt", "published_content")
    ]
    done = [c for c in chapters if c["status"] == Chapter.Status.DONE]
    return JsonResponse(
        {
            "title": book.title,
            "chapters": chapters,
            "done_count": len(done),
            "total_words": sum(c["word_count"] for c in done),
        }
    )


@login_required
@require_http_methods(["PUT"])
def book_order(request):
    """PUT：整批調整「我的書櫃」的作品順序。

    ids 必須恰好是這位會員名下符合年齡限制的全部作品；少一本或混入不可用的
    作品都當作格式不對。未達年齡的作品保持原排序，不把其 ID 傳回前端。
    """
    ids = clean_order_ids(json_body(request).get("ids"))
    books = request.user.books.for_age(request.user)
    owned = set(books.values_list("pk", flat=True))
    if ids is None or set(ids) != owned:
        return api_error("invalid_order", site_text("errors.invalid_order"), 400)
    with transaction.atomic():
        # 把還沒排過的 0 一併寫實，之後新增的作品才排得進最前面。
        update_order(books, ids)
    set_audit_context(request, details={"book_ids": ids})
    return JsonResponse({"ids": ids})


@login_required
@require_POST
def book_prompt_suggestions(request, book_id):
    """依作者畫面上的即時內容補完全局提示。"""
    return run_prompt_fill(request, BookPromptFill(own_book(request, book_id)))
