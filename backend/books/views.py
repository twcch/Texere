"""畫面 views（回傳 HTML）。JSON／SSE 的部分在 books/api.py。

分成三區：公開頁面（首頁、書櫃、閱讀）、會員頁面（我的書櫃、新增作品、工作台）
與贊助禮包。分界就是「要不要登入」與「看不看得到別人的東西」。

工作台是這裡最大的一支：它把整個頁面要用的資料一次組成 studio_cfg 交給前端，
之後的所有互動都走 API，不再重新載入頁面。
"""

from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db.models import Exists, OuterRef, Prefetch, Q, Sum
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import SupportPack
from accounts.services import SupportPackPurchaseError, purchase_support_pack
from audit.models import ActivityLog
from audit.services import log_event, set_audit_context
from core.api import clean_text
from core.models import SiteConfiguration
from core.task_return import issue_return_task, resolve_return_task, task_return_context, task_url
from core.texts import site_text
from payments import ecpay
from payments.views import begin_checkout

from .age_access import enforce_book_access, enforce_genre_access
from .application.character_notes import CHARACTER_AI_NOTES_ESTIMATE_CHARS
from .application.prompt_ideas import IDEA_ESTIMATE_CHARS, recover_stale_idea_batches
from .chapter_publication import (
    PUBLISHED_CONTENT_FIELDS,
    PUBLISHED_METADATA_FIELDS,
    as_published_chapter,
    unpublished_changes_annotation,
)
from .discovery import discovery_context
from .endpoints.common import _clean_id
from .homepage import home_collections
from .idea_context import idea_story_version
from .journeys import TABS, home_journeys, workspace_destination
from .models import Book, Chapter, Genre, PromptPresetField
from .navigation import journey_context
from .navigation import reader_return_url as _reader_return_url
from .reader_library import reader_context
from .recaps import RECAP_ESTIMATE_CHARS, recap_estimate_for
from .samples import style_sample_stats
from .services import chapter_characters
from .utils import (
    EXPAND_GROWTH,
    MAX_AI_INSTRUCTION_CHARS,
    MAX_BLURB_CHARS,
    MAX_CHAPTER_CONTENT_CHARS,
    MAX_CHAPTER_PROMPT_CHARS,
    MAX_CHARACTER_AI_NOTES_CHARS,
    MAX_CHARACTER_PROFILE_CHARS,
    MAX_EXTRA_PROMPT_CHARS,
    MAX_GLOBAL_PROMPT_CHARS,
    MAX_PROMPT_DETAIL_LABEL_CHARS,
    MAX_PROMPT_DETAIL_VALUE_CHARS,
    MAX_PROMPT_DETAILS,
    MAX_PROP_PROFILE_CHARS,
    active_models,
    own_book,
    prompt_rows,
    reset_stale_generating,
)

# ── 公開頁面 ──────────────────────────────────────────────────────────────

_NEWBOOK_DRAFT_SALT = "books.newbook-draft-created"
_NEWBOOK_DRAFT_MAX_AGE = 600

@never_cache
def home(request):
    """首頁：更新、完結與長篇書列，依實際公開作品呈現。"""
    return render(
        request,
        "home.html",
        {**home_collections(request.user), **home_journeys(request.user)},
    )


@never_cache
def shelf(request):
    """公開書櫃：依作品、作者、分類、完稿狀態與標籤探索，每頁 12 部。"""
    return render(request, "shelf.html", discovery_context(request))


