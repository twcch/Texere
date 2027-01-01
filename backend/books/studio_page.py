"""工作台頁面的資料：進門時的收拾工作，以及模板與 studio.js 要用的東西。

頁面載入之後的互動全走 API、不再重新載入，所以前端要用的網址、長度上限與文案
在這裡一次組成 studio_cfg 交出去。文案表很長，另外放在 studio_texts。
"""
from functools import partial

from django.db.models import prefetch_related_objects
from django.http import Http404
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.functional import cached_property

from audit.models import ActivityLog
from audit.services import log_event
from core.models import SiteConfiguration
from core.task_return import issue_return_task, resolve_return_task, task_url
from core.texts import format_site_text, request_site_texts, site_text

from .application.character_notes import CHARACTER_AI_NOTES_ESTIMATE_CHARS
from .application.prompt_ideas import IDEA_ESTIMATE_CHARS, recover_stale_idea_batches
from .assignments import cards_with_assignments
from .chapter_publication import unpublished_changes_annotation
from .field_versions import field_versions
from .generation_tasks import generation_speeds
from .idea_context import idea_generation_marker, idea_story_version
from .journeys import TABS
from .models import Chapter, Genre, PromptPresetField
from .recaps import RECAP_ESTIMATE_CHARS, recap_estimate_for
from .revisions import content_version
from .samples import style_sample_stats
from .services import chapter_characters
from .studio_texts import composer_texts, idea_texts, ui_texts
from .utils import (
    EXPAND_GROWTH,
    MAX_AI_INSTRUCTION_CHARS,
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
    prompt_rows,
    reset_stale_generating,
)

# 與伺服器截斷位置相同的上限；前端超過時保留原文、不送出。
_FIELD_LIMITS = {
    "content": MAX_CHAPTER_CONTENT_CHARS,
    "chapterPrompt": MAX_CHAPTER_PROMPT_CHARS,
    "globalPrompt": MAX_GLOBAL_PROMPT_CHARS,
    "characterProfile": MAX_CHARACTER_PROFILE_CHARS,
    "propProfile": MAX_PROP_PROFILE_CHARS,
    "aiNotes": MAX_CHARACTER_AI_NOTES_CHARS,
    "regen": MAX_EXTRA_PROMPT_CHARS,
}
_DETAIL_LIMITS = {
    "rows": MAX_PROMPT_DETAILS,
    "label": MAX_PROMPT_DETAIL_LABEL_CHARS,
    "value": MAX_PROMPT_DETAIL_VALUE_CHARS,
}


def open_workspace(request, book, chapter_id):
    """作者進工作台時的收拾工作，回傳章節清單和目前章節。

    退回中斷的 AI 構想預扣、還原伺服器中斷造成的殭屍「生成中」章節；整本沒有章節時
    補一章空白的第一章（作者把唯一的一章刪掉之後就會走到這裡）。
    """
    recover_stale_idea_batches(request.user)
    _restore_stale_generations(request, book)
    # 目錄在資料庫比對草稿與發布版，只有實際開啟的章節另外讀取正文與提示。
    fields = (
        "book_id", "order", "title", "volume", "status", "word_count", "updated_at",
        "published_at", "scheduled_publish_at",
    )
    rows = book.chapters.annotate(
        has_unpublished_changes=unpublished_changes_annotation(), in_progress=idea_generation_marker(),
    )
    chapters = list(rows.only(*fields)) or [ensure_first_chapter(request, book)]
    index = next((i for i, row in enumerate(chapters) if row.pk == chapter_id), None)
    if index is None:
        raise Http404
    # 章名、狀態、生成模型及正文從同一次讀取取得，避免跨分頁更新後混用兩個版本。
    current = get_object_or_404(
        rows.select_related("model_used").only(*fields, "prompt", "content", "model_used__name"), pk=chapter_id,
    )
    chapters[index] = current
    return chapters, current


def _restore_stale_generations(request, book):
    restored = reset_stale_generating(book)
    if not restored:
        return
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
        details={"chapter_count": restored},
    )


