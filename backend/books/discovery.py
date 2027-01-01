"""公開作品探索：可組合篩選、穩定排序與有界分頁，不讀取章節正文。"""
from collections import Counter
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from django.db.models import Case, Exists, OuterRef, Q, Value, When
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core.api import clean_id, clean_text
from core.db_errors import is_lock_conflict
from core.texts import site_text

from .catalog import normalize_tag_filter, prefetch_public_tags, public_book_cards
from .catalog_models import MAX_BOOK_TAGS, MAX_TAG_CHARS, BookTagLink, DiscoveryPreference
from .models import Genre
from .recommendations import ReadingTaste, personal_sort_enabled

PAGE_SIZE = 12
SORTS = {
    "relevance": ("-_relevance", "-discovery_updated_at", "-pk"),
    "updated": ("-discovery_updated_at", "-pk"),
    "newest": ("-created_at", "-pk"),
    "length": ("-_total_words", "-pk"),
}


@login_required
@never_cache
@require_POST
def preferences(request):
    """只允許選擇目前有權瀏覽的啟用分類。無效送出保留整份舊設定。"""
    selected = {clean_id(value) for value in request.POST.getlist("genres")}
    try:
        with transaction.atomic():
            allowed = Genre.objects.for_age(request.user).filter(is_active=True, pk__in=selected)
            if None in selected or allowed.count() != len(selected):
                messages.error(request, site_text("discovery.invalid"))
            else:
                preference, _ = DiscoveryPreference.objects.update_or_create(
                    user=request.user, defaults={"enabled": request.POST.get("enabled") == "1"},
                )
                preference.genres.set(selected)
                messages.success(request, site_text("discovery.saved"))
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        messages.error(request, site_text("discovery.busy"))
    return redirect("books:home")


def _search(books, query, *, rank, scope):
    """短中文詞也使用子字串搜尋。限制條件數，保留最後一組原文，避免遺漏搜尋條件。"""
    terms = list(dict.fromkeys(query.split(maxsplit=5)))
    for term in terms:
        # 標籤名稱已正規化。非關聯子查詢只需取得一次符合的作品 ID，多標籤仍只列一列作品。
        tagged = BookTagLink.objects.filter(tag__name__icontains=normalize_tag_filter(term)).order_by()
        title = Q(title__icontains=term)
        author = Q(owner__pen_name__icontains=term) | Q(owner__pen_name="", owner__username__icontains=term)
        tags = Q(pk__in=tagged.values("book_id"))
        all_fields = title | author | tags | Q(blurb__icontains=term) | Q(genre__name__icontains=term)
        books = books.filter({"title": title, "author": author, "tag": tags}.get(scope, all_fields))
    if rank and scope in ("author", "tag"):
        exact = _tagged(tag__name=normalize_tag_filter(query)) if scope == "tag" else (
            Q(owner__pen_name__iexact=query) | Q(owner__pen_name="", owner__username__iexact=query)
        )
        books = books.alias(_relevance=Case(When(exact, then=Value(1)), default=Value(0)))
    elif rank:
        # 只以公開名稱計分，有筆名時帳號也不影響排序。
        score = Case(
            When(title__iexact=query, then=Value(30)),
            When(title__istartswith=query, then=Value(20)),
            When(title__icontains=query, then=Value(10)),
            When(Q(owner__pen_name__iexact=query) | Q(owner__pen_name="", owner__username__iexact=query), then=Value(8)),
            default=Value(0),
        )
        if len(terms) > 1:
            for term in terms:
                score += Case(When(title__icontains=term, then=Value(1)), default=Value(0))
        books = books.alias(_relevance=score)
    return books


def _tags(raw):
    max_length = MAX_BOOK_TAGS * (MAX_TAG_CHARS + 1) - 1
    parts = normalize_tag_filter(raw[:max_length]).split(",")
    return tuple(dict.fromkeys(part.strip() for part in parts if part.strip()))


