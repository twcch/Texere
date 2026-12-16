"""作品與章節的共用規則、上限與查詢輔助（頁面與 API 兩邊共用）。"""
from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .age_access import enforce_book_access
from .models import Book, Chapter, Character, LlmModel, PromptPresetField, Prop

# 手動編輯的內文上限：遠大於單章篇幅，只用來擋住異常輸入
MAX_CHAPTER_CONTENT_CHARS = 100_000

# 重新生成時當場追加的一次性指示上限
MAX_EXTRA_PROMPT_CHARS = 2_000

# 簡介上限：顯示於公開書櫃卡片，新增與編輯兩邊用同一個值，免得回頭編輯時被截掉
MAX_BLURB_CHARS = 1_000

# 本章提示上限：儲存與「AI 補完提示」讀取草稿都用這個值
MAX_CHAPTER_PROMPT_CHARS = 8_000

# 全局提示上限
MAX_GLOBAL_PROMPT_CHARS = 8_000

# 角色的詳細設定上限
MAX_CHARACTER_PROFILE_CHARS = 20_000

# 角色的 AI 劇情進程註記上限。這是角色專屬、作者也能直接編輯的長文欄位；
# 自動更新每次只會增補一小段，但儲存上限與角色設定一致，避免長篇連載太早撞頂。
MAX_CHARACTER_AI_NOTES_CHARS = 20_000

# 一本書的角色數上限，純粹擋住異常輸入
MAX_CHARACTERS_PER_BOOK = 60

# 物件的詳細設定上限
MAX_PROP_PROFILE_CHARS = 20_000

# 一本書的物件數上限，同樣只是擋異常輸入
MAX_PROPS_PER_BOOK = 60

# 一個提示詞編輯區的細項列數上限；後台的預設欄位再多也不該超過
MAX_PROMPT_DETAILS = 40

# 單一細項的欄位名與內容上限
MAX_PROMPT_DETAIL_LABEL_CHARS = 40
MAX_PROMPT_DETAIL_VALUE_CHARS = 2_000

# 「AI 補完提示」可整理長篇構想；超過上限須明確回報，不截斷作者指示。
MAX_AI_INSTRUCTION_CHARS = 12_000

# AI 補完沒有固定費用：先照這個字數預扣，跑完再依實際產出的字數多退少補。
# 預扣同時是單次上限——模型寫超過時不加收，餘額不會因單次補完變負。
SUGGEST_ESTIMATE_CHARS = 2_000


def prompt_rows(details, scope, *, presets=None) -> list[dict]:
    """編輯區要顯示的列。

    這些列全是會員自己的資料：欄位名可以改、可以刪、可以加。後台的預設欄位只是**初始值**——
    還沒動過這一區（一列都沒存）時先照後台設定擺一組出來當起手式，動過之後就完全以會員存的為準，
    後台之後再調整也不會回頭改寫已經編過的內容。同頁有多個編輯區時，
    可傳入已載入的 presets，避免每個空白角色或物件各查一次預設欄位。
    """
    rows = [{"label": d.label, "value": d.value} for d in details]
    if rows:
        return rows
    if presets is None:
        presets = PromptPresetField.active_for(scope)
    return [{"label": preset.label, "value": ""} for preset in presets]


def clean_prompt_details(raw) -> list[dict] | None:
    """把前端送來的細項整理成可寫入的形狀；不是陣列就回 None 表示「這次沒要改」。"""
    if not isinstance(raw, list):
        return None
    rows = []
    for item in raw[:MAX_PROMPT_DETAILS]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))[:MAX_PROMPT_DETAIL_LABEL_CHARS].strip()
        value = str(item.get("value", ""))[:MAX_PROMPT_DETAIL_VALUE_CHARS]
        # 只有欄位名、還沒填內容的列也要存：那是會員排好的版面，重整後要原樣回來。
        # 兩邊都空白才是真的沒東西，不必留。
        if not (label or value.strip()):
            continue
        rows.append({"label": label, "value": value})
    return rows


@transaction.atomic
def replace_prompt_details(manager, rows) -> None:
    """整批換掉一個編輯區的細項。

    前端每次送的是完整清單；刪除與新增必須一起提交，任何一列寫入失敗
    都保留原內容。呼叫端可再包外層交易，讓正文、細項與帳務一起提交。
    """
    manager.all().delete()
    manager.bulk_create(
        manager.model(
            **{manager.field.name: manager.instance},
            label=row["label"],
            value=row["value"],
            sort_order=index,
        )
        for index, row in enumerate(rows)
    )


def count_chars(text: str) -> int:
    """計費用的字數：不算空白與換行。

    段落之間的空行是排版，不是作品；算進去等於向作者收排版的錢。
    """
    return sum(1 for ch in text if not ch.isspace())


# 延伸加長時，原文至少要再長多少（1.25 = 至少加四分之一）
EXPAND_GROWTH = 1.25


def expansion_target_chars(default_chars: int, content: str) -> int:
    """延伸加長的目標篇幅：至少是預設單章字數；原文已超過時，至少再加 25%。"""
    import math

    return max(default_chars, math.ceil(count_chars(content) * EXPAND_GROWTH))


def active_models():
    """後台啟用中的模型。所有選單與退路都走這裡，下架的模型不會被偷偷用到。"""
    return LlmModel.objects.filter(is_active=True)


def suggest_model_for(book):
    """AI 補完用的模型：就是作品在「全局設定」選的那顆；停用了才退回任一啟用的模型。"""
    if book.default_model and book.default_model.is_active:
        return book.default_model
    return active_models().first()


def own_book(request, book_id) -> Book:
    """非本人作品一律 404，不洩漏作品是否存在。"""
    book = get_object_or_404(Book.objects.select_related("genre"), pk=book_id, owner=request.user)
    enforce_book_access(book, request.user)
    return book


def own_chapter(request, book_id, chapter_id) -> Chapter:
    """非本人作品的章節一律 404。book_id 也要對得上，不能只憑章節編號。"""
    chapter = get_object_or_404(
        Chapter.objects.select_related("book__genre"),
        pk=chapter_id, book_id=book_id, book__owner=request.user,
    )
    enforce_book_access(chapter.book, request.user)
    return chapter


def own_character(request, book_id, character_id) -> Character:
    """非本人作品的角色一律 404。"""
    character = get_object_or_404(
        Character.objects.select_related("book__genre"),
        pk=character_id, book_id=book_id, book__owner=request.user,
    )
    enforce_book_access(character.book, request.user)
    return character


def own_prop(request, book_id, prop_id) -> Prop:
    """非本人作品的物件一律 404。"""
    prop = get_object_or_404(
        Prop.objects.select_related("book__genre"),
        pk=prop_id, book_id=book_id, book__owner=request.user,
    )
    enforce_book_access(prop.book, request.user)
    return prop


def reset_stale_generating(book):
    """伺服器中斷造成的殭屍「生成中」章節，逾時後還原為生成前的狀態以免卡死。"""
    cutoff = timezone.now() - timedelta(minutes=10)
    stale = dict(status=Chapter.Status.GENERATING, updated_at__lt=cutoff)
    restored = book.chapters.filter(**stale).exclude(prior_status="").update(
        status=F("prior_status"), generation_token="",
    )
    drafted = book.chapters.filter(**stale, prior_status="").update(
        status=Chapter.Status.DRAFT, generation_token="",
    )
    return restored + drafted
