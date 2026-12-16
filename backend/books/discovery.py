"""公開作品探索：可組合篩選、穩定排序與有界分頁，不讀取章節正文。"""
from django.core.paginator import Paginator
from django.db.models import DateTimeField, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Greatest

from core.texts import site_text

from .catalog import normalize_tag_filter, prefetch_public_tags
from .catalog_models import BookTagLink
from .models import Book, Chapter, Genre

PAGE_SIZE = 12
SORTS = {
    "updated": ("-discovery_updated_at", "-pk"),
    "newest": ("-created_at", "-pk"),
    "length": ("-_total_words", "-pk"),
}


def discovery_context(request):
    """只接受列明的選項，連結保留篩選；不把任意輸入當作 ORM 排序。"""
    genre = request.GET.get("genre", "")[:100]
    query = request.GET.get("q", "").strip()[:200]
    state = request.GET.get("state", "")
    state = state if state in {"serial", "finished"} else ""
    sort = request.GET.get("sort", "updated")
    sort = sort if sort in SORTS else "updated"
    tag = normalize_tag_filter(request.GET.get("tag", ""))
    exclude_tag = normalize_tag_filter(request.GET.get("exclude_tag", ""))

    latest_chapter = Chapter.objects.filter(
        book_id=OuterRef("pk"), published_at__isnull=False,
    ).order_by("-published_at").values("published_at")[:1]
    books = (
        Book.objects.for_age(request.user).filter(is_public=True, owner__is_active=True)
        .with_published_stats().filter(_done_count__gt=0).select_related("owner", "genre").defer("global_prompt")
        .annotate(discovery_updated_at=Greatest(
            "updated_at", Coalesce(Subquery(latest_chapter, output_field=DateTimeField()), "updated_at"),
        ))
    )
    if genre:
        books = books.filter(genre__name=genre)
    if query:
        # 有筆名時只比對筆名：帳號不對外顯示，也不該搜尋得到。
        books = books.filter(
            Q(title__icontains=query) | Q(blurb__icontains=query)
            | Q(owner__pen_name__icontains=query)
            | Q(owner__pen_name="", owner__username__icontains=query)
            | Q(Exists(BookTagLink.objects.filter(book_id=OuterRef("pk"), tag__name__icontains=query)))
        )
    if state:
        books = books.filter(is_finished=state == "finished")
    if tag or exclude_tag:
        books = books.filter(_done_count__gt=0, owner__is_active=True)
    if tag:
        books = books.filter(Exists(BookTagLink.objects.filter(book_id=OuterRef("pk"), tag__name=tag)))
    if exclude_tag:
        books = books.filter(~Exists(BookTagLink.objects.filter(book_id=OuterRef("pk"), tag__name=exclude_tag)))
    page = Paginator(books.order_by(*SORTS[sort]), PAGE_SIZE).get_page(request.GET.get("page"))
    page.object_list = prefetch_public_tags(page.object_list, request.user)
    filters = {"q": query, "genre": genre, "state": state, "sort": sort, "tag": tag, "exclude_tag": exclude_tag}
    params = request.GET.copy()
    params.clear()
    for key, value in filters.items():
        if value:
            params[key] = value
    active_filters = []
    labels = {
        "q": query, "genre": genre,
        "state": site_text("book.finished" if state == "finished" else "book.serial"),
        "tag": tag,
        "exclude_tag": site_text("catalog.exclude_label", tag=exclude_tag),
    }
    for key in ("q", "genre", "state", "tag", "exclude_tag"):
        if not filters[key]:
            continue
        remaining = params.copy()
        remaining.pop(key, None)
        active_filters.append({"label": labels[key], "query": remaining.urlencode()})
    tag_base = params.copy()
    tag_base.pop("tag", None)
    return {
        "books": page.object_list, "page_obj": page,
        "page_range": page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": params.urlencode(),
        "genres": Genre.objects.for_age(request.user).filter(is_active=True),
        "current_genre": genre, "search_query": query, "current_state": state,
        "current_sort": sort,
        "current_tag": tag, "current_exclude_tag": exclude_tag, "tag_base_query": tag_base.urlencode(),
        "active_filters": active_filters,
    }