@never_cache
def reader(request, book_id, order=None):
    """/books/<id>/ 與 /books/<id>/chapters/<章次>/：後者可直接分享到某一章。"""
    book = get_object_or_404(Book.objects.select_related("owner", "genre").readable_by(request.user), pk=book_id)
    enforce_book_access(book, request.user)
    # 目錄只讀章名與章次；長篇作品的正文只取目前正在閱讀的一章。
    chapters = [as_published_chapter(c, include_content=False) for c in
                book.published_chapters().only("pk", "book_id", "order", *PUBLISHED_METADATA_FIELDS)]
    book._done_count = len(chapters)
    book._total_words = sum(c.word_count for c in chapters)
    book._publication_stats = True
    if order is None:
        current = 1
    elif 1 <= order <= len(chapters):
        current = order
    else:
        raise Http404  # 指名了不存在的章次就是壞網址，不要默默跳到第一章
    chapter = (
        as_published_chapter(get_object_or_404(
            book.published_chapters().select_related("published_model_used").only(
                "pk", "book_id", "order", *PUBLISHED_CONTENT_FIELDS,
                "published_model_used__id", "published_model_used__name",
            ), pk=chapters[current - 1].pk,
        ))
        if chapters else None
    )
    # 從自己的書櫃點進來的話，返回連結指回書櫃而不是公開書櫃
    from_mine = request.GET.get("from") == "mine" and book.owner_id == request.user.id
    return_url = _reader_return_url(request.GET.get("return_to", ""))
    return render(
        request,
        "reader.html",
        {
            "book": book,
            "chapters": chapters,
            "chapter": chapter,
            "current": current,
            "from_mine": from_mine,
            "reader_return_url": return_url,
            "reader_return_label": site_text("inbox.back") if return_url.startswith(reverse("books:inbox"))
            else site_text("reader.back_reading_library") if return_url.startswith(reverse("books:reading_library"))
            else site_text("reader.back"),
            **reader_context(book, request.user),
            **journey_context(request, seed_book=book, seed_chapter=chapter),
        },
    )


# ── 會員頁面 ──────────────────────────────────────────────────────────────

@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def my_books(request):
    """GET：我的書櫃；POST：建立新作品（表單畫面在 /my/books/new/）。"""
    if request.method == "POST":
        return _create_book(request)
    # 作者自己排的順序優先；沒排過的（sort_order=0，例如剛建立的）排在最前面，
    # 同分再照最近更新。公開書櫃走 Book.Meta.ordering，不受這裡影響。
    books = (
        request.user.books.for_age(request.user).select_related("genre")
        .with_chapter_stats()
        # 閱讀頁只列已發布的章節；只看「已生成」會給出點進去沒有內容的連結。
        .annotate(has_published_chapter=Exists(Chapter.objects.published().filter(book_id=OuterRef("pk"))))
        .order_by("sort_order", "-updated_at")
    )
    query = clean_text(request.GET, "q").strip()[:200]
    state = request.GET.get("state", "")
    state = state if state in {"serial", "finished"} else ""
    if query:
        books = books.filter(Q(title__icontains=query) | Q(blurb__icontains=query))
    if state:
        books = books.filter(is_finished=state == "finished")
    total_used = -request.user.transactions.filter(delta__lt=0).aggregate(
        total=Sum("delta", default=0),
    )["total"]
    transactions = request.user.transactions.all()[:20]
    purchases = request.user.support_pack_purchases.all()
    return render(
        request,
        "library.html",
        {
            "books": books,
            "total_used": total_used,
            "transactions": transactions,
            "purchase_count": purchases.count(),
            "last_purchase": purchases.first(),
            "search_query": query,
            "current_state": state,
            "ordering_enabled": not query and not state,
        },
    )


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
    genre_pk = _clean_id(data["genre"])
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
    draft_token = request.POST.get("newbook_draft_token", "")
    destination = reverse("books:studio", kwargs={"book_id": book.pk})
    if draft_token and len(draft_token) <= 100:
        signal = signing.dumps(
            {"book_id": book.pk, "user_id": request.user.pk, "token": draft_token},
            salt=_NEWBOOK_DRAFT_SALT,
        )
        destination += "?" + urlencode({"created_draft": signal})
    return redirect(destination)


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


def _id_url_template(name: str, *args) -> str:
    """結尾帶 id 的網址樣板：把 id 換成 {id} 交給前端替換。"""
    url = reverse(name, args=[*args, 0])
    return url[: url.rfind("0/")] + "{id}/"


