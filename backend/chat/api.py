"""右下角對話視窗的 JSON／SSE API。

    GET    /api/chat/                          目前可用的模型、作品、對話清單與餘額
    POST   /api/chat/conversations/            開一則新對話（＝清空記憶重來）
    GET    /api/chat/conversations/<id>/       讀一則對話的全部訊息
    DELETE /api/chat/conversations/<id>/       刪掉一則對話
    POST   /api/chat/conversations/<id>/messages/   送出一句話，SSE 串流回覆

開新對話與送出都收 `book_id`：帶一本作者自己的作品進來討論，那本書當下的設定
會附在 system 訊息裡（見 chat.services）。送 null／0 是明確不帶，整個欄位不送
則沿用這則對話原本帶的那一本。

錯誤格式與工作台一致：`{"error": {"code", "message"}}`。
"""
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import set_audit_context
from books.age_access import enforce_book_access
from books.models import Book, LlmModel
from books.utils import active_models
from core.api import api_error, clean_id, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.models import SiteConfiguration
from core.streaming import event_stream_response
from core.texts import site_text

from .models import (
    MAX_CONVERSATIONS_PER_USER,
    MAX_MESSAGE_CHARS,
    Conversation,
)
from .responding import InsufficientCredits, ReplyBusy, prepare_reply
from .serializers import conversation_json, message_json, model_json


def _own_conversation(request, conversation_id) -> Conversation:
    """非本人的對話一律 404，不洩漏這則對話存不存在。"""
    conversation = get_object_or_404(
        Conversation.objects.select_related("book__genre"), pk=conversation_id, owner=request.user
    )
    if conversation.book_id:
        enforce_book_access(conversation.book, request.user)
    return conversation


def _pick_model(requested_id, conversation) -> LlmModel | None:
    """這一次要用哪顆模型：畫面選的優先，其次是這則對話上次用的，最後退回任一啟用的。

    停用中的模型一律不採用——後台把某顆模型下架之後，舊對話不該還在偷偷用它。
    """
    models = active_models()
    requested_id = clean_id(requested_id)
    if requested_id:
        model = models.filter(pk=requested_id).first()
        if model is not None:
            return model
    if conversation is not None and conversation.model_id:
        model = models.filter(pk=conversation.model_id).first()
        if model is not None:
            return model
    return models.first()


def _pick_book(data, user, conversation=None) -> tuple[Book | None, JsonResponse | None]:
    """這一次要帶哪本作品，回傳（作品, 錯誤回應）。

    沒送 book_id 就是沿用這則對話原本帶的那本；送 null／0 是明確不帶。
    只認得會員自己的作品——別人的書不會因為猜對書號就被讀出來，
    指名了一本不存在（或剛被刪掉）的書則回錯誤，而不是默默不帶設定就去問模型：
    使用者以為 AI 看得到那本書，回來的話卻是憑空掰的，比擋下來難查得多。
    """
    if "book_id" not in data:
        book = conversation.book if conversation is not None else None
        if book:
            enforce_book_access(book, user)
        return book, None
    raw = data["book_id"]
    if not raw or isinstance(raw, bool):   # True 會被 int() 當成 1，別讓它選中第一本書
        return None, None
    book_id = clean_id(raw)
    book = user.books.select_related("genre").filter(pk=book_id).first() if book_id else None
    if book is None:
        return None, api_error("book_not_found", site_text("chat.book_missing"), 404)
    enforce_book_access(book, user)
    return book, None


def _chat_closed():
    """後台把對話功能關掉時的統一回應。"""
    return api_error("chat_disabled", site_text("chat.disabled"), 403)


# ── /api/chat/：對話視窗的引導資料 ────────────────────────────────────────


@login_required
@require_http_methods(["GET"])
@never_cache
def session(request):
    """視窗第一次打開時要的東西。刻意做成 lazy：每一頁都掛著這個元件，
    不該讓每一次頁面載入都為了它多打幾次資料庫。"""
    config = SiteConfiguration.get()
    conversations = (
        Conversation.objects.filter(owner=request.user).filter(
            Q(book__isnull=True) | Q(book__in=Book.objects.for_age(request.user)),
        )
        .select_related("book")[:MAX_CONVERSATIONS_PER_USER]
    )
    # 作品清單照書櫃的順序，作者在書櫃排的順序就是選單裡的順序
    books = request.user.books.for_age(request.user).order_by("sort_order", "-updated_at").values("pk", "title")
    return JsonResponse(
        {
            "enabled": config.chat_enabled,
            "balance": request.user.credits,
            "estimate_chars": config.chat_estimate_chars,
            "models": [model_json(model) for model in active_models()],
            "books": [{"id": b["pk"], "title": b["title"]} for b in books],
            "conversations": [conversation_json(c) for c in conversations],
            "max_chars": MAX_MESSAGE_CHARS,
        }
    )


