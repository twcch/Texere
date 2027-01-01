"""作者限定的長篇工具。每個分頁只讀取需要的資料。"""
from calendar import monthrange
from datetime import date, timedelta
from math import cos, hypot, pi, sin

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.api import clean_id, clean_text
from core.texts import site_text

from .llm.context import note_entries
from .models import Book, Chapter
from .recap_models import ChapterRecap, ContentFingerprint
from .story_ai import REVIEW
from .story_memory import relationships
from .story_models import CharacterLink
from .utils import own_book


def _selected_month(value):
    if not value:
        return None
    try:
        start = date.fromisoformat(f"{value}-01")
    except ValueError:
        raise Http404
    if start > timezone.localdate() or value != start.isoformat()[:7]:
        raise Http404
    return start


def _calendar(book, month):
    today = timezone.localdate()
    first = today.replace(day=1)
    start, end = today - timedelta(days=27), today
    if month:
        start = month
        end = start.replace(day=monthrange(start.year, start.month)[1])
    records = {row.date: row for row in book.writing_days.filter(Q(date__range=(start, end)) | Q(date=today))}

    def summary(day):
        row = records.get(day)
        words, goal = (row.words, row.goal) if row else (0, book.daily_goal)
        return {"date": day, "words": words, "goal": goal, "met": words >= goal,
                "percent": words * 100 // max(1, goal), "remaining": max(0, goal - words)}

    days = [summary(start + timedelta(days=i)) for i in range((end - start).days + 1)]
    run = longest = 0
    for day in days:
        run = run + 1 if day["met"] else 0
        longest = max(longest, run)
    return {
        "days": days, "today": summary(today), "total": sum(day["words"] for day in days),
        "successes": sum(day["met"] for day in days), "longest": longest, "month": start if month else None,
        "current": first, "previous": start - timedelta(days=1) if start > date.min else None,
        "following": end + timedelta(days=1) if end < first else None,
        "padding": range(start.weekday()) if month else (),
        "weekdays": sorted(days[:7], key=lambda d: d["date"].weekday()) if month else days[:7],
    }


def _network(people, links, focus):
    """環狀配置的角色。連線止於節點邊緣，互指的兩條線分開走。"""
    count = len(people)
    if count < 2:
        return {}
    radius = max(104, count * 24)
    height = round(radius * (0 if count == 2 else .8))
    points = {}
    for i, person in enumerate(people):
        angle = pi + 2 * pi * i / count
        points[person.pk] = {
            "person": person, "x": round(70 + radius * (1 + cos(angle))),
            "y": round(36 + height * (1 + sin(angle))),
        }
    pairs = {(link.source_id, link.target_id) for link in links}
    edges = []
    for link in links:
        a, b = points.get(link.source_id), points.get(link.target_id)
        if not a or not b:
            continue
        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
        length = hypot(dx, dy)
        trim = min(56 / abs(dx) if dx else 1, 23 / abs(dy) if dy else 1)
        offset = 10 if (link.target_id, link.source_id) in pairs else 0
        edges.append({
            "mx": round((a["x"] + b["x"]) / 2), "my": round((a["y"] + b["y"]) / 2) - 8,
            "caption": count <= 3 and not offset,
            "link": link, "active": focus.pk in (link.source_id, link.target_id),
            "x1": round(a["x"] - offset * dy / length), "y1": round(a["y"] + offset * dx / length),
            "x2": round(b["x"] - trim * dx - offset * dy / length),
            "y2": round(b["y"] - trim * dy + offset * dx / length),
        })
    return {"nodes": list(points.values()), "edges": sorted(edges, key=lambda edge: edge["active"]),
            "width": radius * 2 + 140, "height": height * 2 + 72}


def _cast(book, person_id):
    people = list(book.characters.only("name", "role", "summary", "book_id"))
    if not people:
        return {}
    focus = next((p for p in people if p.pk == person_id), people[0])
    graph = []
    links = list(relationships(book).only("label", "source__name", "target__name"))
    for link in links:
        if focus.pk in (link.source_id, link.target_id):
            outgoing = link.source_id == focus.pk
            graph.append({"link": link, "out": outgoing, "other": link.target if outgoing else link.source})
    chapters = book.chapters.only("order", "title", "book_id", "status").order_by("order")
    if not focus.is_lead:
        assigned = focus.chapters.filter(book=book)
        if assigned.exists():
            chapters = chapters.filter(pk__in=assigned.values("pk"))
    notes = dict(note_entries(focus.ai_notes))
    states = ChapterRecap.objects.filter(
        chapter__book=book, chapter__status=Chapter.Status.DONE, source_fingerprint=ContentFingerprint("chapter__content"),
    ).values_list("chapter_id", "state")
    by_chapter = {pk: "\n".join(line for line in state.splitlines() if focus.name in line) for pk, state in states}
    timeline = [{"chapter": c, "note": notes.get(c.prompt_no) or by_chapter.get(c.pk)} for c in chapters]
    return {"people": people, "focus": focus, "graph": graph, "timeline": timeline, "network": _network(people, links, focus)}


def _chapter(book, pk):
    if not pk:
        return None
    return get_object_or_404(book.chapters.only("pk"), pk=clean_id(pk))


def _save(book, data):
    """呼叫端持有短寫入交易，所有外鍵都要限定本書。"""
    action = data.get("action")
    if action == "goal":
        goal = clean_id(data.get("goal"))
        if not goal or not 1 <= goal <= 100000:
            raise ValueError
        Book.objects.filter(pk=book.pk).update(daily_goal=goal)
        book.writing_days.filter(date=timezone.localdate()).update(goal=goal)
        return "stats"
    if action == "smart":
        Book.objects.filter(pk=book.pk).update(smart_context=data.get("smart") == "on")
        return "review"
    if action == "link":
        a = get_object_or_404(book.characters, pk=clean_id(data.get("source")))
        b = get_object_or_404(book.characters, pk=clean_id(data.get("target")))
        label = clean_text(data, "label").strip()
        if a == b or not 1 <= len(label) <= 40:
            raise ValueError
        CharacterLink.objects.update_or_create(source=a, target=b, defaults={"label": label})
        return "cast"
    if action == "unlink":
        get_object_or_404(relationships(book), pk=clean_id(data.get("id"))).delete()
        return "cast"
    if action == "thread":
        text = clean_text(data, "text").strip()
        if not 1 <= len(text) <= 400:
            raise ValueError
        _, created = book.threads.get_or_create(text=text, defaults={"chapter": _chapter(book, data.get("chapter"))})
        if not created:
            raise ValueError
        return "threads"
    if action in ("resolve", "reopen", "remove"):
        thread = get_object_or_404(book.threads, pk=clean_id(data.get("id")))
        if action == "remove":
            thread.delete()
        else:
            thread.resolved = action == "resolve"
            thread.save(update_fields=["resolved"])
        return "threads"
    raise Http404


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def story_tools(request, book_id):
    section = request.GET.get("section", "review")
    if section not in ("review", "threads", "cast", "stats"):
        raise Http404
    person = clean_id(request.GET.get("person"))
    chapter_id = clean_id(request.GET.get("chapter"))
    month = _selected_month(request.GET.get("month")) if section == "stats" else None
    if request.method == "POST":
        try:
            with transaction.atomic():
                section = _save(own_book(request, book_id), request.POST)
        except ValueError:
            messages.error(request, site_text("story.form_error"))
        else:
            messages.success(request, site_text("story.saved"))
        target = reverse("books:story_tools", args=[book_id]) + f"?section={section}"
        if person and section == "cast":
            target += f"&person={person}"
        if month and section == "stats":
            target += f"&month={month.isoformat()[:7]}"
        if chapter_id:
            target += f"&chapter={chapter_id}"
        return redirect(target)
    book = own_book(request, book_id)
    context = {"book": book, "section": section, "chapter_id": chapter_id}
    if section == "stats":
        context.update(_calendar(book, month))
    elif section == "cast":
        context.update(_cast(book, person))
    else:
        chapters = book.chapters.only("book_id", "order", "title", "status").order_by("order")
        context["chapters"] = list(chapters)
        if section == "threads":
            context["threads"] = book.threads.select_related("chapter").defer(
                "chapter__content", "chapter__published_content",
            )
        else:
            run = book.story_runs.filter(purpose=REVIEW).first()
            context["run"] = run
            if run:
                registered = set(book.threads.values_list("text", flat=True))
                context["suggestions"] = [text for text in run.report["threads"] if text not in registered]
                context["report_chapter"] = next(
                    (c for c in context["chapters"] if c.pk == run.report["chapter_id"]), None,
                )
    return render(request, "books/story_tools.html", context)
