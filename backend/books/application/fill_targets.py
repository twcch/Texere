"""提示補完的資源策略。

策略只決定提示、可修改欄位及回應文案；扣點、LLM 呼叫與稽核生命週期
統一由 prompt_fill.run_prompt_fill 處理。新增補完種類時不需複製付費流程。
"""
from abc import ABC, abstractmethod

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
    replace_prompt_details,
)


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
    def messages(self, fill: dict) -> list[dict]:
        """依各資源允許的上下文建立提示。"""

    def lock_resource(self) -> None:
        """模型等待期間不持鎖；套用前讀取最新欄位，保留作者剛補上的命名。"""
        self.resource = type(self.resource).objects.select_for_update().get(pk=self.resource.pk)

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
        return []

    def record_meta(self, extras: dict) -> dict:
        return {}

    def response_fields(self) -> dict:
        return {"supplement": getattr(self.resource, self.supplement_field)}

    @abstractmethod
    def action(self) -> str:
        """儲存完成後才產生帳務文案，以使用 AI 新補出的名稱。"""

    @abstractmethod
    def note_key(self, fill: dict) -> str:
        """回傳付費文案 key；免費版本由共用流程追加 _free。"""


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

    def lock_resource(self) -> None:
        super().lock_resource()
        self.book = self.resource

    @property
    def audit_details(self) -> dict:
        return {}

    @property
    def record_repr(self) -> str:
        return f"作品 #{self.book.pk}《{self.book.title}》"

    def messages(self, fill: dict) -> list[dict]:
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

    def note_key(self, fill: dict) -> str:
        return "studio.global_suggest_note"


class NamedProfileFill(PromptFillTarget):
    """角色與物件共用命名規則；作者已填的名字、摘要不覆寫。"""

    supplement_field = "profile"
    untitled_key: str

    def __init__(self, resource):
        super().__init__(resource)
        self.needs_name = resource.name.strip() in ("", site_text(self.untitled_key))

    @property
    def record_repr(self) -> str:
        return f"{self.target_label} #{self.resource.pk}「{self.resource.name}」"

    def usable_extras(self, extras: dict) -> dict:
        usable = {}
        if self.resource.name.strip() in ("", site_text(self.untitled_key)) and extras.get("name"):
            usable["name"] = extras["name"][:60]
        if not self.resource.summary.strip() and extras.get("summary"):
            usable["summary"] = extras["summary"][:200]
        return usable

    def apply_extras(self, extras: dict) -> list[str]:
        saved_fields = []
        if self.resource.name.strip() in ("", site_text(self.untitled_key)) and extras.get("name"):
            self.resource.name = extras["name"][:60]
            saved_fields.append("name")
        if not self.resource.summary.strip() and extras.get("summary"):
            self.resource.summary = extras["summary"][:200]
            saved_fields.insert(0, "summary")
        return saved_fields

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

    def note_key(self, fill: dict) -> str:
        return f"studio.{self.target_type}_suggest_note"


class CharacterPromptFill(NamedProfileFill):
    target_type = "character"
    target_label = "角色"
    max_supplement = MAX_CHARACTER_PROFILE_CHARS
    purpose = AiCallLog.Purpose.CHARACTER_PROMPT_FILL
    untitled_key = "character.untitled"

    def messages(self, fill: dict) -> list[dict]:
        character, book = self.resource, self.book
        subject = f"角色「{character.name}」（{character.get_role_display()}）的設定"
        if character.summary.strip():
            subject += f"——{character.summary.strip()}"
        naming_task = (
            '這個角色還沒有名字，請在 JSON 最上層加 "name"（貼合設定的姓名）'
            '與 "summary"（一句話講清楚這個人是誰，不超過 30 字）。'
            if self.needs_name else ""
        )
        return services.prompt_fill_messages(
            subject=subject,
            context=[
                services.book_basics_context(book),
                services.characters_context(book, exclude=character, target="這個角色"),
                services.chapters_context(book, target="這個角色"),
            ],
            blank_task=(
                (
                    "作者連名字都還沒取，這是一張全空的角色卡。請依上述的全書設定、"
                    "其他角色與各章劇情，判斷這個故事現在還缺什麼樣的人，"
                    "替他構思一個新角色"
                ) if self.needs_name else (
                    f"作者只給了名字，還沒寫下「{character.name}」的任何設定。"
                    "請依上述的全書設定、其他角色與各章劇情，替他構思一份完整的角色設定"
                )
            ) + (
                "——這個人在故事裡的定位、與既有人物的關係、說話與行事方式都要對得上，"
                "不要與既有角色重複或撞名。"
            ),
            naming_task=naming_task,
            adult=self.adult,
            **fill,
        )


