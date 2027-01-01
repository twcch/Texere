"""以已同步的閱讀進度製作日曆，每次載入皆重新檢查閱讀資格。"""
from calendar import monthrange
from datetime import date, timedelta

from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef
from django.utils import timezone

from .chapter_publication import published_number
from .models import Book
from .reader_models import ReadingActivity


def readable_activity(user):
    # 每筆閱讀紀錄依作品主鍵檢查資格，避免為每次統計列舉全站可讀作品。
    visible = Book.objects.for_age(user).readable_by(user).filter(pk=OuterRef("chapter__book_id"))
    return ReadingActivity.objects.filter(
        Exists(visible), user=user, chapter__published_at__isnull=False,
    )


class _DayPaginator(Paginator):
    """沿用月曆已分日統計的章節數，省去分頁時的重複計數。"""

    def __init__(self, chapters, day_count):
        super().__init__(chapters, 12)
        self.day_count = day_count

    @property
    def count(self):
        return self.day_count


def _month(value, today):
    current = today.replace(day=1)
    try:
        month = date.fromisoformat(value + "-01")
    except ValueError:
        return current
    return month if month.strftime("%Y-%m") == value and month <= current else current


def _longest_run(days):
    longest = run = 0
    previous = None
    for day in days:
        run = run + 1 if previous and (day - previous).days == 1 else 1
        longest = max(longest, run)
        previous = day
    return longest


def calendar_context(request):
    today = timezone.localdate()
    start = _month(request.GET.get("month", ""), today)
    weekday, day_count = monthrange(start.year, start.month)
    end = start.replace(day=day_count)
    activity = readable_activity(request.user).filter(day__range=(start, min(end, today)))
    daily = dict(activity.values_list("day").annotate(n=Count("pk")).order_by("day"))
    totals = activity.aggregate(
        books=Count("chapter__book_id", distinct=True), chapters=Count("chapter_id", distinct=True),
    ) if daily else {"books": 0, "chapters": 0}
    selected = next((day for day in daily if str(day.day) == request.GET.get("day")), None)
    selected = selected or max(daily, default=None)
    cells = [None] * weekday
    for n in range(1, day_count + 1):
        day = start.replace(day=n)
        cells.append({"date": day, "count": daily.get(day, 0), "selected": day == selected, "today": day == today})
    # 只載入選定日期的發布章名與公開章次，避免載入正文。
    chapters = activity.filter(day=selected).annotate(
        number=published_number("chapter__book_id", "chapter__order"),
    ).order_by("chapter__book_id", "chapter__order").values(
        "chapter__book_id", "chapter__book__title", "chapter__published_title", "number",
    )
    paginator = _DayPaginator(chapters, daily.get(selected, 0))
    page = paginator.get_page(request.GET.get("page"))
    return {
        "reading_tab": "calendar", "month": start, "days": cells, "selected_day": selected,
        "previous_month": start - timedelta(days=1) if start > date.min else None,
        "next_month": end + timedelta(days=1) if end < today else None,
        "stats": {**totals, "days": len(daily), "streak": _longest_run(daily)},
        "page_obj": page, "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": f"tab=calendar&month={start:%Y-%m}&day={selected.day}" if selected else "",
        "pagination_anchor": "reading-day",
    }
