"""作品脈絡查詢與長度預算；不發送 HTTP，也不解析模型回應。"""
import re

from django.db.models import Exists, OuterRef, Q

from ..age_access import genre_is_restricted
from ..models import Chapter, Character, Prop

# 章節生成只帶實際登場的人物與物件，兩種設定各有一份總長度上限。
# 前一章結尾節錄：一般作品 1,500 字；18 禁場面常跨章，帶到 4,000 字。
PREVIOUS_CHAPTER_TAIL_CHARS = 1_500
ADULT_PREVIOUS_CHAPTER_TAIL_CHARS = 4_000
CHARACTER_CONTEXT_LIMIT = 12_000
CHARACTER_HEADING = "主要角色設定（登場人物的身分、性格與說話方式須與此一致）"
PROP_CONTEXT_LIMIT = 12_000
PROP_HEADING = "登場物件設定（這一章出現的物件，樣貌、用途與限制須與此一致）"

# AI 補完參考資料只帶設定，單筆與整份各設上限。
REFERENCE_CONTEXT_LIMIT = 8_000
REFERENCE_ENTRY_LIMIT = 1_200
GLOBAL_PROMPT_EXCERPT = 2_400

# AI 對話共用同一份作品脈絡額度，避免各章和角色分別超量。
BOOK_CHAT_LIMIT = 20_000
BOOK_CHAT_ENTRY_LIMIT = 3_000


# 角色 AI 註記的條目標頭，格式見 books.application.character_notes：「【第三章〈標題〉】」獨占一行。
_AI_NOTE_HEADER = re.compile(r"^【(第[^〈】\n]+章)〈[^\n]*〉】[ \t]*$", re.MULTILINE)


def note_entries(ai_notes):
    """沿用角色進程的章節標頭切分時間軸。"""
    headers = list(_AI_NOTE_HEADER.finditer(ai_notes))
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(ai_notes)
        yield header.group(1), ai_notes[header.end():end].strip()


def notes_before_chapter(ai_notes: str, chapter_orders: dict, current_order: int) -> str:
    """只留下本章以前各章的 AI 註記條目。

    重生前面的章節時，不能讓模型看到後面章節才發生的事。條目以標頭的章號
    （``prompt_no``）對到本書章節的 ``order``，去掉 ``order`` 不小於目前章節的條目；
    第一個標頭之前的手寫文字、對不到任何章節的標頭一律保留——那可能是作者自己寫的。
    沒有任何條目被去掉時原樣回傳。
    """
    text = ai_notes or ""
    headers = list(_AI_NOTE_HEADER.finditer(text))
    if not headers:
        return text
    kept = [text[: headers[0].start()]]
    dropped = False
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        order = chapter_orders.get(header.group(1))
        if order is not None and order >= current_order:
            dropped = True
            continue
        kept.append(text[header.start():end])
    if not dropped:
        return text
    return "\n\n".join(part.strip() for part in kept if part.strip())


def _chapter_characters(book, chapter, smart):
    """只載入本章角色。主角必定在場，未指定章節者適用全書。"""
    links = Character.chapters.through.objects.filter(character_id=OuterRef("pk"))
    assigned = Exists(links.filter(chapter_id=chapter.pk))
    cast = book.characters.filter(Q(role=Character.Role.LEAD) | ~Exists(links) | assigned)
    if smart:
        # 智慧脈絡需要區分作者指定出場與全書適用的角色。
        cast = cast.annotate(assigned_here=assigned)
    return cast.prefetch_related("prompt_details")


def _chapter_props(props, chapter):
    """物件未指定章節或指定本章才載入，避免把全書出場紀錄轉成 Chapter 物件。"""
    links = Prop.chapters.through.objects.filter(prop_id=OuterRef("pk"))
    return props.filter(~Exists(links) | Exists(links.filter(chapter_id=chapter.pk)))


def _chapter_orders(book) -> dict:
    """本書各章的 ``prompt_no`` → ``order``，供 AI 註記條目對章。"""
    return {c.prompt_no: c.order for c in book.chapters.only("book", "order")}