class PropPromptFill(NamedProfileFill):
    target_type = "prop"
    target_label = "物件"
    max_supplement = MAX_PROP_PROFILE_CHARS
    purpose = AiCallLog.Purpose.PROP_PROMPT_FILL
    untitled_key = "prop.untitled"

    def messages(self, fill: dict) -> list[dict]:
        # 物件設定只帶書名、分類、簡介與其他物件；不帶劇情、全局或角色。
        prop, book = self.resource, self.book
        subject = f"物件「{prop.name}」的設定"
        if prop.summary.strip():
            subject += f"——{prop.summary.strip()}"
        naming_task = (
            '這個物件還沒有名字，請在 JSON 最上層加 "name"（貼合設定的名稱）'
            '與 "summary"（一句話講清楚這是什麼，不超過 30 字）。'
            if self.needs_name else ""
        )
        return services.prompt_fill_messages(
            subject=subject,
            context=[
                services.book_identity_context(book),
                services.props_context(book, exclude=prop, target="這個物件"),
            ],
            blank_task=(
                (
                    "作者連名字都還沒取，這是一張全空的物件卡。請依書名、分類與簡介，"
                    "判斷這個故事裡會有什麼樣的東西，替他構思一個新物件"
                ) if self.needs_name else (
                    f"作者只給了名字，還沒寫下「{prop.name}」的任何設定。"
                    "請依書名、分類與簡介，替他構思一份完整的物件設定"
                )
            ) + (
                "——這是什麼東西、外觀與材質、來歷、功能或用途、限制或代價都要具體，"
                "不要與既有物件重複或撞名。"
            ),
            naming_task=naming_task,
            adult=self.adult,
            **fill,
        )


class ChapterPromptFill(PromptFillTarget):
    target_type = "chapter"
    target_label = "章節"
    supplement_field = "prompt"
    max_supplement = MAX_CHAPTER_PROMPT_CHARS
    purpose = AiCallLog.Purpose.CHAPTER_PROMPT_FILL
    include_request_fields = True

    def __init__(self, resource):
        super().__init__(resource)
        self.needs_title = resource.title.strip() in ("", site_text("book.untitled"))

    @property
    def record_repr(self) -> str:
        chapter = self.resource
        return f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉"

    def messages(self, fill: dict) -> list[dict]:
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
        if self.resource.title.strip() in ("", site_text("book.untitled")) and extras.get("title"):
            return {"title": extras["title"][:100]}
        return {}

    def apply_extras(self, extras: dict) -> list[str]:
        if self.resource.title.strip() in ("", site_text("book.untitled")) and extras.get("title"):
            self.resource.title = extras["title"][:100]
            return ["title"]
        return []

    def record_meta(self, extras: dict) -> dict:
        return {"titled": bool(extras.get("title"))}

    def response_fields(self) -> dict:
        return {**super().response_fields(), "title": self.resource.title}

    def action(self) -> str:
        return site_text("tx.suggest", no=self.resource.display_no)

    def note_key(self, fill: dict) -> str:
        return "studio.expand_note" if fill["instruction"].strip() else "studio.suggest_note"
