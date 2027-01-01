"""畫面 views（回傳 HTML）。JSON／SSE 的部分在 books/api.py。

分成三區：公開頁面（首頁、書櫃、閱讀）、會員頁面（我的書櫃、新增作品、工作台）
與贊助禮包。分界就是「要不要登入」與「看不看得到別人的東西」。

工作台頁面要準備的資料最多，獨立在 studio_page；這裡只決定作者開的是哪一章。
"""

from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db.models import Exists, OuterRef, Q, Sum
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import SupportPack
from accounts.services import SupportPackPurchaseError, purchase_support_pack
from audit.services import set_audit_context
from core.api import clean_id, clean_text
from core.models import SiteConfiguration
from core.task_return import task_return_context, task_url
from core.texts import site_text
from payments import ecpay
from payments.views import begin_checkout

from .age_access import enforce_book_access, enforce_genre_access
from .chapter_publication import PUBLISHED_CONTENT_FIELDS, as_published_chapter
from .discovery import discovery_context
from .homepage import home_collections, recommended_books
from .journeys import TABS, home_journeys, workspace_position
from .models import Book, Chapter, Genre
from .navigation import journey_context
from .navigation import reader_return_url as _reader_return_url
from .publication import table_of_contents
from .reader_library import reader_context
from .studio_page import StudioPage, ensure_first_chapter, open_workspace
from .utils import MAX_BLURB_CHARS, active_models, own_book

# 新增作品表單的內容會暫存在瀏覽器。作品建立後，轉往工作台的網址帶著這個簽章，
# 工作台驗過才請瀏覽器把那份草稿清掉。
_NEWBOOK_DRAFT_SALT = "books.newbook-draft-created"
_NEWBOOK_DRAFT_MAX_AGE = 600


@never_cache
def home(request):
    """首頁：更新、完結與長篇書列，依實際公開作品呈現。"""
    return render(
        request,
        "home.html",
        {
            **home_collections(request.user), **home_journeys(request.user),
            "recommended_books": recommended_books(request.user),
        },
    )


@never_cache
def shelf(request):
    """公開書櫃：依作品、作者、分類、完稿狀態與標籤探索，每頁 12 部。"""
    return render(request, "shelf.html", discovery_context(request))


@never_cache
def reader(request, book_id, order=None):
    """/books/<id>/ 與 /books/<id>/chapters/<章次>/：後者可直接分享到某一章。"""
    book = get_object_or_404(
        Book.objects.select_related("owner", "genre").readable_by(request.user), pk=book_id,
    )
    enforce_book_access(book, request.user)
    # 目錄只讀章名與章次；長篇作品的正文只取目前正在閱讀的一章。
    chapters = table_of_contents(book)
    if order is None:
        current = 1
    elif 1 <= order <= len(chapters):
        current = order
    else:
        raise Http404  # 指名了不存在的章次就是壞網址，不要默默跳到第一章
    chapter = _chapter_to_read(book, chapters[current - 1].pk) if chapters else None
    return_url = _reader_return_url(request.GET.get("return_to", ""))
    return render(
        request,
        "reader.html",
        {
            "book": book,
            "chapters": chapters,
            "chapter": chapter,
            "current": current,
            # 從自己的書櫃點進來的話，返回連結指回書櫃而不是公開書櫃
            "from_mine": request.GET.get("from") == "mine" and book.owner_id == request.user.id,
            "reader_return_url": return_url,
            "reader_return_label": _reader_return_label(return_url),
            **reader_context(book, request.user),
            **journey_context(request, seed_book=book, seed_chapter=chapter),
        },
    )


def _chapter_to_read(book, chapter_id):
    """正在閱讀的那一章，連同發布時用的模型名稱；整本書只有這一章載入正文。"""
    return as_published_chapter(get_object_or_404(
        book.published_chapters().select_related("published_model_used").only(
            "pk", "book_id", "order", *PUBLISHED_CONTENT_FIELDS,
            "published_model_used__id", "published_model_used__name",
        ),
        pk=chapter_id,
    ))


