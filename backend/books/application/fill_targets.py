"""提示補完的資源策略。

策略只決定提示、可修改欄位及回應文案；扣點、LLM 呼叫與稽核生命週期
統一由 prompt_fill.run_prompt_fill 處理。新增補完種類時不需複製付費流程。
"""
from abc import ABC, abstractmethod
from typing import TypedDict

from audit.models import AiCallLog
from core.texts import site_text

from .. import services
from ..age_access import genre_is_restricted
from ..utils import (
    MAX_CHAPTER_PROMPT_CHARS,
    MAX_CHARACTER_PROFILE_CHARS,
    MAX_GLOBAL_PROMPT_CHARS,
    MAX_PROP_PROFILE_CHARS,
    clean_prompt_details,
    own_book,
    own_chapter,
    own_character,
    own_prop,
    replace_prompt_details,
)


class FillRequest(TypedDict):
    """作者送出補完時畫面上的即時內容。"""

    labels: list[str]
    values: list[str]
    supplement: str
    instruction: str


class PromptFillTarget(ABC):
    """每次請求建立一個策略，保留讀入時的作者命名與資源狀態。"""

    target_type: str
    target_label: str
    supplement_field: str
    max_supplement: int
    purpose: str
    max_tokens = 2048
    include_request_fields = False

    def __init__(self, resource):
        self.resource = resource
        self.book = resource.book

    @property
    def audit_target(self) -> dict:
        return {
            "target_type": self.target_type,
            "target_id": self.resource.pk,
            "target_repr": f"{self.target_label} #{self.resource.pk}",
        }

    @property
    def audit_details(self) -> dict:
        return {"book_id": self.book.pk}

    @property
    def adult(self) -> bool:
        """作品分類為 18 禁時，補完的 system 訊息另外接上 18 禁補充要求。"""
        return genre_is_restricted(self.book.genre)

    @property
    @abstractmethod
    def record_repr(self) -> str:
        """AI 記錄可含作品名稱，活動稽核則使用不含內容的 audit_target。"""

    @abstractmethod
    def messages(self, fill: FillRequest) -> list[dict]:
        """依各資源允許的上下文建立提示。"""

    def refresh_resource(self, request) -> None:
        """模型等待期間不持鎖。套用前重查作者權限、作品分級及最新欄位。"""
        load = {"chapter": own_chapter, "character": own_character, "prop": own_prop}[self.target_type]
        self.resource = load(request, self.book.pk, self.resource.pk)
        self.book = self.resource.book

    def usable_extras(self, extras: dict) -> dict:
        """只將此資源實際接受的命名輸出納入有效性判斷與計費。"""
        return {}

    def apply(self, fields, supplement: str, extras: dict) -> list[dict]:
        rows = clean_prompt_details(fields)
        saved_fields = self.apply_extras(extras)
        if rows or supplement:
            replace_prompt_details(self.resource.prompt_details, rows)
            setattr(self.resource, self.supplement_field, supplement[:self.max_supplement])
            saved_fields.append(self.supplement_field)
        else:
            # 只有補命名時，設定沒有新的產出；回傳原列，讓前端也保留作者原稿。
            rows = [{"label": row.label, "value": row.value} for row in self.resource.prompt_details.all()]
        self.resource.save(update_fields=saved_fields + ["updated_at"])
        return rows

    def apply_extras(self, extras: dict) -> list[str]:
        """extras 已由 usable_extras 在同一筆交易內篩選並截斷，這裡只負責寫入。"""
        for field, value in extras.items():
            setattr(self.resource, field, value)
        return list(extras)

    def record_meta(self, extras: dict) -> dict:
        return {}

    def response_fields(self) -> dict:
        return {"supplement": getattr(self.resource, self.supplement_field)}

    @abstractmethod
    def action(self) -> str:
        """儲存完成後才產生帳務文案，以使用 AI 新補出的名稱。"""

    @abstractmethod
    def note_key(self, fill: FillRequest) -> str:
        """完成訊息的文案 key；呼叫一次至少收 1 點，沒有免費的版本。"""


