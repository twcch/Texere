"""公開作品探索：可組合篩選、穩定排序與有界分頁，不讀取章節正文。"""
from dataclasses import dataclass
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q

from core.api import clean_text
from core.texts import site_text

from .catalog import normalize_tag_filter, prefetch_public_tags
from .catalog_models import BookTagLink
from .models import Book, Genre

PAGE_SIZE = 12
SORTS = {
    "updated": ("-discovery_updated_at", "-pk"),
    "newest": ("-created_at", "-pk"),
    "length": ("-_total_words", "-pk"),
}


@dataclass(frozen=True)
class _ShelfFilters:
    """書櫃網址上的篩選條件。只接受列明的選項；不把任意輸入當作 ORM 排序。"""

    query: str
    genre: str
    state: str
    sort: str
    tag: str
    exclude_tag: str

    @classmethod
    def from_query(cls, params):
        state = params.get("state", "")
        sort = params.get("sort", "updated")
        return cls(
            query=clean_text(params, "q").strip()[:200],
            genre=clean_text(params, "genre")[:100],
            state=state if state in {"serial", "finished"} else "",
            sort=sort if sort in SORTS else "updated",
            tag=normalize_tag_filter(clean_text(params, "tag")),
            exclude_tag=normalize_tag_filter(clean_text(params, "exclude_tag")),
        )

    def apply(self, books):
        """套用條件並排序。"""
        if self.genre:
            books = books.filter(genre__name=self.genre)
        if self.query:
            # 有筆名時只比對筆名：帳號不對外顯示，也不該搜尋得到。
            books = books.filter(
                Q(title__icontains=self.query) | Q(blurb__icontains=self.query)
                | Q(owner__pen_name__icontains=self.query)
                | Q(owner__pen_name="", owner__username__icontains=self.query)
                | Q(_tagged(tag__name__icontains=self.query))
            )
        if self.state:
            books = books.filter(is_finished=self.state == "finished")
        if self.tag:
            books = books.filter(_tagged(tag__name=self.tag))
        if self.exclude_tag:
            books = books.filter(~_tagged(tag__name=self.exclude_tag))
        return books.order_by(*SORTS[self.sort])

    def _params(self) -> dict:
        """網址參數名對應的值，照連結上固定的順序。"""
        return {
            "q": self.query, "genre": self.genre, "state": self.state, "sort": self.sort,
            "tag": self.tag, "exclude_tag": self.exclude_tag,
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
            "tag": self.tag,
            "exclude_tag": site_text("catalog.exclude_label", tag=self.exclude_tag),
        }
        applied = self._params()
        return [
            {"label": label, "query": self.query_string(without=key)}
            for key, label in labels.items() if applied[key]
        ]


def _tagged(**tag_lookup):
    """作品掛著符合條件的標籤；給 filter 用的子查詢。"""
    return Exists(BookTagLink.objects.filter(book_id=OuterRef("pk"), **tag_lookup))


def discovery_context(request):
    """公開書櫃的 context；連結都保留目前的篩選。"""
    filters = _ShelfFilters.from_query(request.GET)
    books = filters.apply(
        Book.objects.listed_for(request.user).with_published_stats().with_discovery_date()
        .select_related("owner", "genre").defer("global_prompt")
    )
    page = Paginator(books, PAGE_SIZE).get_page(request.GET.get("page"))
    page.object_list = prefetch_public_tags(page.object_list, request.user)
    return {
        "books": page.object_list, "page_obj": page,
        "page_range": page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        "pagination_query": filters.query_string(),
        "genres": Genre.objects.for_age(request.user).filter(is_active=True),
        "current_genre": filters.genre, "search_query": filters.query,
        "current_state": filters.state, "current_sort": filters.sort,
        "current_tag": filters.tag, "current_exclude_tag": filters.exclude_tag,
        "tag_base_query": filters.query_string(without="tag"),
        "active_filters": filters.active(),
    }
