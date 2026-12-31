"""首頁內容書列：公開與年齡權限先套用，再取有界的作品集合。

快取只存作品 ID 與分類計數的快照；命中時以當下權限重新查出作品，失去資格的作品不會出現。
"""
from django.db.models import Count, Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce

from .age_access import meets_age_requirement
from .catalog_cache import catalog_version, get_snapshot, set_snapshot
from .models import Book, Chapter, Genre


def _visible_books(user):
    return (
        Book.objects.listed_for(user).with_published_stats().with_discovery_date()
        .select_related("owner", "genre").defer("global_prompt")
    )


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
    books = _visible_books(user)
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
    found = _visible_books(user).in_bulk(wanted)
    featured, completed, long_reads = (
        [found[pk] for pk in snapshot[row] if pk in found]
        for row in ("featured", "completed", "long")
    )
    genres = list(Genre.objects.for_age(user).filter(is_active=True))
    for genre in genres:
        genre.public_count = snapshot["genres"].get(genre.pk, 0)
    return _collections(featured, completed, long_reads, genres)


def home_collections(user):
    key = f"home:{int(meets_age_requirement(user))}"
    version = catalog_version()
    snapshot = get_snapshot(key, version=version)
    if snapshot is not None:
        return _restore(user, snapshot)
    collections = _build(user)
    set_snapshot(key, _snapshot_of(collections), version=version)
    return collections