def _reader_return_label(return_url):
    """返回連結上的字跟著來源頁走；收件匣與閱讀書櫃以外的來源共用同一句。"""
    if return_url.startswith(reverse("books:inbox")):
        return site_text("inbox.back")
    if return_url.startswith(reverse("books:reading_library")):
        return site_text("reader.back_reading_library")
    return site_text("reader.back")


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def my_books(request):
    """GET：我的書櫃；POST：建立新作品（表單畫面在 /my/books/new/）。"""
    if request.method == "POST":
        return _create_book(request)
    books = _own_shelf(request.user)
    query = clean_text(request.GET, "q").strip()[:200]
    state = request.GET.get("state", "")
    state = state if state in {"serial", "finished"} else ""
    if query:
        books = books.filter(Q(title__icontains=query) | Q(blurb__icontains=query))
    if state:
        books = books.filter(is_finished=state == "finished")
    return render(
        request,
        "library.html",
        {
            "books": books,
            **_credit_summary(request.user),
            "search_query": query,
            "current_state": state,
            "ordering_enabled": not query and not state,
        },
    )


def _own_shelf(user):
    """作者自己的書櫃。

    作者自己排的順序優先；沒排過的（sort_order=0，例如剛建立的）排在最前面，
    同分再照最近更新。公開書櫃走 Book.Meta.ordering，不受這裡影響。
    """
    return (
        user.books.for_age(user).select_related("genre")
        .with_chapter_stats()
        # 閱讀頁只列已發布的章節；只看「已生成」會給出點進去沒有內容的連結。
        .annotate(has_published_chapter=Exists(
            Chapter.objects.published().filter(book_id=OuterRef("pk")),
        ))
        .order_by("sort_order", "-updated_at")
    )


def _credit_summary(user) -> dict:
    """書櫃側欄的 credit 概況：累計用量、最近的異動，以及領過的禮包。"""
    purchases = user.support_pack_purchases.all()
    return {
        "total_used": -user.transactions.filter(delta__lt=0).aggregate(
            total=Sum("delta", default=0),
        )["total"],
        "transactions": user.transactions.all()[:20],
        "purchase_count": purchases.count(),
        "last_purchase": purchases.first(),
    }


@login_required
def new_book_form(request):
    """新增作品的表單畫面；送出後由 POST /my/books/ 建立。"""
    return _render_new_book(request, {"title": "", "genre": "", "blurb": ""})


def _render_new_book(request, data, errors=None):
    """渲染新增作品表單。驗證失敗時把使用者填過的值原樣帶回去，不要讓他重打。"""
    return render(
        request,
        "newbook.html",
        {"genres": Genre.objects.for_age(request.user).filter(is_active=True),
         "errors": errors or {}, "data": data, "max_blurb_chars": MAX_BLURB_CHARS},
    )


def _create_book(request):
    """POST /my/books/：建立作品，並順手開好第一章。

    只收書名、分類與簡介三個欄位。全局提示與公開狀態刻意不在這裡設定——
    新作品一律從私人開始，寫到想見人再由作者自己在工作台公開。
    """
    data = {
        "title": clean_text(request.POST, "title").strip(),
        "genre": request.POST.get("genre", ""),
        "blurb": clean_text(request.POST, "blurb").strip(),
    }
    if not data["title"]:
        return _render_new_book(request, data, {"title": site_text("newbook.error_title")})
    genre_pk = clean_id(data["genre"])
    genre = Genre.objects.filter(is_active=True, pk=genre_pk).first() if genre_pk else None
    enforce_genre_access(genre, request.user)
    book = Book.objects.create(
        owner=request.user,
        title=data["title"][:100],
        genre=genre,
        blurb=data["blurb"][:MAX_BLURB_CHARS],
        # 全局提示與公開狀態在工作台設定；新增頁不接受這兩個欄位。
        # 新作品一律從私人開始，寫到想見人再由作者自己公開。
        global_prompt="",
        is_public=False,
        default_model=active_models().first(),
    )
    chapter = Chapter.objects.create(book=book, order=1, title=site_text("book.untitled"))
    set_audit_context(
        request,
        target_type="book",
        target_id=book.pk,
        target_repr=f"作品 #{book.pk}",
        details={
            "genre_id": book.genre_id,
            "model_id": book.default_model_id,
            "is_public": book.is_public,
            "initial_chapter_id": chapter.pk,
        },
    )
    return redirect(_studio_url_for_new_book(request, book))


