"""請求內的閱讀偏好，僅使用目前可見的作品，不進共用書列快取。"""
from dataclasses import dataclass, field

from django.db.models import Case, Exists, F, OuterRef, Q, Value, When

from .catalog_models import BookTagLink, DiscoveryPreference
from .follow_models import AuthorFollow
from .models import Book, Genre
from .reader_models import BookBookmark, ReadingProgress


def personal_sort_enabled(user):
    """一般排序只需判斷是否顯示個人化選項，不讀取偏好分類。"""
    if not user.is_authenticated or not user.is_active:
        return False
    return not DiscoveryPreference.objects.filter(user=user, enabled=False).exists()


def saved_preferences(user):
    if not user.is_authenticated or not user.is_active:
        return False, set()
    allowed = Genre.objects.for_age(user).filter(is_active=True)
    rows = list(DiscoveryPreference.objects.filter(user=user).annotate(
        visible=Case(When(genres__in=allowed, then=F("genres__pk"))),
    ).values_list("enabled", "visible"))
    return (rows[0][0] if rows else True), {genre for _, genre in rows if genre is not None}


@dataclass
class ReadingTaste:
    enabled: bool
    preferred: set = field(default_factory=set)
    followed: set = field(default_factory=set)
    authors: set = field(default_factory=set)
    genres: set = field(default_factory=set)
    tags: set = field(default_factory=set)

    @classmethod
    def for_user(cls, user):
        taste = cls(*saved_preferences(user))
        if not taste.enabled:
            return taste
        follows = AuthorFollow.objects.filter(user=user, author__is_active=True)
        taste.followed.update(follows.values_list("author_id", flat=True)[:16])
        recent = ReadingProgress.objects.filter(
            user=user, chapter__book_id=F("book_id"), chapter__published_at__isnull=False,
        )
        bookmarks = BookBookmark.objects.filter(user=user)
        # 各限 16 部，候選、可見性與標籤一次查詢，不在 Python 取回再轉送作品 ID。
        visible = Book.objects.listed_for(user).filter(
            Q(pk__in=recent.values("book_id")[:16]) | Q(pk__in=bookmarks.values("book_id")[:16]),
        ).order_by()
        for author, genre, tag in visible.values_list("owner_id", "genre_id", "tag_links__tag_id"):
            taste.authors.add(author)
            if genre:
                taste.genres.add(genre)
            if tag:
                taste.tags.add(tag)
        return taste

    @property
    def active(self):
        return self.enabled and bool(self.preferred or self.authors or self.followed)

    def priority(self, book):
        """首頁已選好的更新與完結書列內穩定排序，保留同分作品原本的先後。"""
        return (book.genre_id in self.preferred, book.owner_id in self.followed,
                book.owner_id in self.authors, book.genre_id in self.genres)

    def rank(self, books, *, require_match=False):
        """書櫃保留不相符的書。首頁推薦只列相符的書，附上最重要的理由。"""
        tagged = BookTagLink.objects.filter(book_id=OuterRef("pk"), tag_id__in=self.tags)
        checks = [
            (Q(genre_id__in=self.preferred), 16, "discovery.match_preferred"),
            (Q(owner_id__in=self.followed), 8, "discovery.match_follow"),
            (Q(owner_id__in=self.authors), 4, "discovery.match_author"),
            (Q(Exists(tagged)), 2, "discovery.match_tag"),
            (Q(genre_id__in=self.genres), 1, "discovery.match_genre"),
        ]
        score = sum(
            Case(When(condition, then=Value(weight)), default=Value(0))
            for condition, weight, _ in checks
        )
        books = books.alias(affinity=score)
        if require_match:
            books = books.filter(affinity__gt=0).annotate(
                recommendation_reason=Case(*(
                    When(condition, then=Value(reason)) for condition, _, reason in checks
                )),
            )
        return books.order_by("-affinity", "-discovery_updated_at", "-pk")