def generation_character_blocks(book, chapter, characters=None) -> list[tuple]:
    """（角色, 送進章節生成提示的那段設定）；順序與長度上限都和提示本身一致。

    設定裡的 AI 註記只帶本章以前的條目，長度也照過濾後實際送出的內容計算。
    ``characters`` 可傳入已預載細項與出場章節的全部角色（工作台本來就要列出來），不必再查一次。
    """
    smart = getattr(book, "smart_context", False)
    if characters is None:
        characters = _chapter_characters(book, chapter, smart)
    elif not smart:
        characters = (person for person in characters if person.appears_in(chapter))
    orders = None
    pairs, used = [], 0
    # 主角在前；sorted 是穩定排序，其他角色維持作者排的順序。
    if smart:
        from ..story_memory import relevant_cast

        characters = relevant_cast(characters, chapter)
    for character in sorted(characters, key=lambda item: not item.is_lead):
        notes = character.ai_notes
        if notes.strip():
            if orders is None:
                orders = _chapter_orders(book)
            notes = notes_before_chapter(notes, orders, chapter.order)
        block = character.as_prompt(ai_notes=notes)
        if used + len(block) > CHARACTER_CONTEXT_LIMIT:
            if smart:
                continue
            if character.is_lead:
                continue   # 主角放不下時，其他角色仍各自照上限收
            break
        pairs.append((character, block))
        used += len(block)
    return pairs


def chapter_characters(book, chapter, characters=None) -> list:
    """回傳本章生成提示實際帶入的角色，順序與長度上限都和提示本身一致。

    主角在前、其他主要角色在後；未被這一章選中的角色不帶。角色設定總長度
    超過 ``CHARACTER_CONTEXT_LIMIT`` 時，回傳值也會和 ``_character_section`` 一樣
    停在實際能放進提示的範圍，讓生成後的 AI 註記只處理模型真正看過的角色。
    """
    return [character for character, _ in generation_character_blocks(book, chapter, characters)]


def _character_section(book, chapter, pairs=None) -> str:
    """作品的角色設定：主角排在前面，接著這一章有出場的其他主要角色。"""
    if pairs is None:
        pairs = generation_character_blocks(book, chapter)
    blocks = [block for _, block in pairs]
    if not blocks:
        return ""
    return CHARACTER_HEADING + "：\n" + "\n\n".join(blocks)


def _prop_section(book, chapter, sources=None) -> str:
    """這一章有出場的物件設定；沒勾選出場章節的物件視為全書都在。"""
    blocks, used = [], 0
    for prop in _chapter_props(book.props, chapter).prefetch_related("prompt_details"):
        block = prop.as_prompt()
        if used + len(block) > PROP_CONTEXT_LIMIT:
            break
        blocks.append(block)
        if sources is not None:
            sources.setdefault("props", []).append(prop.name)
        used += len(block)
    if not blocks:
        return ""
    return PROP_HEADING + "：\n" + "\n\n".join(blocks)


def book_context(book, chapter, character_blocks=None, *, sources=None) -> str:
    """章節生成的脈絡：全局設定、**本章有出場的**角色與物件、已完成章節。

    AI 補完走的是另一套（book_basics_context 等），那裡要看得到全部角色與各章劇情，
    這裡則刻意只帶這一章該登場的人與該出現的東西。
    """
    lines = [book_identity_context(book)]
    global_prompt = book.prompt_text()
    if global_prompt:
        lines.append(f"本書全局設定（貫穿全書，務必遵守）：\n{global_prompt}")
    roster = _character_section(book, chapter, character_blocks)   # 角色設定緊接在全局提示之後
    if roster:
        lines.append(roster)
    props = _prop_section(book, chapter, sources)
    if props:
        lines.append(props)
    smart = getattr(book, "smart_context", False)
    if smart:
        from ..story_memory import active_memory

        memory = active_memory(book, chapter, sources)
        if memory:
            lines.append(memory)
    previous = list(
        book.chapters.filter(order__lt=chapter.order, status="done")
        .only("book", "order", "title")
        .order_by("-order")[:12 if smart else None]
    )
    previous.reverse()
    if previous:
        lines.append("已完成章節：" + "、".join(f"{c.prompt_no}〈{c.title}〉" for c in previous))
        # 前情摘要：有產生摘要的章節才有；沒有就只剩下面的結尾節錄。
        from ..recaps import recap_context  # recaps 經 services 間接依賴本模組，延後匯入避免循環

        recap = recap_context(book, chapter, sources=sources)
        if recap:
            lines.append(recap)
        # 保留原本 strip 後取尾段的語意，只有最後一章才需要載入正文。
        tail_chars = (
            ADULT_PREVIOUS_CHAPTER_TAIL_CHARS
            if genre_is_restricted(book.genre) else PREVIOUS_CHAPTER_TAIL_CHARS
        )
        tail = previous[-1].content.strip()[-tail_chars:]
        if tail:
            lines.append(f"前一章（{previous[-1].prompt_no}）結尾節錄：\n…{tail}")
    return "\n\n".join(lines)