@login_required
@never_cache
def studio(request, book_id, chapter_id=None):
    """工作台。五個分頁共用同一個頁面，切換由前端處理。

    進來時做兩件收拾工作：還原伺服器中斷造成的殭屍「生成中」章節，
    以及在整本沒有章節時補一章空白的第一章（作者把唯一的一章刪掉之後
    就會走到這裡）。沒指定章節就導向第一章，網址永遠指名到某一章。

    頁面要用的所有資料一次組成 studio_cfg 交給前端，之後的互動全走 API。
    """
    book = own_book(request, book_id)
    completed_draft_token = _completed_newbook_draft(request, book)
    recover_stale_idea_batches(request.user)
    stale_count = reset_stale_generating(book)
    if stale_count:
        log_event(
            request=request,
            actor=request.user,
            source=ActivityLog.Source.SYSTEM,
            category=ActivityLog.Category.AI,
            action="ai.stale_generations_recovered",
            description="還原逾時的章節生成狀態",
            target_type="book",
            target_id=book.pk,
            target_repr=f"作品 #{book.pk}",
            details={"chapter_count": stale_count},
        )
    # 章節清單在資料庫比對草稿與發布版，不把任何正文傳回應用程式。
    chapters = list(book.chapters.defer("content", "published_content").annotate(
        has_unpublished_changes=unpublished_changes_annotation(),
    ))
    if not chapters:
        first = Chapter.objects.create(book=book, order=1, title=site_text("book.untitled"))
        first.has_unpublished_changes = True
        chapters = [first]
        log_event(
            request=request,
            actor=request.user,
            source=ActivityLog.Source.SYSTEM,
            category=ActivityLog.Category.CHAPTER,
            action="chapter.created_automatically",
            description="系統補建第一章",
            target_type="chapter",
            target_id=first.pk,
            target_repr=f"章節 #{first.pk}",
            details={"book_id": book.pk, "order": first.order},
        )
    if chapter_id is None:
        destination = workspace_destination(book, chapters)
        if request.GET.get("tab") in TABS:
            destination = destination.split("?", 1)[0] + "?" + urlencode({"tab": request.GET["tab"]})
        if completed_draft_token:
            destination += ("&" if "?" in destination else "?") + urlencode({"created_draft": request.GET["created_draft"]})
        return redirect(destination)
    chapter = next((c for c in chapters if c.pk == chapter_id), None)
    if chapter is None:
        raise Http404
    config = SiteConfiguration.get()
    genres = list(Genre.objects.for_age(request.user).filter(is_active=True))
    if book.genre and book.genre not in genres:
        genres.append(book.genre)   # 分類後來被停用時，不能因為進來看一眼就被清掉
    models = list(active_models())
    # AI 補完沒有固定費用（依實際產出的字數計），按鈕上就不掛數字了。
    # 提示欄空的是「擬」、已經有字是「補完」，由載入頁面時的本章提示決定。
    suggest_btn = site_text("studio.suggest_btn_free")
    expand_btn = site_text("studio.expand_btn_free")
    selected = book.default_model if (book.default_model and book.default_model.is_active) else (models[0] if models else None)
    body_estimate = selected.estimate_cost(config.default_chapter_chars) if selected else 0
    characters = list(book.characters.prefetch_related(
        "prompt_details", Prefetch("chapters", queryset=Chapter.objects.only("pk")),
    ))
    has_chapter_characters = bool(chapter_characters(book, chapter, characters))
    notes_estimate = selected.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS) if selected and has_chapter_characters else 0
    recap_estimate = recap_estimate_for(selected) if selected and book.auto_recap else 0
    estimate = body_estimate + notes_estimate + recap_estimate
    from django.middleware.csrf import get_token

    character_presets = PromptPresetField.active_for(PromptPresetField.Scope.CHARACTER)
    prop_presets = PromptPresetField.active_for(PromptPresetField.Scope.PROP)
    studio_cfg = {
        "csrf": get_token(request),
        "workspaceVisitUrl": reverse("api:workspace_visit", args=[book.pk]),
        "userId": request.user.pk,
        "bookId": book.pk,
        "bookTitle": book.title,
        "chapterDisplayNo": chapter.display_no,
        "siteName": config.site_name,
        "chapterId": chapter.pk,
        "chapterStatus": chapter.status,
        "taskReturnToken": issue_return_task(request.user, kind="studio", book_id=book.pk, chapter_id=chapter.pk),
        "taskPacksUrl": task_url("books:support_packs", issue_return_task(
            request.user, kind="studio", book_id=book.pk, chapter_id=chapter.pk,
        )),
        "returnedTask": bool((returned_task := resolve_return_task(request.user, request.GET.get("return_task", "")))
                             and returned_task.kind == "studio" and returned_task.book_id == book.pk
                             and returned_task.chapter_id == chapter.pk),
        "taskReturnSaveFailed": site_text("task_return.save_failed"),
        "chapterWords": chapter.word_count,
        "chapterModel": chapter.model_used.name if chapter.model_used else "",
        "chapterPublished": bool(chapter.published_at),
        "chapterUnpublishedChanges": bool(chapter.has_unpublished_changes),
        "chapterScheduledAt": chapter.scheduled_publish_at.isoformat() if chapter.scheduled_publish_at else "",
        # 與伺服器截斷位置相同的上限；前端超過時保留原文、不送出。
        "limits": {
            "content": MAX_CHAPTER_CONTENT_CHARS,
            "chapterPrompt": MAX_CHAPTER_PROMPT_CHARS,
            "globalPrompt": MAX_GLOBAL_PROMPT_CHARS,
            "characterProfile": MAX_CHARACTER_PROFILE_CHARS,
            "propProfile": MAX_PROP_PROFILE_CHARS,
            "aiNotes": MAX_CHARACTER_AI_NOTES_CHARS,
            "regen": MAX_EXTRA_PROMPT_CHARS,
        },
        "chapters": [
            {
                "id": c.pk,
                "status": c.status,
                "url": reverse("books:studio_chapter", args=[book.pk, c.pk]),
            }
            for c in chapters
        ],
        "urls": {
            "book": reverse("api:book", args=[book.pk]),
            "duplicate_book": reverse("api:book_duplicate", args=[book.pk]),
            "chapters": reverse("api:chapters", args=[book.pk]),
            "chapterOrder": reverse("api:chapter_order", args=[book.pk]),
            "characterOrder": reverse("api:character_order", args=[book.pk]),
            "chapter": reverse("api:chapter", args=[book.pk, chapter.pk]),
            "promptSuggestions": reverse("api:prompt_suggestions", args=[book.pk, chapter.pk]),
            "generations": reverse("api:generations", args=[book.pk, chapter.pk]),
            "revisions": reverse("api:chapter_revisions", args=[book.pk, chapter.pk]),
            "publication": reverse("api:chapter_publication", args=[book.pk, chapter.pk]),
            "settingHistory": reverse("books:setting_history", args=[book.pk]),
            "revision": reverse("api:chapter_revision", args=[book.pk, chapter.pk, 0]).replace(
                "/revisions/0/", "/revisions/{id}/",
            ),
            "restoreRevision": reverse("api:chapter_revision_restore", args=[book.pk, chapter.pk, 0]).replace(
                "/revisions/0/", "/revisions/{id}/",
            ),
            "bookPromptSuggestions": reverse("api:book_prompt_suggestions", args=[book.pk]),
            "promptIdeas": reverse("api:prompt_ideas", args=[book.pk]),
            "bookContent": reverse("api:book_content", args=[book.pk]),
            "characters": reverse("api:characters", args=[book.pk]),
            "character": _id_url_template("api:character", book.pk),
            "characterProfileSuggestions": reverse(
                "api:character_profile_suggestions", args=[book.pk, 0]
            ).replace("/characters/0/", "/characters/{id}/"),
            "propOrder": reverse("api:prop_order", args=[book.pk]),
            "props": reverse("api:props", args=[book.pk]),
            "prop": _id_url_template("api:prop", book.pk),
            "propProfileSuggestions": reverse(
                "api:prop_profile_suggestions", args=[book.pk, 0]
            ).replace("/props/0/", "/props/{id}/"),
        },
        "defaultChars": config.default_chapter_chars,
        "hasChapterCharacters": has_chapter_characters,
        "characterAiNotesEstimateChars": CHARACTER_AI_NOTES_ESTIMATE_CHARS,
        "autoRecap": book.auto_recap,
        "recapEstimateChars": RECAP_ESTIMATE_CHARS,
        "expandGrowth": EXPAND_GROWTH,
        "aiInstructionLimit": MAX_AI_INSTRUCTION_CHARS,
        "ideaEstimateChars": IDEA_ESTIMATE_CHARS,
        "ideaStoryVersion": idea_story_version(book),
        "ideaTexts": {
            key: site_text("ideas." + key)
            for key in (
                "loading", "initial_cost", "cached", "no_ideas",
                "insert", "inserted", "reason", "retry", "pending", "check_result", "stale",
                "ready", "cost", "too_long", "unavailable", "failed", "connection",
                "idle", "generate", "refresh_paid", "not_charged", "refunded", "unconfirmed",
            )
        },
        "aiComposerTexts": {
            "count": site_text("dialog.ai_fill_count"),
            "draftSaved": site_text("dialog.ai_fill_draft_saved"),
            "draftRestored": site_text("dialog.ai_fill_draft_restored"),
            "draftMemory": site_text("dialog.ai_fill_draft_memory"),
            "draftEmpty": site_text("dialog.ai_fill_draft_empty"),
            "tooLong": site_text("dialog.ai_fill_too_long"),
            "busy": site_text("dialog.ai_fill_busy"),
            "focusExpand": site_text("dialog.ai_fill_focus_expand"),
            "focusRestore": site_text("dialog.ai_fill_focus_restore"),
            "submitting": site_text("studio.generating_btn"),
            "idle": site_text("dialog.ai_fill_confirm_free"),
            "networkError": site_text("js.err_network"),
        },
        "characterPresetLabels": [p.label for p in character_presets],
        "propPresetLabels": [p.label for p in prop_presets],
        "detailLimits": {
            "rows": MAX_PROMPT_DETAILS,
            "label": MAX_PROMPT_DETAIL_LABEL_CHARS,
            "value": MAX_PROMPT_DETAIL_VALUE_CHARS,
        },
        "texts": {
            "saveReady": site_text("ui.studio_save_ready"),
            "savePending": site_text("ui.studio_save_pending"),
            "saveSaving": site_text("ui.studio_save_saving"),
            "saveSaved": site_text("ui.studio_save_saved"),
            "saveFailed": site_text("ui.studio_save_failed"),
            "bookTitleRequired": site_text("newbook.error_title"),
            "navOpen": site_text("ui.studio_nav_open"),
            "navClose": site_text("ui.studio_nav_close"),
            "workspaceModel": site_text("ui.studio_model"),
            "detailNameLabel": site_text("ui.studio_detail_name"),
            "detailValueLabel": site_text("ui.studio_detail_value"),
            "generateBtn": site_text("studio.generate_btn"),
            "generatingBtn": site_text("studio.generating_btn"),
            "regen": site_text("studio.regen"),
            "regenConfirm": site_text("dialog.regen_confirm"),
            "generatingNote": site_text("studio.generating_note"),
            "statusDone": site_text("studio.status_done"),
            "statusGenerating": site_text("studio.status_generating"),
            "statusDraft": site_text("studio.status_draft"),
            "wordsSuffix": site_text("studio.words_suffix"),
            "notGenerated": site_text("studio.not_generated"),
            "editContent": site_text("studio.edit_content"),
            "editContentDone": site_text("studio.edit_content_done"),
            "contentSaving": site_text("studio.content_saving"),
            "contentSaved": site_text("studio.content_saved"),
            "contentSaveFailed": site_text("studio.content_save_failed"),
            "draftEstimate": site_text("studio.draft_estimate"),
            "estimateValue": site_text("studio.estimate_value"),
            "generationCostEstimate": site_text("studio.generation_cost_estimate"),
            "generationCosts": site_text("studio.generation_costs"),
            "characterAiNotesCostHint": site_text("studio.character_ai_notes_cost_hint"),
            "characterAiNotesNoCost": site_text("studio.character_ai_notes_no_cost"),
            "recapCost": site_text("studio.recap_cost"),
            "recapCostHint": site_text("studio.recap_cost_hint"),
            "rateUnit": site_text("studio.rate_unit"),
            "public": site_text("studio.public"),
            "private": site_text("studio.private"),
            "serial": site_text("studio.serial"),
            "finished": site_text("studio.finished"),
            "errSuggest": site_text("js.err_suggest"),
            "errNetwork": site_text("js.err_network"),
            "orderSelect": site_text("studio.order_select"),
            "orderUp": site_text("studio.order_up"),
            "orderDown": site_text("studio.order_down"),
            "orderSaving": site_text("studio.order_saving"),
            "orderSaved": site_text("studio.order_saved"),
            "orderFailed": site_text("studio.order_failed"),
            "chapterScopeAll": site_text("studio.scope_all"),
            "chapterScopeSelected": site_text("studio.scope_selected"),
            "errGenerate": site_text("js.err_generate"),
            "errStream": site_text("js.err_stream"),
            "characterSaving": site_text("studio.character_saving"),
            "characterSaved": site_text("studio.character_saved"),
            "characterUntitled": site_text("character.untitled"),
            "bookLoading": site_text("studio.book_loading"),
            "bookMeta": site_text("studio.book_meta"),
            "bookEmpty": site_text("studio.book_empty"),
            "leadName": site_text("studio.lead_name"),
            "mainName": site_text("studio.main_name"),
            "characterEmpty": site_text("studio.character_empty"),
            "characterDeleteBody": site_text("dialog.character_delete_body"),
            "propSaving": site_text("studio.prop_saving"),
            "propSaved": site_text("studio.prop_saved"),
            "propUntitled": site_text("prop.untitled"),
            "propEmpty": site_text("studio.prop_empty"),
            "propDeleteBody": site_text("dialog.prop_delete_body"),
            "detailLabelPh": site_text("studio.detail_label_ph"),
            "aiFillReload": site_text("dialog.ai_fill_reload"),
            "aiTargetGlobal": site_text("dialog.ai_fill_target_global"),
            "aiTargetChapter": site_text("dialog.ai_fill_target_chapter"),
            "aiTargetCharacter": site_text("dialog.ai_fill_target_character"),
            "aiTargetProp": site_text("dialog.ai_fill_target_prop"),
            "deleteBody": site_text("dialog.delete_body"),
            "deleteBodyLast": site_text("dialog.delete_body_last"),
            "regenExpandHint": site_text("dialog.regen_expand_hint"),
            "detailValuePh": site_text("studio.detail_value_ph"),
            "removeDetail": site_text("studio.remove_detail"),
            "fieldOverLimit": site_text("studio.field_over_limit"),
            "toastClose": site_text("studio.toast_close"),
            "titleSaveFailed": site_text("studio.title_save_failed"),
            "settingReverted": site_text("studio.setting_reverted"),
            "contentWordCount": site_text("studio.content_word_count"),
            "contentLimit": site_text("studio.content_limit"),
            "publishUnpublished": site_text("publish.unpublished"),
            "publishPublished": site_text("publish.published"),
            "publishChanged": site_text("publish.state_changed"),
            "publishMarkerChanged": site_text("studio.publish_marker_changed"),
            "publishMarkerScheduled": site_text("publish.marker_scheduled"),
            "publishScheduled": site_text("publish.state_scheduled"),
            "publishMarkerNew": site_text("studio.publish_marker_new"),
            "detailRemoved": site_text("studio.detail_removed"),
            "detailUndo": site_text("studio.detail_undo"),
            "aiFillHistoryLink": site_text("studio.ai_fill_history_link"),
            "bookDeleteTypeLabel": site_text("studio.book_delete_type_label"),
            "genStopping": site_text("studio.gen_stopping"),
            "genInterrupted": site_text("studio.gen_interrupted"),
            "genStopPending": site_text("studio.gen_stop_pending"),
            "genStoppedRestored": site_text("studio.gen_stopped_restored"),
            "genStoppedCompleted": site_text("studio.gen_stopped_completed"),
            "genStoppedPartial": site_text("studio.gen_stopped_partial"),
            "genStoppedEmpty": site_text("studio.gen_stopped_empty"),
            "genStopBilling": site_text("studio.gen_stop_billing"),
            "genObserving": site_text("studio.gen_observing"),
        },
    }
    lead = next((c for c in characters if c.is_lead), None)
    mains = [c for c in characters if not c.is_lead]
    # 三個提示詞編輯區各自的細項：後台設定的預設欄位 + 會員自己加的
    global_rows = prompt_rows(book.prompt_details.all(), PromptPresetField.Scope.GLOBAL)
    chapter_rows = prompt_rows(chapter.prompt_details.all(), PromptPresetField.Scope.CHAPTER)
    for character in characters:
        # 模板只能走屬性，掛在角色上比另外傳一個以 pk 為鍵的字典好取用
        character.detail_rows = prompt_rows(
            character.prompt_details.all(), PromptPresetField.Scope.CHARACTER,
            presets=character_presets,
        )
        character.chapter_ids = {c.pk for c in character.chapters.all()}
    for row in chapters:
        # 新增角色與新增物件的兩份範本各列一次全部章節（其他卡片由 studio.js 複製），章名先組好。
        row.pick_label = f"{row.display_no}〈{row.title}〉"
    props = list(book.props.prefetch_related(
        "prompt_details", Prefetch("chapters", queryset=Chapter.objects.only("pk")),
    ))
    for prop in props:
        prop.detail_rows = prompt_rows(
            prop.prompt_details.all(), PromptPresetField.Scope.PROP, presets=prop_presets,
        )
        prop.chapter_ids = {c.pk for c in prop.chapters.all()}
    character_suggest_label = site_text("studio.character_suggest_btn_free")
    prop_suggest_label = site_text("studio.prop_suggest_btn_free")
    global_suggest_label = site_text("studio.global_suggest_btn_free")
    ai_fill_label = site_text("dialog.ai_fill_confirm_free")
    # 子選單：預設停在「內文撰寫」，?tab=settings 直接開在「全局設定」
    tab = request.GET.get("tab")
    active_tab = tab if tab in ("settings", "characters", "props", "book") else "write"
    # 內文撰寫的兩個視圖：還沒生成的章節先停在提示詞，寫完了就直接看內文；?view= 記住作者上次的選擇
    requested_view = request.GET.get("view")
    active_view = requested_view if requested_view in ("prompt", "content") else (
        "content" if chapter.content.strip() else "prompt"
    )
    return render(
        request,
        "studio.html",
        {
            "active_tab": active_tab,
            "active_view": active_view,
            "completed_newbook_draft_token": completed_draft_token,
            "global_rows": global_rows,
            "chapter_rows": chapter_rows,
            "characters": characters,
            "character_suggest_label": character_suggest_label,
            "props": props,
            "prop_suggest_label": prop_suggest_label,
            "lead": lead,
            "mains": mains,
            "global_suggest_label": global_suggest_label,
            "ai_fill_label": ai_fill_label,
            "ai_instruction_limit": MAX_AI_INSTRUCTION_CHARS,
            "body_estimate": body_estimate,
            "notes_estimate": notes_estimate,
            "recap_estimate": recap_estimate,
            "sample_stats": style_sample_stats(book),
            "idea_estimate": selected.estimate_cost(IDEA_ESTIMATE_CHARS) if selected else 0,
            "book": book,
            "chapters": chapters,
            "chapter": chapter,
            "genres": genres,
            "models": models,
            "selected_model": selected,
            "estimate": estimate,
            "config": {"default_chapter_chars": config.default_chapter_chars},
            "suggest_label": expand_btn if chapter.prompt_text() else suggest_btn,
            "studio_cfg": studio_cfg,
        },
    )


