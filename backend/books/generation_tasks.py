"""會員自己的 AI 預扣與結算。只取狀態和數字，不讀取正文、提示詞或模型回應。"""
from collections import defaultdict
from statistics import median

from django.contrib.auth.decorators import login_required
from django.db.models import Case, Count, Max, Q, When
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.models import CreditReservation
from audit.models import AiCallLog

from .models import Book, Chapter

LIMIT = 30
Status = CreditReservation.Status
Purpose = CreditReservation.Purpose
LABELS = {
    Purpose.CHAPTER: "creator.chapter", Purpose.RECAP: "creator.recap", Purpose.NOTES: "creator.notes",
    Purpose.PROMPT_FILL: "creator.prompt_fill", Purpose.CHAT: "creator.chat",
    "ideas": "creator.ideas",
}
STATES = {
    Status.PENDING: "creator.pending", Status.SETTLED: "creator.settled",
    Status.EXPIRED: "creator.expired", Status.REFUNDED: "creator.refunded",
}


def generation_speeds(user, models):
    """只取本人最近 60 次成功的正文呼叫；樣本不足時交由介面明示為概估。"""
    if not models:
        return {}
    samples = defaultdict(list)
    rows = AiCallLog.objects.filter(
        actor=user, status=AiCallLog.Status.SUCCEEDED, duration_ms__gt=0, response_chars__gte=100,
        purpose__in=[AiCallLog.Purpose.CHAPTER_GENERATION, AiCallLog.Purpose.CHAPTER_EXPANSION],
    ).values_list("model_ref", "duration_ms", "response_chars")[:60]
    for ref, duration, chars in rows:
        samples[ref].append(duration / chars)
    speeds = {ref: round(median(values), 2) for ref, values in samples.items() if len(values) >= 3}
    return {m.pk: speeds[m.openrouter_id] for m in models if m.openrouter_id in speeds}


def _task(steps, chapter_id=None, book_id=None):
    # 章節生成、註記與摘要各自結算，仍屬於使用者按一次按鈕的同一件事。
    pending = any(step["status"] == Status.PENDING for step in steps)
    states = {step["status"] for step in steps}
    state = STATES[Status.PENDING] if pending else STATES[steps[0]["status"]]
    if not pending and Status.SETTLED in states and len(states) > 1:
        state = "creator.partial"
    start = min(step["created_at"] for step in steps)
    end = None if pending else max((s["completed_at"] for s in steps if s["completed_at"]), default=None)
    return {
        "label": LABELS[steps[0]["purpose"]], "state": state, "pending": pending,
        "chapter_id": chapter_id, "book_id": book_id, "start": start,
        "seconds": max(1, round((end - start).total_seconds())) if end else None,
        "held": sum(step["amount"] for step in steps), "paid": sum(step["charged_credits"] for step in steps),
        "steps": [{**step, "label": LABELS[step["purpose"]], "state": STATES[step["status"]]} for step in steps],
    }


def _operation_steps(holds, operations):
    # 先透過 (operation_id, purpose) 唯一索引找主鍵，再以會員範圍取步驟。
    # 直接在 holds 篩 operation_id 時，SQLite 會掃過該會員全部歷史。
    ids = CreditReservation.objects.filter(operations).values("pk")
    return holds.filter(pk__in=ids)


def _reservations(user, tab):
    holds = user.credit_reservations.all()
    # pending 有專用索引，即使排在舊紀錄中也要優先。每次預扣一批建立，每個用途至多一筆，
    # 取 LIMIT × 用途數筆就足以涵蓋最近 LIMIT 組，再按操作取齊所有步驟（包括部分退款）。
    pending = holds.filter(status=Status.PENDING).values("operation_id")
    candidates = Q(operation_id__in=pending)
    if tab != "pending":
        recent = holds
        if tab == "returned":
            recent = recent.filter(status__in=(Status.EXPIRED, Status.REFUNDED))
        candidates |= Q(operation_id__in=recent.order_by("-pk").values("operation_id")[:LIMIT * len(Purpose)])
    groups = _operation_steps(holds, candidates).values("operation_id").annotate(
        latest=Max("pk"), pending=Max(Case(When(status=Status.PENDING, then=1), default=0)),
    )
    if tab == "returned":
        groups = groups.annotate(
            returned=Count("pk", filter=Q(status__in=(Status.EXPIRED, Status.REFUNDED))),
        ).filter(returned__gt=0)
    # 先排待結算，再取最近操作，最後整批取出步驟。
    selected = groups.order_by("-pending", "-latest").values("operation_id")[:LIMIT]
    steps = defaultdict(list)
    for step in _operation_steps(holds, Q(operation_id__in=selected)).order_by("pk").values(
        "operation_id", "target_id", "purpose", "status", "created_at", "completed_at", "amount", "charged_credits",
    ):
        steps[step["operation_id"]].append(step)
    for batch in steps.values():
        first = batch[0]
        target = first["target_id"] if first["purpose"] in (Purpose.CHAPTER, Purpose.RECAP, Purpose.NOTES) else None
        yield _task(batch, chapter_id=target)


def _ideas(user, tab):
    states = {"pending": Status.PENDING, "succeeded": Status.SETTLED, "failed": Status.REFUNDED}
    batches = user.prompt_idea_batches.all()
    if tab:
        batches = batches.filter(status="pending" if tab == "pending" else "failed")
        batches = batches.order_by("-pk")
    else:
        # 最新與待處理各取一頁，就能排出合併後的第一頁，避免排序整份歷史。
        pending = batches.filter(status="pending").order_by("-pk").values("pk")[:LIMIT]
        recent = batches.order_by("-pk").values("pk")[:LIMIT]
        active = Case(When(status="pending", then=1), default=0)
        batches = batches.filter(Q(pk__in=pending) | Q(pk__in=recent)).order_by(active.desc(), "-pk")
    for batch in batches.only(
        "status", "book_id", "estimated_credits", "charged_credits", "started_at", "completed_at",
    )[:LIMIT]:
        yield _task([{
            "status": states[batch.status], "purpose": "ideas", "amount": batch.estimated_credits,
            "charged_credits": batch.charged_credits, "created_at": batch.started_at, "completed_at": batch.completed_at,
        }], book_id=batch.book_id)


@login_required
@never_cache
@require_GET
def generation_tasks(request):
    user = request.user
    tab = request.GET.get("filter", "")
    if tab not in ("", "pending", "returned"):
        raise Http404
    rows = [*_reservations(user, tab), *_ideas(user, tab)]
    tasks = sorted(rows, key=lambda task: (task["pending"], task["start"]), reverse=True)[:LIMIT]
    owned = Book.objects.for_age(user).filter(owner=user)
    chapters = Chapter.objects.filter(book__in=owned).select_related("book").only(
        "title", "book__title", "order",
    ).in_bulk([row["chapter_id"] for row in tasks if row["chapter_id"]])
    books = owned.only("title").in_bulk([row["book_id"] for row in tasks if row["book_id"]])
    for task in tasks:
        task["chapter"] = chapters.get(task["chapter_id"])
        task["book"] = task["chapter"].book if task["chapter"] else books.get(task["book_id"])
    return render(request, "books/generation_tasks.html", {"tasks": tasks, "filter": tab})
