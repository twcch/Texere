"""構想建議專用脈絡：區分正文事實、作者設定與未發生的章節規劃。"""
import hashlib
import json

from django.db.models import Case, F, Q, TextField, Value, When
from django.db.models.functions import Abs, Concat, Greatest, Length, Substr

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


def idea_story_context(book, resource, scope):
    """總額固定，先保留對象和鄰近正文，再收人物、物件與章節規劃。"""
    budget = _Budget()
    genre = book.genre.name if book.genre else "未分類"
    budget.add("作品", f"《{book.title}》\n分類：{genre}\n簡介：{book.blurb}", 1200)
    budget.add("作者全局設定", _prompt(book, "global_prompt", 3500), 3500)
    if scope == "chapter":
        identity = f"第 {resource.order} 章〈{resource.title}〉；狀態：{resource.get_status_display()}"
        free_field = "prompt"
    elif scope in {"character", "prop"}:
        identity = f"{resource.name}\n一句話簡介：{resource.summary}"
        free_field = "profile"
        if scope == "character":
            identity += f"\n定位：{resource.get_role_display()}\n角色進程 AI 註記：{_clip(resource.ai_notes, 2200)}"
    else:
        identity, free_field = f"全書設定：《{book.title}》", "global_prompt"
    target = identity
    if scope != "global":
        target += "\n" + _prompt(resource, free_field, 5000)
    budget.add("本次要構思的對象與目前已填設定", target, 5000)

    done = book.chapters.filter(status=Chapter.Status.DONE).order_by("-order", "-pk")
    if scope == "chapter":
        previous = _body_excerpts(done.filter(order__lt=resource.order)).first()
        current = _body_excerpts(done.filter(pk=resource.pk)).first()
        following = _body_excerpts(done.filter(order__gt=resource.order).order_by("order", "pk")).first()
        if previous:
            budget.add("已完成正文事實：前章結尾・" + _chapter_label(previous), previous["tail"], 2000)
        if current:
            budget.add("已完成正文事實：本章首尾・" + _chapter_label(current),
                       current["head"] + "\n…（中段略）…\n" + current["tail"], 3100)
        if following:
            budget.add("已完成正文事實：後章開頭・" + _chapter_label(following), following["head"], 1000)
    else:
        if scope in {"character", "prop"} and not (scope == "character" and resource.is_lead) and resource.chapters.exists():
            related = "characters" if scope == "character" else "props"
            done = done.filter(**{related: resource.pk})
        excerpts = list(_body_excerpts(done)[:2])
        for row in reversed(excerpts):
            budget.add("已完成正文事實：相關章節結尾・" + _chapter_label(row), row["tail"], 2000)
    budget.add("參考資料的範圍", "正文僅取相關章節首尾節錄，並非全書全文。未列出的事件不能視為已發生；"
               "角色 AI 註記是輔助記錄，仍以實際正文為準。下方的章節提示是作者規劃，未必已發生。", 240)

    plans = book.chapters.defer("content").order_by("-order", "-pk")
    if scope == "chapter":
        plans = plans.exclude(pk=resource.pk).annotate(distance=Abs(F("order") - resource.order)).order_by("distance", "order", "pk")
    elif scope in {"character", "prop"} and not (scope == "character" and resource.is_lead) and resource.chapters.exists():
        related = "characters" if scope == "character" else "props"
        plans = plans.filter(**{related: resource.pk})
    # 近章優先，避免長篇小說只帶第一章、漏掉當前劇情。
    rows = list(plans.annotate(prompt_excerpt=Substr("prompt", 1, 700)).values("pk", "order", "title", "status", "prompt_excerpt")[:8])
    ids = [row["pk"] for row in rows]
    detail_model = Chapter._meta.get_field("prompt_details").related_model
    detail_map = {pk: [] for pk in ids}
    for detail in detail_model.objects.filter(chapter_id__in=ids).annotate(excerpt=Substr("value", 1, 500)).values("chapter_id", "label", "excerpt"):
        entries = detail_map[detail["chapter_id"]]
        if len(entries) < 4:
            entries.append(f"{detail['label']}：{detail['excerpt']}")
    blocks = []
    for row in rows:
        position = ""
        if scope == "chapter":
            position = "前章規劃" if row["order"] < resource.order else "後章規劃"
        blocks.append(f"{_chapter_label(row)}（{position}；{row['status']}；提示不等於正文事實）\n"
                      + _clip("\n".join(detail_map[row["pk"]]) + "\n" + row["prompt_excerpt"], 950))
    budget.add("相關章節的作者規劃（選取節錄）", "\n\n".join(blocks), 3000)

    characters = book.characters.order_by("role", "sort_order", "pk")
    props = book.props.order_by("sort_order", "pk")
    if scope == "chapter":
        # 空白出場範圍表示全書登場；主角每章都在，沿用生成的出場契約。
        characters = characters.filter(
            Q(role=Character.Role.LEAD) | Q(chapters=resource) | Q(chapters__isnull=True),
        ).distinct()
        props = props.filter(Q(chapters=resource) | Q(chapters__isnull=True)).distinct()
    if scope == "character":
        characters = characters.exclude(pk=resource.pk)
    if scope == "prop":
        props = props.exclude(pk=resource.pk)
    # 只預取有限數量的實體與每列節錄；全部作品規模不影響查詢次數。
    for queryset, heading, limit, field in (
        (characters, "相關角色設定", 3200, "ai_notes"),
        (props, "相關物件設定", 1400, None),
    ):
        excerpts = {"profile_excerpt": Substr("profile", 1, 700)}
        if field:
            excerpts["notes_excerpt"] = Substr(field, 1, 700)
        rows = list(queryset.annotate(**excerpts).values(
            "pk", "name", "summary", "profile_excerpt", *(["notes_excerpt"] if field else []),
        )[:24])
        ids = [row["pk"] for row in rows]
        model = queryset.model._meta.get_field("prompt_details").related_model
        owner_field = "character_id" if field else "prop_id"
        details = model.objects.filter(**{owner_field + "__in": ids}).annotate(
            excerpt=Substr("value", 1, 500),
        ).values(owner_field, "label", "excerpt")
        detail_map = {pk: [] for pk in ids}
        for detail in details:
            entries = detail_map[detail[owner_field]]
            if len(entries) < 4:
                entries.append(f"{detail['label']}：{detail['excerpt']}")
        blocks = []
        for row in rows:
            block = f"{row['name']}：{row['summary']}\n{row['profile_excerpt']}\n" + "\n".join(detail_map[row['pk']])
            if field:
                block += "\n角色進程 AI 註記：" + row["notes_excerpt"]
            blocks.append(_clip(block, 1000))
        budget.add(heading + "（選取節錄）", "\n\n".join(blocks), limit)

    return budget.text()


def idea_story_version(book):
    """前端快取失效提示；費用去重仍以伺服器完整訊息指紋為準。"""
    # 生成中的章節每分鐘更新一次時間來延長佔用，內容沒有變：不看時間，別讓其他分頁剛付費的構想過期。
    # 改看是哪一次生成，以及途中仍可修改的章名與提示。
    text = Concat("generation_token", Value("\n"), "title", Value("\n"), "prompt", output_field=TextField())
    generating = Case(When(status=Chapter.Status.GENERATING, then=text), default=Value(""), output_field=TextField())
    chapters = [
        (pk, in_progress or updated_at, order) for pk, updated_at, order, in_progress
        in book.chapters.order_by("pk").annotate(in_progress=generating).values_list("pk", "updated_at", "order", "in_progress")
    ]
    state = [book.pk, book.updated_at.isoformat(), book.default_model_id, chapters]
    for relation in ("characters", "props"):
        state.append(list(getattr(book, relation).order_by("pk").values_list("pk", "updated_at", "sort_order")))
    return hashlib.sha256(json.dumps(state, default=str, ensure_ascii=False).encode()).hexdigest()