# ── 贊助禮包與計費 ────────────────────────────────────────────────────────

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
            "ecpay_is_stage": payable and ecpay.EcpayConfig.from_settings().is_stage,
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
    pack = get_object_or_404(SupportPack, pk=_clean_id(request.POST.get("pack")))
    if pack.price_twd:
        return begin_checkout(request, pack)
    task_context = task_return_context(request)
    destination = task_url("books:support_packs", task_context["return_task"])
    try:
        purchase = purchase_support_pack(
            user=request.user,
            support_pack=pack,
            request_key=request.POST.get("request_key") or None,
        )
    except SupportPackPurchaseError as exc:
        messages.error(request, str(exc))
        next_eligible_at = getattr(exc, "next_eligible_at", None)
        set_audit_context(
            request,
            action="billing.support_pack_purchase_denied",
            description="拒絕領取免費 credit 禮包",
            succeeded=False,
            target_type="support_pack",
            target_id=pack.pk,
            target_repr=f"贊助禮包 #{pack.pk}",
            details={
                "error_code": getattr(exc, "code", "purchase_unavailable"),
                "payment_mode": "free",
                "next_eligible_at": next_eligible_at.isoformat() if next_eligible_at else "",
            },
        )
        return redirect(f"{destination}#pack-{pack.pk}")

    request.user.refresh_from_db(fields=["credits"])
    messages.success(
        request, site_text("plans.purchased", pack=purchase.support_pack_name, n=f"{purchase.credits_granted:,}"),
    )
    set_audit_context(
        request,
        action="billing.support_pack_purchased",
        description="領取免費 credit 禮包",
        target_type="support_pack",
        target_id=pack.pk,
        target_repr=f"贊助禮包 #{pack.pk}",
        details={
            "purchase_id": purchase.pk,
            "credits_added": purchase.credits_granted,
            "balance_after": purchase.balance_after,
            "payment_mode": "free",
        },
    )
    return redirect(f"{destination}#pack-{pack.pk}")
