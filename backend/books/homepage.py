"""首頁內容書列：公開與年齡權限先套用，再取有界的作品集合。

快取只存作品 ID 與分類計數的快照；命中時以當下權限重新查出作品，失去資格的作品不會出現。
"""
from threading import Lock

from django.db.models import Case, Count, Exists, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce

from .age_access import meets_age_requirement
from .catalog import public_book_cards
from .catalog_cache import catalog_version, get_snapshot, set_snapshot, snapshots_enabled
from .follow_models import AuthorFollow
from .models import Book, Chapter, Genre
from .reader_models import BookBookmark, ReadingProgress

# 與 LocMemCache 的作用範圍一致，同一行程的兩種分級可各自重建。
_build_locks = (Lock(), Lock())


def recommended_books(user):
    """從最近的閱讀、收藏、追蹤找同作者或同分類的新作品。個人紀錄不進共用快取。"""
    if not user.is_authenticated or not user.is_active:
        return []
    bookmarks = BookBookmark.objects.filter(user=user)
    progress = ReadingProgress.objects.filter(user=user)
    recent = progress.filter(chapter__book_id=F("book_id"), chapter__published_at__isnull=False)
    seeds = list(recent.values_list("book_id", flat=True)[:16])
    seeds += list(bookmarks.values_list("book_id", flat=True)[:16])
    followed = list(AuthorFollow.objects.filter(user=user).values_list("author_id", flat=True)[:16])
    # 作品轉為私人、下架或年齡權限改變後，不再使用其分類與作者。
    sources = Book.objects.listed_for(user).filter(pk__in=seeds).order_by()
    authors, genres = set(), set()
    for owner, genre in sources.values_list("owner_id", "genre_id"):
        authors.add(owner)
        if genre:
            genres.add(genre)
    if not (authors or genres or followed):
        return []
    by_author = Q(owner_id__in=authors)
    by_genre = Q(genre_id__in=genres)
    by_follow = Q(owner_id__in=followed)
    books = (
        public_book_cards(user).filter(by_author | by_genre | by_follow)
        .exclude(owner=user)
        .exclude(pk__in=progress.order_by().values("book_id"))
        .exclude(pk__in=bookmarks.order_by().values("book_id"))
        .alias(affinity=(
            Case(When(by_follow, then=Value(4)), default=Value(0))
            + Case(When(by_author, then=Value(2)), default=Value(0))
            + Case(When(by_genre, then=Value(1)), default=Value(0))
        ))
    )
    return list(books.order_by("-affinity", "-discovery_updated_at", "-pk")[:6])


def _featured_authors(featured, completed):
    # 推薦作者由已展示作品去重；不額外讀取私人作品或虛構追蹤數。
    authors, seen = [], set()
    for book in featured + completed:
        if book.owner_id not in seen:
            seen.add(book.owner_id)
            authors.append({"name": book.author_name, "book": book})
        if len(authors) == 4:
            break
    return authors


def _collections(featured, completed, long_reads, genres):
    return {
        "featured": featured, "completed_books": completed, "long_books": long_reads,
        "home_genres": genres, "featured_authors": _featured_authors(featured, completed),
    }


def _build(user):
    books = public_book_cards(user)
    featured = list(books.order_by("-discovery_updated_at", "-pk")[:8])
    completed = list(books.filter(is_finished=True).order_by("-updated_at", "-pk")[:8])
    has_words = Chapter.objects.published().filter(book_id=OuterRef("pk"), published_word_count__gt=0)
    long_reads = list(books.filter(Exists(has_words)).order_by("-_total_words", "-pk")[:5])
    genre_count = Book.objects.listed_for(user).filter(genre_id=OuterRef("pk")).order_by().values(
        "genre_id",
    ).annotate(n=Count("pk")).values("n")
    genres = list(Genre.objects.for_age(user).filter(is_active=True).annotate(
        public_count=Coalesce(Subquery(genre_count), 0),
    ))
    return _collections(featured, completed, long_reads, genres)


def _snapshot_of(collections):
    return {
        "featured": [book.pk for book in collections["featured"]],
        "completed": [book.pk for book in collections["completed_books"]],
        "long": [book.pk for book in collections["long_books"]],
        "genres": {genre.pk: genre.public_count for genre in collections["home_genres"]},
    }


def _restore(user, snapshot):
    """照快照的順序，以當下權限重新查出作品；已經失去資格的就不在結果裡。"""
    wanted = list(dict.fromkeys([*snapshot["featured"], *snapshot["completed"], *snapshot["long"]]))
    found = public_book_cards(user).in_bulk(wanted)
    featured, completed, long_reads = (
        [found[pk] for pk in snapshot[row] if pk in found]
        for row in ("featured", "completed", "long")
    )
    genres = list(Genre.objects.for_age(user).filter(is_active=True))
    for genre in genres:
        genre.public_count = snapshot["genres"].get(genre.pk, 0)
    return _collections(featured, completed, long_reads, genres)


def home_collections(user):
    if not snapshots_enabled():
        return _build(user)
    group = int(meets_age_requirement(user))
    key = f"home:{group}"
    snapshot = get_snapshot(key)
    if snapshot is None:
        with _build_locks[group]:
            # 等待期間可能已有人完成重建或發布新章，取得鎖後必須重讀版本。
            version = catalog_version()
            snapshot = get_snapshot(key, version=version)
            if snapshot is None:
                collections = _build(user)
                set_snapshot(key, _snapshot_of(collections), version=version)
                return collections
    # 每次請求都重查當下可見作品，這些讀取不互相阻塞。
    return _restore(user, snapshot)