def _reference_blocks(entries) -> list[str]:
    """逐筆收進參考資料，超過總長度就停；單筆過長先截斷再收。"""
    blocks, used = [], 0
    for block in entries:
        if not block:
            continue
        if len(block) > REFERENCE_ENTRY_LIMIT:
            block = block[:REFERENCE_ENTRY_LIMIT] + "…"
        if used + len(block) > REFERENCE_CONTEXT_LIMIT:
            break
        blocks.append(block)
        used += len(block)
    return blocks


def book_identity_context(book) -> str:
    """書名、分類、簡介：不含全局設定的最小脈絡。

    補全局設定時它就是全部的底（全局設定正是要補的東西），
    補物件時也只給到這裡——物件不牽涉人物與劇情，那些反而是雜訊。
    """
    lines = [f"書名：《{book.title}》"]
    if book.genre:
        lines.append(f"分類：{book.genre.name}")
    if book.blurb.strip():
        lines.append(f"簡介：{book.blurb.strip()}")
    return "\n\n".join(lines)


def book_basics_context(book) -> str:
    """書名、分類、簡介與全局設定：補完角色或章節時共用的底。"""
    lines = [book_identity_context(book)]
    global_prompt = book.prompt_text()
    if global_prompt:
        lines.append(
            "本書全局設定（貫穿全書，務必遵守）：\n"
            + global_prompt[:GLOBAL_PROMPT_EXCERPT]
        )
    return "\n\n".join(lines)


def characters_context(book, exclude=None, target="這一筆") -> str:
    """書裡的角色設定。exclude 是正在補完的那個角色，不拿自己當自己的參考。"""
    exclude_pk = getattr(exclude, "pk", None)
    characters = sorted(book.characters.prefetch_related("prompt_details"), key=lambda item: not item.is_lead)
    blocks = _reference_blocks(item.as_prompt() for item in characters if item.pk != exclude_pk)
    if not blocks:
        return ""
    return (
        f"這本書的角色設定（僅供對齊人物關係與稱謂，不要把他們的內容填進{target}的欄位）："
        "\n\n" + "\n\n".join(blocks)
    )


def props_context(book, *, chapter=None, exclude=None, target="這一筆") -> str:
    """書裡的物件設定。

    chapter 有值時只收在那一章出場的物件——本章提示要對齊的就是這一章會出現的東西；
    exclude 是正在補完的那一個物件，不拿自己當自己的參考。
    """
    props = book.props.all()
    if getattr(exclude, "pk", None) is not None:
        props = props.exclude(pk=exclude.pk)
    if chapter is not None:
        props = _chapter_props(props, chapter)
    blocks = _reference_blocks(prop.as_prompt() for prop in props.prefetch_related("prompt_details"))
    if not blocks:
        return ""
    head = (
        f"{chapter.prompt_no}會出現的物件設定"
        if chapter is not None else "這本書的物件設定"
    )
    return (
        f"{head}（僅供對齊物件的樣貌、用途與限制，不要把它們的內容填進{target}的欄位）："
        "\n\n" + "\n\n".join(blocks)
    )


def _chapter_entries(chapters, exclude=None):
    """逐章組裝提示，讓補完在額度用盡時停止，對話則能統計略過的章數。"""
    for chapter in chapters:
        if exclude is not None and chapter.pk == exclude.pk:
            continue
        prompt = chapter.prompt_text()
        if not prompt:
            continue
        head = f"{chapter.prompt_no}〈{chapter.title}〉"
        if exclude is not None:
            head = f"〔{'前面' if chapter.order < exclude.order else '後面'}〕{head}"
        yield f"{head}\n{prompt}"


def chapters_context(book, exclude=None, target="這一筆") -> str:
    """全書章節一覽，外加各章已經排好的提示。

    exclude 是正在補完的那一章：排除它自己，並替其他章標出在它之前還是之後。
    補完角色時沒有「目前這一章」，就不標相對位置，整份劇情都是參考。
    """
    exclude_pk = getattr(exclude, "pk", None)
    chapters = list(
        book.chapters.only("book", "order", "title", "prompt").order_by("order").prefetch_related("prompt_details")
    )
    if not chapters:
        return ""

    outline = "、".join(
        f"{c.prompt_no}〈{c.title}〉" + ("（目前這一章）" if c.pk == exclude_pk else "")
        for c in chapters
    )
    parts = [f"全書章節一覽：{outline}"]

    blocks = _reference_blocks(_chapter_entries(chapters, exclude))
    if blocks:
        parts.append(
            f"各章已經排好的提示（僅供對齊劇情脈絡，不要把它們的內容填進{target}的欄位）："
            "\n\n" + "\n\n".join(blocks)
        )
    return "\n\n".join(parts)