# ── /api/chat/conversations/：對話 ────────────────────────────────────────


@login_required
@require_POST
def conversation_collection(request):
    """開新對話。這是「忘掉前面所有事」的唯一入口——新的一則沒有任何歷史。"""
    if not SiteConfiguration.get().chat_enabled:
        return _chat_closed()
    owned = Conversation.objects.filter(owner=request.user)
    if owned.count() >= MAX_CONVERSATIONS_PER_USER:
        # 只清掉一則沒說過話的空對話，真的滿了才擋——連按新對話不該一路長出空殼
        empty = owned.filter(messages__isnull=True).order_by("updated_at").first()
        if empty is None:
            return api_error(
                "too_many_conversations",
                site_text("chat.too_many", n=MAX_CONVERSATIONS_PER_USER),
                400,
            )
        empty.delete()
    data = json_body(request)
    model = _pick_model(data.get("model_id"), None)
    book, error = _pick_book(data, request.user)
    if error is not None:
        return error
    conversation = Conversation.objects.create(owner=request.user, model=model, book=book)
    set_audit_context(
        request,
        target_type="conversation",
        target_id=conversation.pk,
        target_repr=f"對話 #{conversation.pk}",
        details={"book_id": book.pk} if book else None,
    )
    return JsonResponse({"conversation": conversation_json(conversation), "messages": []}, status=201)


@login_required
@require_http_methods(["GET", "DELETE"])
@never_cache
def conversation_detail(request, conversation_id):
    """GET 讀一則對話的全部訊息；DELETE 整則刪掉。"""
    conversation = _own_conversation(request, conversation_id)
    set_audit_context(
        request,
        target_type="conversation",
        target_id=conversation.pk,
        target_repr=f"對話 #{conversation.pk}",
    )
    if request.method == "DELETE":
        conversation.delete()
        return JsonResponse({"deleted": True})
    return JsonResponse(
        {
            "conversation": conversation_json(conversation),
            "messages": [message_json(m) for m in conversation.messages.all()],
            # 一併回餘額：使用者按停止後就收不到串流的結算事件，靠這裡把畫面校正回真值
            "balance": request.user.credits,
        }
    )


# ── /api/chat/conversations/<id>/messages/：送出一句話（SSE） ─────────────


@login_required
@require_POST
def message_collection(request, conversation_id):
    """送出一句話，SSE 串流回覆。成功回 text/event-stream，失敗回 JSON。

    計費與章節生成同一套：先按預扣字數原子預扣，跑完依實際回覆字數多退少補，
    預扣同時是這一次的上限。收到的每一個字都算數——中途斷線也照收到的字數計費。
    """
    conversation = _own_conversation(request, conversation_id)
    config = SiteConfiguration.get()
    if not config.chat_enabled:
        return _chat_closed()
    if not config.openrouter_api_key:
        return api_error("no_api_key", site_text("errors.no_api_key"), 400)

    data = json_body(request)
    question = str(data.get("text", "")).strip()[:MAX_MESSAGE_CHARS]
    if not question:
        return api_error("empty_message", site_text("chat.empty_message"), 400)

    model = _pick_model(data.get("model_id"), conversation)
    if model is None:
        return api_error("no_model", site_text("errors.no_model"), 400)

    # 換書要在搶佔與預扣之前定案：一旦開始串流就沒有回頭路，這一次送出的
    # 是哪本書的設定必須在扣點之前就確定下來。
    book, error = _pick_book(data, request.user, conversation)
    if error is not None:
        return error

    estimate = model.estimate_cost(config.chat_estimate_chars)
    set_audit_context(
        request,
        target_type="conversation",
        target_id=conversation.pk,
        target_repr=f"對話 #{conversation.pk}",
        details={
            "model_id": model.pk,
            "estimated_credits": estimate,
            "book_id": book.pk if book else 0,
        },
    )
    return _start_reply(request, conversation, model, book, question, config)


def _start_reply(request, conversation, model, book, question, config):
    """名額、回覆權與預扣都拿到才開始串流。

    並行名額排在回覆權與預扣之前：被拒絕的請求不留下任何狀態。
    """
    try:
        release_slot = acquire_generation_slot(request.user.pk, request)
    except SlotUnavailable as exc:
        return busy_response(exc)
    try:
        reply = prepare_reply(
            request=request, conversation=conversation, model=model, book=book,
            question=question, config=config,
        )
    except ReplyBusy:
        release_slot()
        return api_error("conversation_busy", site_text("chat.busy"), 409)
    except InsufficientCredits:
        release_slot()
        return api_error(
            "insufficient_credits", site_text("dialog.insufficient_title"), 402,
            balance=request.user.credits,
        )
    except Exception:
        release_slot()
        raise
    reply.release_slot = release_slot
    try:
        return event_stream_response(reply)
    except Exception:
        reply.close()
        raise
