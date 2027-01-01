"""作者選用的長篇脈絡。僅使用本章及以前的資料，不需額外呼叫模型。"""
import re
from heapq import nlargest

from django.db.models import Q

from .assignments import assigned_chapter_ids
from .story_models import CharacterLink


def _focus(chapter):
    return f"{chapter.title} {chapter.prompt_text()[:4000]} {chapter.content[:2000]}".casefold()


def relevant_cast(characters, chapter):
    """從本章候選人中優先選主角、指定出場者及點名者。沒有線索時保留原有順序的前四人。"""
    focus = _focus(chapter)
    selected, others = [], []
    for person in characters:
        if person.is_lead:
            selected.append(person)
            continue
        assigned = getattr(person, "assigned_here", None)
        if assigned is None:  # 工作台傳入的角色已經預載出場章節。
            chapter_ids = assigned_chapter_ids(person)
            if chapter_ids and chapter.pk not in chapter_ids:
                continue
            assigned = bool(chapter_ids)
        if assigned or person.name.casefold() in focus:
            selected.append(person)
        else:
            others.append(person)
    return selected or others[:4]


def _pairs(text):
    # 中文不依賴空白分詞，以連續兩字的重合程度判斷關聯性。
    return set(re.findall(r"(?=(\w\w))", text.casefold()))


def ranked_recaps(rows, chapter):
    """最近一份狀態一定保留，其餘依關聯、章序排序。迭代器只留下前幾筆。"""
    latest = next(rows, None)
    if latest is None:
        return []
    keywords = _pairs(_focus(chapter))

    def score(row):
        tokens = _pairs(row.chapter.title + " " + row.summary)
        return len(tokens & keywords), row.chapter.order

    return [latest, *nlargest(6, rows, key=score)]


def relationships(book):
    return CharacterLink.objects.filter(source__book=book, target__book=book).select_related("source", "target")


def active_memory(book, chapter, sources):
    eligible = book.threads.filter(resolved=False).filter(
        Q(chapter__isnull=True) | Q(chapter__book=book, chapter__order__lte=chapter.order),
    )
    threads = list(eligible.values_list("text", flat=True)[:8])
    links = [
        f"{a} → {b}（{label}）" for a, b, label in
        relationships(book).values_list("source__name", "target__name", "label")[:16]
    ]
    if sources is not None:
        sources.update(threads=threads, relationships=links)
    lines = []
    if links:
        lines.append("作者標記的角色關係（僅供對照，不代表本章出場）：" + "、".join(links))
    if threads:
        lines.append("待回收伏筆（僅供留意，依本章提示決定是否揭露）：\n" + "\n".join(threads))
    return "\n".join(lines)