def ensure_first_chapter(request, book):
    """空書補建第一章，兩個分頁同時進入時共用同一章與一筆建立紀錄。"""
    first, created = Chapter.objects.get_or_create(
        book=book, order=1, defaults={"title": site_text("book.untitled")},
    )
    if not created:
        return first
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
    return first


class StudioPage:
    """作者開著某一章時，工作台頁面要準備的資料。

    模板的 context 與交給 studio.js 的設定有不少共用的來源（選用的模型、角色、
    起手欄位…）；各自只查一次，掛在這裡讓兩邊取用。這裡只讀不寫，收拾工作見 open_workspace。
    """

    def __init__(self, request, book, chapters, chapter):
        self.request = request
        self.user = request.user
        self.book = book
        self.chapters = chapters
        self.chapter = chapter
        self.site = SiteConfiguration.get()
        self.text = partial(format_site_text, request_site_texts(request))
        # 目錄、跳章選單、設定卡和前端設定共用章次及網址。
        for row in chapters:
            row.studio_no = row.format_number(self.text)
            row.studio_url = reverse("books:studio_chapter", args=[book.pk, row.pk])
            row.pick_label = f"{row.studio_no}〈{row.title}〉"

    @cached_property
    def models(self):
        return list(active_models())

    @cached_property
    def selected_model(self):
        """作品選的模型還啟用就用它，被停用了退回第一顆啟用中的；一顆都沒有就是 None。"""
        for model in self.models:
            if model.pk == self.book.default_model_id:
                return model
        return self.models[0] if self.models else None

    @cached_property
    def character_presets(self):
        return PromptPresetField.active_for(PromptPresetField.Scope.CHARACTER)

    @cached_property
    def prop_presets(self):
        return PromptPresetField.active_for(PromptPresetField.Scope.PROP)

    @cached_property
    def characters(self):
        return _editor_cards(
            self.book.characters, PromptPresetField.Scope.CHARACTER, self.character_presets,
        )

    @cached_property
    def props(self):
        return _editor_cards(self.book.props, PromptPresetField.Scope.PROP, self.prop_presets)

    @cached_property
    def has_chapter_characters(self):
        """這一章生成時會不會帶入角色設定；會的話，生成後還有一筆更新角色 AI 註記的費用。"""
        return bool(chapter_characters(self.book, self.chapter, self.characters))

    def context(self) -> dict:
        """studio.html 的 context。"""
        book, chapter = self.book, self.chapter
        # 畫面、補完按鈕與版本比對必須使用同一份細項，避免重查時讀到另一分頁的更新。
        prefetch_related_objects([book], "prompt_details")
        prefetch_related_objects([chapter], "prompt_details")
        return {
            "book": book,
            "chapters": self.chapters,
            "chapter": chapter,
            "genres": self._selectable_genres(),
            "models": self.models,
            "selected_model": self.selected_model,
            "config": {"default_chapter_chars": self.site.default_chapter_chars},
            **self._estimates(),
            # 三個提示詞編輯區各自的細項：後台設定的預設欄位 + 會員自己加的
            "global_rows": prompt_rows(book.prompt_details.all(), PromptPresetField.Scope.GLOBAL),
            "chapter_rows": prompt_rows(
                chapter.prompt_details.all(), PromptPresetField.Scope.CHAPTER,
            ),
            "characters": self.characters,
            "lead": next((c for c in self.characters if c.is_lead), None),
            "mains": [c for c in self.characters if not c.is_lead],
            "props": self.props,
            "sample_stats": style_sample_stats(book),
            **self._button_labels(),
            "ai_instruction_limit": MAX_AI_INSTRUCTION_CHARS,
            "active_tab": self._active_tab(),
            "active_view": self._active_view(),
            "studio_cfg": self.client_config(),
        }

    def client_config(self) -> dict:
        """交給 studio.js 的啟動設定（模板裡的 studio_cfg）。"""
        book, chapter = self.book, self.chapter
        scheduled_at = chapter.scheduled_publish_at
        return {
            "csrf": get_token(self.request),
            "workspaceVisitUrl": reverse("api:workspace_visit", args=[book.pk]),
            "userId": self.user.pk,
            "bookId": book.pk,
            "bookTitle": book.title,
            "chapterDisplayNo": chapter.studio_no,
            "siteName": self.site.site_name,
            "chapterId": chapter.pk,
            "chapterStatus": chapter.status,
            "contentVersion": content_version(chapter),
            "fieldVersions": {
                "book": field_versions(book),
                "chapter": field_versions(chapter),
                "character": {str(card.pk): field_versions(card) for card in self.characters},
                "prop": {str(card.pk): field_versions(card) for card in self.props},
            },
            **self._top_up_return(),
            "chapterWords": chapter.word_count,
            "chapterModel": chapter.model_used.name if chapter.model_used else "",
            "chapterPublished": bool(chapter.published_at),
            "chapterUnpublishedChanges": bool(chapter.has_unpublished_changes),
            "chapterScheduledAt": scheduled_at.isoformat() if scheduled_at else "",
            "limits": _FIELD_LIMITS,
            "chapters": [
                {
                    "id": c.pk,
                    "status": c.status,
                    "url": c.studio_url,
                }
                for c in self.chapters
            ],
            "urls": _api_urls(book, chapter),
            "defaultChars": self.site.default_chapter_chars,
            "generationSpeeds": generation_speeds(self.user, self.models),
            "hasChapterCharacters": self.has_chapter_characters,
            "characterAiNotesEstimateChars": CHARACTER_AI_NOTES_ESTIMATE_CHARS,
            "autoRecap": book.auto_recap,
            "recapEstimateChars": RECAP_ESTIMATE_CHARS,
            "expandGrowth": EXPAND_GROWTH,
            "aiInstructionLimit": MAX_AI_INSTRUCTION_CHARS,
            "ideaEstimateChars": IDEA_ESTIMATE_CHARS,
            "ideaStoryVersion": idea_story_version(
                book, chapters=self.chapters, characters=self.characters, props=self.props,
            ),
            "ideaTexts": idea_texts(self.text),
            "aiComposerTexts": composer_texts(self.text),
            "characterPresetLabels": [preset.label for preset in self.character_presets],
            "propPresetLabels": [preset.label for preset in self.prop_presets],
            "detailLimits": _DETAIL_LIMITS,
            "texts": ui_texts(self.text),
        }

    def _top_up_return(self) -> dict:
        """credit 不足時先去買禮包、之後再回到這一章要用的東西。"""
        book, chapter = self.book, self.chapter
        token = issue_return_task(self.user, kind="studio", book_id=book.pk, chapter_id=chapter.pk)
        returned = resolve_return_task(self.user, self.request.GET.get("return_task", ""))
        return {
            "taskReturnToken": token,
            "taskPacksUrl": task_url("books:support_packs", token),
            # 剛補完 credit 回到同一章時，前端會接著做被打斷的那件事。
            "returnedTask": bool(
                returned and returned.kind == "studio"
                and returned.book_id == book.pk and returned.chapter_id == chapter.pk
            ),
            "taskReturnSaveFailed": self.text("task_return.save_failed"),
        }

    def _selectable_genres(self):
        genres = list(Genre.objects.for_age(self.user).filter(is_active=True))
        if self.book.genre and self.book.genre not in genres:
            genres.append(self.book.genre)   # 分類後來被停用時，不能因為進來看一眼就被清掉
        return genres

    def _estimates(self) -> dict:
        """生成一章預估要扣的 credit，分項列出讓頁面各自說明；沒有可用的模型就全是 0。"""
        model = self.selected_model
        body = model.estimate_cost(self.site.default_chapter_chars) if model else 0
        notes = (
            model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS)
            if model and self.has_chapter_characters else 0
        )
        recap = recap_estimate_for(model) if model and self.book.auto_recap else 0
        return {
            "body_estimate": body,
            "notes_estimate": notes,
            "recap_estimate": recap,
            "estimate": body + notes + recap,
            "idea_estimate": model.estimate_cost(IDEA_ESTIMATE_CHARS) if model else 0,
        }

    def _button_labels(self) -> dict:
        """各個 AI 補完入口按鈕上的字。補完沒有固定費用（依實際產出的字數計），按鈕上不掛數字。"""
        site_text = self.text
        return {
            # 提示欄空的是「擬」、已經有字是「補完」，由載入頁面時的本章提示決定。
            "suggest_label": (
                site_text("studio.expand_btn_free") if self.chapter.prompt_text()
                else site_text("studio.suggest_btn_free")
            ),
            "global_suggest_label": site_text("studio.global_suggest_btn_free"),
            "character_suggest_label": site_text("studio.character_suggest_btn_free"),
            "prop_suggest_label": site_text("studio.prop_suggest_btn_free"),
            "ai_fill_label": site_text("dialog.ai_fill_confirm_free"),
        }

    def _active_tab(self) -> str:
        # 子選單：預設停在「內文撰寫」，?tab=settings 直接開在「全局設定」
        tab = self.request.GET.get("tab")
        return tab if tab in TABS else "write"

    def _active_view(self) -> str:
        # 內文撰寫的兩個視圖：還沒生成的章節先停在提示詞，寫完了就直接看內文；
        # ?view= 記住作者上次的選擇
        requested = self.request.GET.get("view")
        if requested in ("prompt", "content"):
            return requested
        return "content" if self.chapter.content.strip() else "prompt"


