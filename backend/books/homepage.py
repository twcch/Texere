"""首頁內容書列：公開與年齡權限先套用，再取有界的作品集合。

快取只存作品 ID 與分類計數的快照；命中時以當下權限重新查出作品，失去資格的作品不會出現。
"""
from threading import Lock

from django.db.models import Count, Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce

from .age_access import meets_age_requirement
from .catalog import public_book_cards
from .catalog_cache import catalog_version, get_snapshot, set_snapshot, snapshots_enabled
from .models import Book, Chapter, Genre
from .reader_models import BookBookmark, ReadingProgress
from .recommendations import ReadingTaste

# 與 LocMemCache 的作用範圍一致，同一行程的兩種分級可各自重建。
_build_locks = (Lock(), Lock())


def recommended_books(user, taste=None):
    """不推薦自己、已讀或已收藏的作品。"""
    taste = taste or ReadingTaste.for_user(user)
    if not taste.active:
        return []
    books = (
        public_book_cards(user).exclude(owner=user)
        .exclude(pk__in=ReadingProgress.objects.filter(user=user).order_by().values("book_id"))
        .exclude(pk__in=BookBookmark.objects.filter(user=user).order_by().values("book_id"))
    )
    return list(taste.rank(books, require_match=True)[:6])


def member_collections(user):
    """先重建公開書列，再套用個人排序。字數排行仍以字數為準。"""
    collections = home_collections(user)
    taste = ReadingTaste.for_user(user)
    if taste.active:
        for key in ("featured", "completed_books"):
            collections[key].sort(key=taste.priority, reverse=True)
        collections["home_genres"].sort(
            key=lambda genre: (genre.pk in taste.preferred, genre.pk in taste.genres), reverse=True,
        )
        collections["featured_authors"] = _featured_authors(
            collections["featured"], collections["completed_books"],
        )
    return {**collections, "reading_taste": taste, "recommended_books": recommended_books(user, taste)}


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