class BookPromptFill(PromptFillTarget):
    target_type = "book"
    target_label = "作品"
    supplement_field = "global_prompt"
    max_supplement = MAX_GLOBAL_PROMPT_CHARS
    purpose = AiCallLog.Purpose.BOOK_PROMPT_FILL
    max_tokens = 4096
    include_request_fields = True

    def __init__(self, resource):
        self.resource = self.book = resource

    def refresh_resource(self, request) -> None:
        self.resource = self.book = own_book(request, self.book.pk)

    @property
    def audit_details(self) -> dict:
        return {}

    @property
    def record_repr(self) -> str:
        return f"作品 #{self.book.pk}《{self.book.title}》"

    def messages(self, fill: FillRequest) -> list[dict]:
        book = self.book
        return services.prompt_fill_messages(
            subject=f"《{book.title}》的全局設定（貫穿全書）",
            context=[services.book_identity_context(book)],
            blank_task=(
                "作者還沒寫下全局設定。請依書名、分類與簡介，替他構思一份完整的"
                "——世界觀、時代與地點、主線走向、敘事視角、文風節奏、禁則都要具體，"
                "不要只給空泛的形容詞。"
            ),
            adult=self.adult,
            **fill,
        )

    def action(self) -> str:
        return site_text("tx.global_suggest", title=self.book.title)

    def note_key(self, fill: FillRequest) -> str:
        return "studio.global_suggest_note"


class NamedProfileFill(PromptFillTarget):
    """角色與物件共用命名規則與提示骨架；作者已填的名字、摘要不覆寫。

    兩者的提示只差在措辭和帶進去的脈絡，由子類別提供下面這幾段說法。
    """

    supplement_field = "profile"
    untitled_key: str
    # 還沒取名時，請模型一併回傳名字與一句話摘要。
    naming_task: str
    # 設定全空時的任務：連名字都沒有，或只給了名字（帶 {name}）。
    unnamed_task: str
    named_task: str
    # 接在任務後面、兩種情況共用的具體要求。
    requirements: str

    def __init__(self, resource):
        super().__init__(resource)
        self.needs_name = self._unnamed()

    def _unnamed(self) -> bool:
        return self.resource.name.strip() in ("", site_text(self.untitled_key))

    @property
    def record_repr(self) -> str:
        return f"{self.target_label} #{self.resource.pk}「{self.resource.name}」"

    @abstractmethod
    def subject(self) -> str:
        """這張設定卡在提示裡的稱呼。"""

    @abstractmethod
    def context(self) -> list[str]:
        """補完時可以參考的作品脈絡。"""

    def messages(self, fill: FillRequest) -> list[dict]:
        resource = self.resource
        subject = self.subject()
        if resource.summary.strip():
            subject += f"——{resource.summary.strip()}"
        task = self.unnamed_task if self.needs_name else self.named_task.format(name=resource.name)
        return services.prompt_fill_messages(
            subject=subject,
            context=self.context(),
            blank_task=task + self.requirements,
            naming_task=self.naming_task if self.needs_name else "",
            adult=self.adult,
            **fill,
        )

    def usable_extras(self, extras: dict) -> dict:
        usable = {}
        if self._unnamed() and extras.get("name"):
            usable["name"] = extras["name"][:60]
        if not self.resource.summary.strip() and extras.get("summary"):
            usable["summary"] = extras["summary"][:200]
        return usable

    def record_meta(self, extras: dict) -> dict:
        return {"named": bool(extras.get("name"))}

    def response_fields(self) -> dict:
        return {
            **super().response_fields(),
            "name": self.resource.name,
            "summary": self.resource.summary,
        }

    def action(self) -> str:
        return site_text(f"tx.{self.target_type}_suggest", name=self.resource.name)

    def note_key(self, fill: FillRequest) -> str:
        return f"studio.{self.target_type}_suggest_note"


class CharacterPromptFill(NamedProfileFill):
    target_type = "character"
    target_label = "角色"
    max_supplement = MAX_CHARACTER_PROFILE_CHARS
    purpose = AiCallLog.Purpose.CHARACTER_PROMPT_FILL
    untitled_key = "character.untitled"
    naming_task = (
        '這個角色還沒有名字，請在 JSON 最上層加 "name"（貼合設定的姓名）'
        '與 "summary"（一句話講清楚這個人是誰，不超過 30 字）。'
    )
    unnamed_task = (
        "作者連名字都還沒取，這是一張全空的角色卡。請依上述的全書設定、"
        "其他角色與各章劇情，判斷這個故事現在還缺什麼樣的人，"
        "替他構思一個新角色"
    )
    named_task = (
        "作者只給了名字，還沒寫下「{name}」的任何設定。"
        "請依上述的全書設定、其他角色與各章劇情，替他構思一份完整的角色設定"
    )
    requirements = (
        "——這個人在故事裡的定位、與既有人物的關係、說話與行事方式都要對得上，"
        "不要與既有角色重複或撞名。"
    )

    def subject(self) -> str:
        character = self.resource
        return f"角色「{character.name}」（{character.get_role_display()}）的設定"

    def context(self) -> list[str]:
        character, book = self.resource, self.book
        return [
            services.book_basics_context(book),
            services.characters_context(book, exclude=character, target="這個角色"),
            services.chapters_context(book, target="這個角色"),
        ]