def _editor_cards(parts, scope, presets):
    """角色或物件的編輯卡片，細項列與出場章節先整理好。

    預設欄位由呼叫端查一次傳進來，不讓每張空白卡片各查一次。
    """
    cards = cards_with_assignments(parts)
    for card in cards:
        # 模板只能走屬性，掛在物件上比另外傳一個以 pk 為鍵的字典好取用
        card.detail_rows = prompt_rows(card.prompt_details.all(), scope, presets=presets)
    return cards


def _api_urls(book, chapter) -> dict:
    """studio.js 會呼叫的端點。帶 {id} 的是樣板，由前端填入角色、物件或版本的編號。"""
    of_book, of_chapter = [book.pk], [book.pk, chapter.pk]
    return {
        "book": reverse("api:book", args=of_book),
        "duplicate_book": reverse("api:book_duplicate", args=of_book),
        "chapters": reverse("api:chapters", args=of_book),
        "chapterOrder": reverse("api:chapter_order", args=of_book),
        "chapterVolumes": reverse("api:chapter_volumes", args=of_book),
        "characterOrder": reverse("api:character_order", args=of_book),
        "chapter": reverse("api:chapter", args=of_chapter),
        "promptSuggestions": reverse("api:prompt_suggestions", args=of_chapter),
        "generations": reverse("api:generations", args=of_chapter),
        "sync": reverse("api:chapter_sync", args=of_chapter),
        "revisions": reverse("api:chapter_revisions", args=of_chapter),
        "publication": reverse("api:chapter_publication", args=of_chapter),
        "settingHistory": reverse("books:setting_history", args=of_book),
        "revision": _url_template("api:chapter_revision", *of_chapter, under="revisions"),
        "restoreRevision": _url_template(
            "api:chapter_revision_restore", *of_chapter, under="revisions",
        ),
        "bookPromptSuggestions": reverse("api:book_prompt_suggestions", args=of_book),
        "promptIdeas": reverse("api:prompt_ideas", args=of_book),
        "bookContent": reverse("api:book_content", args=of_book),
        "characters": reverse("api:characters", args=of_book),
        "character": _url_template("api:character", book.pk, under="characters"),
        "characterProfileSuggestions": _url_template(
            "api:character_profile_suggestions", book.pk, under="characters",
        ),
        "propOrder": reverse("api:prop_order", args=of_book),
        "props": reverse("api:props", args=of_book),
        "prop": _url_template("api:prop", book.pk, under="props"),
        "propProfileSuggestions": _url_template(
            "api:prop_profile_suggestions", book.pk, under="props",
        ),
    }


def _url_template(name, *args, under) -> str:
    """最後一個參數是編號的端點：先用 0 反解，再把 under 那一段底下的 0 換成 {id}。

    指名是哪一段，才不會換到剛好以 0 結尾的書號或章節編號。
    """
    return reverse(name, args=[*args, 0]).replace(f"/{under}/0/", f"/{under}/{{id}}/")
