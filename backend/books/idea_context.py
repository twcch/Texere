"""構想建議專用脈絡：區分正文事實、作者設定與未發生的章節規劃。"""
import hashlib
import json

from django.db.models import Case, F, Q, TextField, Value, When
from django.db.models.functions import Abs, Concat, Greatest, Length, Substr
from django.utils.functional import cached_property

from .models import Chapter, Character

IDEA_CONTEXT_LIMIT = 24_000


def _clip(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 7] + "…（節錄）"


class _Budget:
    def __init__(self):
        self.blocks = []
        self.remaining = IDEA_CONTEXT_LIMIT

    def add(self, title, text, limit):
        if not text or self.remaining < len(title) + 30:
            return
        block = f"【{title}】\n{_clip(text, limit)}"
        block = _clip(block, self.remaining - 2)
        self.blocks.append(block)
        self.remaining -= len(block) + 2

    def text(self):
        return "\n\n".join(self.blocks)


def _prompt(resource, free_field, limit):
    # 資料庫先限制每列與列數；大型作品不需要先載入所有正文或設定。
    rows = resource.prompt_details.annotate(excerpt=Substr("value", 1, 1200)).values_list(
        "label", "excerpt",
    )[:40]
    lines = [f"- {label}: {value}" for label, value in rows if value.strip()]
    free = _clip(getattr(resource, free_field, ""), limit)
    return _clip("\n".join(lines) + ("\n\n" + free if free else ""), limit)


def _body_excerpts(query):
    return query.annotate(
        head=Substr("content", 1, 1000),
        tail=Substr("content", Greatest(Length("content") - 1999, Value(1)), 2000),
    ).values("pk", "order", "title", "head", "tail")


def _chapter_label(row):
    return f"第 {row['order']} 章〈{row['title']}〉"


def _detail_excerpts(owner_model, ids) -> dict[int, list[str]]:
    """每個對象最前面幾列提示細項的節錄；一次查回，對象再多也不增加查詢。"""
    relation = owner_model._meta.get_field("prompt_details")
    owner_field = relation.field.attname
    details = relation.related_model.objects.filter(**{owner_field + "__in": ids}).annotate(
        excerpt=Substr("value", 1, 500),
    ).values(owner_field, "label", "excerpt")
    excerpts = {pk: [] for pk in ids}
    for detail in details:
        entries = excerpts[detail[owner_field]]
        if len(entries) < 4:
            entries.append(f"{detail['label']}：{detail['excerpt']}")
    return excerpts


class _Scope:
    """構想的對象決定要帶哪些正文、章節規劃與設定；這裡是「全書設定」的取法。"""

    def __init__(self, book, resource):
        self.book = book
        self.resource = resource

    def target(self) -> str:
        """本次要構思的對象與它目前已填的設定。"""
        return f"全書設定：《{self.book.title}》"

    def related_chapters(self, chapters):
        return chapters

    def add_body_facts(self, budget: _Budget, done) -> None:
        """已完成章節實際寫出來的正文節錄。"""
        for row in reversed(list(_body_excerpts(self.related_chapters(done))[:2])):
            budget.add("已完成正文事實：相關章節結尾・" + _chapter_label(row), row["tail"], 2000)

    def plans(self, chapters):
        return self.related_chapters(chapters)

    def plan_position(self, row) -> str:
        return ""

    def characters(self, characters):
        return characters

    def props(self, props):
        return props


class _ChapterScope(_Scope):
    """為某一章構思：看前後章的正文與規劃，只帶這一章會出場的角色與物件。"""

    def target(self) -> str:
        chapter = self.resource
        identity = f"第 {chapter.order} 章〈{chapter.title}〉；狀態：{chapter.get_status_display()}"
        return identity + "\n" + _prompt(chapter, "prompt", 5000)

    def add_body_facts(self, budget: _Budget, done) -> None:
        chapter = self.resource
        previous = _body_excerpts(done.filter(order__lt=chapter.order)).first()
        current = _body_excerpts(done.filter(pk=chapter.pk)).first()
        following = _body_excerpts(done.filter(order__gt=chapter.order).order_by("order", "pk")).first()
        if previous:
            budget.add("已完成正文事實：前章結尾・" + _chapter_label(previous), previous["tail"], 2000)
        if current:
            budget.add("已完成正文事實：本章首尾・" + _chapter_label(current),
                       current["head"] + "\n…（中段略）…\n" + current["tail"], 3100)
        if following:
            budget.add("已完成正文事實：後章開頭・" + _chapter_label(following), following["head"], 1000)

    def plans(self, chapters):
        chapter = self.resource
        return chapters.exclude(pk=chapter.pk).annotate(
            distance=Abs(F("order") - chapter.order),
        ).order_by("distance", "order", "pk")

    def plan_position(self, row) -> str:
        return "前章規劃" if row["order"] < self.resource.order else "後章規劃"

    def characters(self, characters):
        # 空白出場範圍表示全書登場；主角每章都在，沿用生成的出場契約。
        return characters.filter(
            Q(role=Character.Role.LEAD) | Q(chapters=self.resource) | Q(chapters__isnull=True),
        ).distinct()

    def props(self, props):
        return props.filter(Q(chapters=self.resource) | Q(chapters__isnull=True)).distinct()


class _CastScope(_Scope):
    """為角色或物件構思：有指定出場章節時，正文與規劃只看那些章節。"""

    # 章節上指向這一類設定的關聯名稱。
    relation: str

    def identity(self) -> str:
        return f"{self.resource.name}\n一句話簡介：{self.resource.summary}"

    def target(self) -> str:
        return self.identity() + "\n" + _prompt(self.resource, "profile", 5000)

    @cached_property
    def appears_in_chosen_chapters(self) -> bool:
        return self.resource.chapters.exists()

    def related_chapters(self, chapters):
        if not self.appears_in_chosen_chapters:
            return chapters
        return chapters.filter(**{self.relation: self.resource.pk})