@dataclass(frozen=True)
class _ShelfFilters:
    """書櫃網址上的篩選條件。只接受列明的選項；不把任意輸入當作 ORM 排序。"""

    query: str
    genre: str
    state: str
    sort: str
    scope: str
    tag: tuple
    exclude_tag: tuple

    @classmethod
    def from_query(cls, params):
        scope = params.get("scope")
        state = params.get("state", "")
        query = clean_text(params, "q").strip()[:200]
        sort = params.get("sort") or ("relevance" if query else "updated")
        if sort == "relevance" and not query:
            sort = "updated"
        return cls(
            query=query,
            genre=clean_text(params, "genre")[:100],
            state=state if state in {"serial", "finished"} else "",
            sort=sort if sort in SORTS or sort == "personal" else "updated",
            scope=scope if scope in {"title", "author", "tag"} else "",
            tag=_tags(clean_text(params, "tag")),
            exclude_tag=_tags(clean_text(params, "exclude_tag")),
        )

    def apply(self, books, taste):
        """套用條件並排序。"""
        if self.genre:
            books = books.filter(genre__name=self.genre)
        if self.query:
            books = _search(books, self.query, rank=self.sort == "relevance", scope=self.scope)
        if self.state:
            books = books.filter(is_finished=self.state == "finished")
        if len(self.tag) > MAX_BOOK_TAGS:
            return books.none()
        for tag in self.tag:
            books = books.filter(_tagged(tag__name=tag))
        if self.exclude_tag:
            books = books.filter(~_tagged(tag__name__in=self.exclude_tag))
        if self.sort == "personal":
            return taste.rank(books)
        return books.order_by(*SORTS[self.sort])

    def _params(self) -> dict:
        """網址參數名對應的值，照連結上固定的順序。"""
        return {
            "q": self.query, "genre": self.genre, "state": self.state, "sort": self.sort,
            "scope": self.scope, "tag": ",".join(self.tag), "exclude_tag": ",".join(self.exclude_tag),
        }

    def query_string(self, *, without=None) -> str:
        """連結要保留的篩選；without 指定的那一項拿掉。"""
        return urlencode({
            key: value for key, value in self._params().items() if value and key != without
        })

    def active(self) -> list[dict]:
        """已套用的條件，各附一條拿掉它的連結。排序不是條件，不列。"""
        labels = {
            "q": self.query,
            "genre": self.genre,
            "state": site_text("book.finished" if self.state == "finished" else "book.serial"),
        }
        if self.scope:
            labels["scope"] = site_text({
                "title": "discovery.scope_title", "author": "discovery.scope_author",
                "tag": "discovery.scope_tag",
            }[self.scope])
        applied = self._params()
        chips = [
            {"label": label, "query": self.query_string(without=key)}
            for key, label in labels.items() if applied[key]
        ]
        for key in ("tag", "exclude_tag"):
            values = getattr(self, key)
            for tag in values:
                remaining = tuple(item for item in values if item != tag)
                chips.append({
                    "label": tag if key == "tag" else site_text("catalog.exclude_label", tag=tag),
                    "query": replace(self, **{key: remaining}).query_string(),
                })
        return chips

    def tag_shortcuts(self, books):
        """書卡與熱門標籤共用追加連結。只統計已授權、已預取的這一頁。"""
        counts = Counter()
        queries = {}
        for book in books:
            for link in book.public_tag_links:
                name = link.tag.name
                if name not in queries:
                    tags = self.tag if name in self.tag else (*self.tag, name)
                    queries[name] = replace(self, tag=tags).query_string()
                link.explore_query = queries[name]
                if name not in self.tag:
                    counts[name] += 1
        return [
            {"name": name, "count": count, "query": queries[name]}
            for name, count in counts.most_common(8)
        ]


def _tagged(**tag_lookup):
    """作品掛著符合條件的標籤；給 filter 用的子查詢。"""
    return Exists(BookTagLink.objects.filter(book_id=OuterRef("pk"), **tag_lookup))


def discovery_context(request):
    """公開書櫃的 context；連結都保留目前的篩選。"""
    filters = _ShelfFilters.from_query(request.GET)
    taste = ReadingTaste.for_user(request.user) if filters.sort == "personal" else None
    if taste is not None and not taste.enabled:
        filters = replace(filters, sort="updated")
    books = filters.apply(public_book_cards(request.user), taste)
    page = Paginator(books, PAGE_SIZE).get_page(request.GET.get("page"))
    page.object_list = prefetch_public_tags(page.object_list, request.user)
    return {
        "books": page.object_list, "page_obj": page,
        "page_range": page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": filters.query_string(),
        "genres": Genre.objects.for_age(request.user).filter(is_active=True),
        "current_genre": filters.genre, "search_query": filters.query,
        "current_state": filters.state, "current_sort": filters.sort,
        "current_tag": ",".join(filters.tag), "current_exclude_tag": ",".join(filters.exclude_tag),
        "current_scope": filters.scope, "popular_tags": filters.tag_shortcuts(page.object_list),
        "genre_base_query": filters.query_string(without="genre"),
        "clear_search_query": filters.query_string(without="q"),
        "personal_sort": taste.enabled if taste is not None else lambda: personal_sort_enabled(request.user),
        "active_filters": filters.active(),
    }