def _studio_url_for_new_book(request, book):
    """建立後直接進工作台；表單帶著草稿代號時附上簽章，讓工作台知道那份草稿可以清了。"""
    destination = reverse("books:studio", kwargs={"book_id": book.pk})
    draft_token = request.POST.get("newbook_draft_token", "")
    if draft_token and len(draft_token) <= 100:
        signal = signing.dumps(
            {"book_id": book.pk, "user_id": request.user.pk, "token": draft_token},
            salt=_NEWBOOK_DRAFT_SALT,
        )
        destination += "?" + urlencode({"created_draft": signal})
    return destination


def _completed_newbook_draft(request, book):
    """簽章只證明此帳號剛建立了指定作品，不含原稿也不共享分頁狀態。"""
    signal = request.GET.get("created_draft", "")
    if not signal or len(signal) > 1000:
        return ""
    try:
        created = signing.loads(
            signal, salt=_NEWBOOK_DRAFT_SALT, max_age=_NEWBOOK_DRAFT_MAX_AGE,
        )
    except signing.BadSignature:
        return ""
    if not isinstance(created, dict):
        return ""
    token = created.get("token", "")
    return token if (
        created.get("book_id") == book.pk and created.get("user_id") == request.user.pk
        and isinstance(token, str) and 0 < len(token) <= 100
    ) else ""


@login_required
@never_cache
def studio(request, book_id, chapter_id=None):
    """工作台。五個分頁共用同一個頁面，切換由前端處理。

    沒指定章節就導向上次停留的那一章，網址永遠指名到某一章。頁面要用的資料
    一次備齊交給前端，之後的互動全走 API。
    """
    book = own_book(request, book_id)
    draft_token = _completed_newbook_draft(request, book)
    if chapter_id is None:
        return redirect(_studio_entry_url(request, book, draft_token))
    # 只在真正開啟章節時回收過期作業並比對全書的草稿與發布版。
    chapters = open_workspace(request, book)
    chapter = next((c for c in chapters if c.pk == chapter_id), None)
    if chapter is None:
        raise Http404
    try:
        chapter.refresh_from_db(fields=["prompt", "content"], from_queryset=Chapter.objects.filter(book=book))
    except Chapter.DoesNotExist:
        raise Http404 from None
    return render(
        request,
        "studio.html",
        {
            **StudioPage(request, book, chapters, chapter).context(),
            "completed_newbook_draft_token": draft_token,
        },
    )


def _studio_entry_url(request, book, draft_token):
    """沒指名章節時要轉去哪裡：上次停留的章節與分頁，網址上的 ?tab= 優先。"""
    chapter_id, tab = workspace_position(book)
    if chapter_id is None:
        chapter_id = ensure_first_chapter(request, book).pk
    destination = reverse("books:studio_chapter", args=[book.pk, chapter_id])
    params = {}
    if request.GET.get("tab") in TABS:
        params["tab"] = request.GET["tab"]
    elif tab != "write":
        params["tab"] = tab
    if draft_token:
        # 草稿訊號要跟著帶到章節頁，那一頁才會請瀏覽器清掉草稿。
        params["created_draft"] = request.GET["created_draft"]
    return destination + "?" + urlencode(params) if params else destination