class PropPromptFill(NamedProfileFill):
    target_type = "prop"
    target_label = "物件"
    max_supplement = MAX_PROP_PROFILE_CHARS
    purpose = AiCallLog.Purpose.PROP_PROMPT_FILL
    untitled_key = "prop.untitled"
    naming_task = (
        '這個物件還沒有名字，請在 JSON 最上層加 "name"（貼合設定的名稱）'
        '與 "summary"（一句話講清楚這是什麼，不超過 30 字）。'
    )
    unnamed_task = (
        "作者連名字都還沒取，這是一張全空的物件卡。請依書名、分類與簡介，"
        "判斷這個故事裡會有什麼樣的東西，替他構思一個新物件"
    )
    named_task = (
        "作者只給了名字，還沒寫下「{name}」的任何設定。"
        "請依書名、分類與簡介，替他構思一份完整的物件設定"
    )
    requirements = (
        "——這是什麼東西、外觀與材質、來歷、功能或用途、限制或代價都要具體，"
        "不要與既有物件重複或撞名。"
    )

    def subject(self) -> str:
        return f"物件「{self.resource.name}」的設定"

    def context(self) -> list[str]:
        # 物件設定只帶書名、分類、簡介與其他物件；不帶劇情、全局或角色。
        prop, book = self.resource, self.book
        return [
            services.book_identity_context(book),
            services.props_context(book, exclude=prop, target="這個物件"),
        ]


class ChapterPromptFill(PromptFillTarget):
    target_type = "chapter"
    target_label = "章節"
    supplement_field = "prompt"
    max_supplement = MAX_CHAPTER_PROMPT_CHARS
    purpose = AiCallLog.Purpose.CHAPTER_PROMPT_FILL
    include_request_fields = True

    def __init__(self, resource):
        super().__init__(resource)
        self.needs_title = self._untitled()

    def _untitled(self) -> bool:
        return self.resource.title.strip() in ("", site_text("book.untitled"))

    @property
    def record_repr(self) -> str:
        chapter = self.resource
        return f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉"

    def messages(self, fill: FillRequest) -> list[dict]:
        chapter, book = self.resource, self.book
        naming_task = (
            '這一章還沒有章名，請在 JSON 最上層加一個 "title"，'
            "給一個貼合本章劇情的章名（不超過 20 字，不要加引號）。"
            if self.needs_title else ""
        )
        return services.prompt_fill_messages(
            subject=f"{chapter.prompt_no}〈{chapter.title}〉的本章提示",
            context=[
                services.book_basics_context(book),
                services.characters_context(book, target="這一章"),
                services.props_context(book, chapter=chapter, target="這一章"),
                services.chapters_context(book, exclude=chapter, target="這一章"),
            ],
            blank_task=(
                f"作者還沒為{chapter.prompt_no}寫任何東西。請依上述的角色設定與"
                "其他章節的劇情，判斷故事現在該往哪裡走，替這一章構思出新的一段劇情"
                "——接得上前面的章節、又能把主線推進一步。"
                "場景、出場人物、衝突與轉折、這一章收在哪裡都要具體，"
                "不要重複前面章節已經演過的內容。"
            ),
            naming_task=naming_task,
            adult=self.adult,
            **fill,
        )

    def usable_extras(self, extras: dict) -> dict:
        if self._untitled() and extras.get("title"):
            return {"title": extras["title"][:100]}
        return {}

    def record_meta(self, extras: dict) -> dict:
        return {"titled": bool(extras.get("title"))}

    def response_fields(self) -> dict:
        return {**super().response_fields(), "title": self.resource.title}

    def action(self) -> str:
        return site_text("tx.suggest", no=self.resource.display_no)

    def note_key(self, fill: FillRequest) -> str:
        return "studio.expand_note" if fill["instruction"].strip() else "studio.suggest_note"