class _ChatBudget:
    """整份作品脈絡共用一份額度：角色設定吃掉的，各章提示就沒得用。

    每一段都自己算上限的話，角色多、章數也多的長篇加起來會遠超過打算送出的量。
    """

    def __init__(self, total: int = BOOK_CHAT_LIMIT):
        """一份作品脈絡開一個額度，用完為止。"""
        self.left = total

    def text(self, value: str) -> str:
        """整段文字（例如全局設定）：放得下多少算多少。"""
        if self.left <= 0:
            return ""
        taken = value[: self.left]
        self.left -= len(taken)
        return taken + ("…（後略）" if len(taken) < len(value) else "")

    def entries(self, entries) -> tuple[list[str], int]:
        """逐筆收，回傳（收到的區塊, 放不下而略過的筆數）。

        略過的筆數要回報給模型：一份被截掉的設定如果看起來完整，模型會拿殘缺的
        角色表當全部，講出「你的書裡只有兩個角色」這種錯話。
        """
        blocks, skipped = [], 0
        for block in entries:
            if not block:
                continue
            if len(block) > BOOK_CHAT_ENTRY_LIMIT:
                block = block[:BOOK_CHAT_ENTRY_LIMIT] + "…（本筆過長，後略）"
            if len(block) > self.left:
                skipped += 1
                continue
            blocks.append(block)
            self.left -= len(block)
        return blocks, skipped


def _chat_section(heading: str, entries, budget: _ChatBudget) -> str:
    """組一段有標題的區塊；一筆都放不下時也要留一行說明，不能整段消失。"""
    blocks, skipped = budget.entries(entries)
    if not blocks and not skipped:
        return ""
    if not blocks:
        return f"{heading}：（{skipped} 筆都因長度限制沒有附上。）"
    text = f"{heading}：\n\n" + "\n\n".join(blocks)
    if skipped:
        text += f"\n\n（另有 {skipped} 筆因長度限制沒有附上。）"
    return text


def _chat_basics(book) -> str:
    basics = [f"書名：《{book.title}》"]
    basics.append(f"分類：{book.genre.name}" if book.genre else "分類：未分類")
    basics.append(
        f"狀態：{'公開' if book.is_public else '私人'}"
        f"／{'已完結' if book.is_finished else '連載中'}"
    )
    if book.blurb.strip():
        basics.append(f"簡介：{book.blurb.strip()}")
    return "\n".join(basics)


def _chat_chapters(book, budget: _ChatBudget) -> list[str]:
    """章節一覽與各章提示；一覽不佔額度，提示用剩下的額度。"""
    chapters = list(
        book.chapters.only("book", "order", "title", "prompt", "status", "word_count")
        .order_by("order").prefetch_related("prompt_details")
    )
    if not chapters:
        return ["章節：這本書還沒有任何章節。"]
    done = sum(1 for c in chapters if c.status == Chapter.Status.DONE)
    outline = "\n".join(
        f"{c.prompt_no}〈{c.title}〉（{c.get_status_display()}"
        + (f"，{c.word_count} 字" if c.status == Chapter.Status.DONE else "")
        + "）"
        for c in chapters
    )
    parts = [f"章節一覽（共 {len(chapters)} 章，已生成 {done} 章）：\n{outline}"]
    outlined = _chat_section("各章已經排好的提示", _chapter_entries(chapters), budget)
    if outlined:
        parts.append(outlined)
    return parts


def book_chat_context(book) -> str:
    """把一本作品目前的設定整理成一段文字，附在 AI 對話的 system 訊息裡。"""
    budget = _ChatBudget()
    parts = [f"以下是這位會員的作品《{book.title}》目前在站上的設定。", _chat_basics(book)]

    global_prompt = budget.text(book.prompt_text())
    if global_prompt:
        parts.append("全局設定（貫穿全書）：\n" + global_prompt)

    characters = list(book.characters.prefetch_related("prompt_details"))
    roster = _chat_section(
        f"角色設定（共 {len(characters)} 位）",
        (c.as_prompt() for c in characters),
        budget,
    )
    if roster:
        parts.append(roster)

    props = list(book.props.prefetch_related("prompt_details"))
    gear = _chat_section(
        f"物件設定（共 {len(props)} 個）",
        (p.as_prompt() for p in props),
        budget,
    )
    if gear:
        parts.append(gear)

    parts.extend(_chat_chapters(book, budget))
    parts.append(
        "以上是作者排的設定，**不包含已經生成的章節內文**（內文動輒數十萬字，沒有附進來）。"
        "要討論某一段內文時，請作者把那一段貼進對話。"
    )
    return "\n\n".join(parts)