def _support_pack_card(pack, user, now, payable):
    """建立前台顯示狀態；最終購買資格仍由開單與入帳時的服務重新檢查。"""
    purchase_status = pack.purchase_status(user, at=now)
    next_eligible_at = purchase_status["next_eligible_at"]
    can_purchase, status = purchase_status["can_purchase"], purchase_status["code"]
    if can_purchase and pack.price_twd and not payable:
        # 付費禮包要經綠界付款；金流未啟用時不給按，免費禮包照常可領。
        can_purchase, status = False, "payment_unavailable"
    return {
        "pack": pack,
        "can_purchase": can_purchase,
        "status": status,
        "purchase_key": uuid4(),
        "period_label": pack.period_label,
        "availability_label": pack.availability_label(now),
        "next_eligible_at": next_eligible_at,
        "next_eligible_label": (
            site_text("plans.next_eligible", date=timezone.localtime(next_eligible_at).strftime("%Y/%m/%d %H:%M"))
            if next_eligible_at
            else ""
        ),
    }


@login_required
def support_packs(request):
    """會員 credit 禮包頁：可購買的禮包卡片，加上各模型的費率換算。"""
    config = SiteConfiguration.get()
    models = active_models()
    now = timezone.now()
    packs = SupportPack.objects.filter(is_active=True)
    payable = ecpay.is_enabled()
    pack_cards = [_support_pack_card(pack, request.user, now, payable) for pack in packs]
    rates = [
        {
            "model": m,
            "per_chapter": m.estimate_cost(config.default_chapter_chars),
        }
        for m in models
    ]
    return render(
        request,
        "plans.html",
        {
            **task_return_context(request),
            "pack_cards": pack_cards,
            "rates": rates,
            "config": {"default_chapter_chars": config.default_chapter_chars},
        },
    )


@require_GET
def legacy_plans(request):
    """保留舊書籤，但不保留任何舊方案操作。"""
    return HttpResponsePermanentRedirect(reverse("books:support_packs"))


@login_required
@require_POST
def buy_support_pack(request):
    """付費禮包開現金訂單並送往綠界，付款確認後才入帳；免費禮包直接領取。"""
    pack = get_object_or_404(SupportPack, pk=clean_id(request.POST.get("pack")))
    if pack.price_twd:
        return begin_checkout(request, pack)
    destination = task_url("books:support_packs", task_return_context(request)["return_task"])
    try:
        purchase = purchase_support_pack(
            user=request.user,
            support_pack=pack,
            request_key=request.POST.get("request_key") or None,
        )
    except SupportPackPurchaseError as error:
        _report_claim_denied(request, pack, error)
    else:
        _report_claim(request, pack, purchase)
    return redirect(f"{destination}#pack-{pack.pk}")


def _report_claim_denied(request, pack, error):
    """領不到免費禮包：把原因告訴會員，並留給稽核紀錄。"""
    messages.error(request, str(error))
    next_eligible_at = getattr(error, "next_eligible_at", None)
    _audit_free_pack(
        request,
        pack,
        action="billing.support_pack_purchase_denied",
        description="拒絕領取免費 credit 禮包",
        succeeded=False,
        details={
            "error_code": getattr(error, "code", "purchase_unavailable"),
            "payment_mode": "free",
            "next_eligible_at": next_eligible_at.isoformat() if next_eligible_at else "",
        },
    )


def _report_claim(request, pack, purchase):
    """免費禮包已入帳：告訴會員領到多少，並留給稽核紀錄。"""
    request.user.refresh_from_db(fields=["credits"])
    messages.success(
        request,
        site_text(
            "plans.purchased", pack=purchase.support_pack_name, n=f"{purchase.credits_granted:,}",
        ),
    )
    _audit_free_pack(
        request,
        pack,
        action="billing.support_pack_purchased",
        description="領取免費 credit 禮包",
        details={
            "purchase_id": purchase.pk,
            "credits_added": purchase.credits_granted,
            "balance_after": purchase.balance_after,
            "payment_mode": "free",
        },
    )


def _audit_free_pack(request, pack, **event):
    set_audit_context(
        request,
        target_type="support_pack",
        target_id=pack.pk,
        target_repr=f"贊助禮包 #{pack.pk}",
        **event,
    )