class _CharacterScope(_CastScope):
    relation = "characters"

    def identity(self) -> str:
        character = self.resource
        return (
            super().identity()
            + f"\n定位：{character.get_role_display()}\n角色進程 AI 註記：{_clip(character.ai_notes, 2200)}"
        )

    @cached_property
    def appears_in_chosen_chapters(self) -> bool:
        # 主角每章都在，舊資料即使指定了出場章節也照全書看。
        return not self.resource.is_lead and self.resource.chapters.exists()

    def characters(self, characters):
        return characters.exclude(pk=self.resource.pk)


class _PropScope(_CastScope):
    relation = "props"

    def props(self, props):
        return props.exclude(pk=self.resource.pk)


_SCOPES = {"global": _Scope, "chapter": _ChapterScope, "character": _CharacterScope, "prop": _PropScope}


def _chapter_plans(book, scope: _Scope) -> str:
    """相關章節的作者規劃；近章優先，避免長篇小說只帶第一章、漏掉當前劇情。"""
    plans = scope.plans(book.chapters.defer("content").order_by("-order", "-pk"))
    rows = list(
        plans.annotate(prompt_excerpt=Substr("prompt", 1, 700))
        .values("pk", "order", "title", "status", "prompt_excerpt")[:8]
    )
    details = _detail_excerpts(Chapter, [row["pk"] for row in rows])
    blocks = [
        f"{_chapter_label(row)}（{scope.plan_position(row)}；{row['status']}；提示不等於正文事實）\n"
        + _clip("\n".join(details[row["pk"]]) + "\n" + row["prompt_excerpt"], 950)
        for row in rows
    ]
    return "\n\n".join(blocks)


def _settings(queryset, *, with_notes: bool = False) -> str:
    """角色或物件的設定節錄；只取有限數量與每列節錄，作品規模不影響查詢次數。"""
    excerpts = {"profile_excerpt": Substr("profile", 1, 700)}
    columns = ["pk", "name", "summary", "profile_excerpt"]
    if with_notes:
        excerpts["notes_excerpt"] = Substr("ai_notes", 1, 700)
        columns.append("notes_excerpt")
    rows = list(queryset.annotate(**excerpts).values(*columns)[:24])
    details = _detail_excerpts(queryset.model, [row["pk"] for row in rows])
    blocks = []
    for row in rows:
        block = f"{row['name']}：{row['summary']}\n{row['profile_excerpt']}\n" + "\n".join(details[row["pk"]])
        if with_notes:
            block += "\n角色進程 AI 註記：" + row["notes_excerpt"]
        blocks.append(_clip(block, 1000))
    return "\n\n".join(blocks)


def idea_story_context(book, resource, scope):
    """總額固定，先保留對象和鄰近正文，再收章節規劃、人物與物件。"""
    view = _SCOPES[scope](book, resource)
    budget = _Budget()
    genre = book.genre.name if book.genre else "未分類"
    budget.add("作品", f"《{book.title}》\n分類：{genre}\n簡介：{book.blurb}", 1200)
    budget.add("作者全局設定", _prompt(book, "global_prompt", 3500), 3500)
    budget.add("本次要構思的對象與目前已填設定", view.target(), 5000)
    view.add_body_facts(budget, book.chapters.filter(status=Chapter.Status.DONE).order_by("-order", "-pk"))
    budget.add("參考資料的範圍", "正文僅取相關章節首尾節錄，並非全書全文。未列出的事件不能視為已發生；"
               "角色 AI 註記是輔助記錄，仍以實際正文為準。下方的章節提示是作者規劃，未必已發生。", 240)
    budget.add("相關章節的作者規劃（選取節錄）", _chapter_plans(book, view), 3000)
    characters = view.characters(book.characters.order_by("role", "sort_order", "pk"))
    budget.add("相關角色設定（選取節錄）", _settings(characters, with_notes=True), 3200)
    budget.add("相關物件設定（選取節錄）", _settings(view.props(book.props.order_by("sort_order", "pk"))), 1400)
    return budget.text()


def idea_generation_marker():
    # 生成中的章節每分鐘更新一次時間來延長佔用，內容沒有變：不看時間，別讓其他分頁剛付費的構想過期。
    # 改看是哪一次生成，以及途中仍可修改的章名與提示。
    text = Concat("generation_token", Value("\n"), "title", Value("\n"), "prompt", output_field=TextField())
    return Case(When(status=Chapter.Status.GENERATING, then=text), default=Value(""), output_field=TextField())


def idea_story_version(book, *, chapters=None, characters=None, props=None):
    """前端快取失效提示。工作台沿用已載入的目錄和卡片，依主鍵排序以維持版本一致。"""
    if chapters is None:
        rows = book.chapters.order_by("pk").annotate(in_progress=idea_generation_marker())
        versions = [
            (pk, marker or updated, order)
            for pk, updated, order, marker in rows.values_list("pk", "updated_at", "order", "in_progress")
        ]
    else:
        versions = sorted((c.pk, c.in_progress or c.updated_at, c.order) for c in chapters)
    state = [book.pk, book.updated_at.isoformat(), book.default_model_id, versions]
    for cards, relation in ((characters, book.characters), (props, book.props)):
        if cards is None:
            state.append(list(relation.order_by("pk").values_list("pk", "updated_at", "sort_order")))
        else:
            state.append(sorted((card.pk, card.updated_at, card.sort_order) for card in cards))
    return hashlib.sha256(json.dumps(state, default=str, ensure_ascii=False).encode()).hexdigest()
