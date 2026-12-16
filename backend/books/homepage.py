"""首頁內容書列：公開與年齡權限先套用，再取有界的作品集合。

快取只存作品 ID 與分類計數的快照；命中時以當下權限重新查出作品，失去資格的作品不會出現。
"""
from django.db.models import Count, DateTimeField, OuterRef, Subquery
from django.db.models.functions import Coalesce, Greatest

from .age_access import meets_age_requirement
from .catalog_cache import catalog_version, get_snapshot, ordered_by_ids, set_snapshot
from .models import Book, Chapter, Genre


def _visible_books(user):
    return (
        Book.objects.for_age(user).filter(is_public=True, owner__is_active=True)
        .with_published_stats().filter(_done_count__gt=0).select_related("owner", "genre").defer("global_prompt")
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


def _build(user):
    books = _visible_books(user)
    latest_chapter = Chapter.objects.filter(
        book_id=OuterRef("pk"), published_at__isnull=False,
    ).order_by("-published_at").values("published_at")[:1]
    featured = list(books.annotate(discovery_updated_at=Greatest(
        "updated_at", Coalesce(Subquery(latest_chapter, output_field=DateTimeField()), "updated_at"),
    )).order_by("-discovery_updated_at", "-pk")[:8])
    completed = list(books.filter(is_finished=True).order_by("-updated_at", "-pk")[:8])
    long_reads = list(books.filter(_total_words__gt=0).order_by("-_total_words", "-pk")[:5])
    visible = Book.objects.for_age(user).filter(is_public=True, owner__is_active=True).with_published_stats().filter(_done_count__gt=0)
    genre_count = visible.filter(genre_id=OuterRef("pk")).order_by().values("genre_id").annotate(
        n=Count("pk"),
    ).values("n")
    genres = list(Genre.objects.for_age(user).filter(is_active=True).annotate(
        public_count=Coalesce(Subquery(genre_count), 0),
    ))
    return {
        "featured": featured, "completed_books": completed, "long_books": long_reads,
        "home_genres": genres, "featured_authors": _featured_authors(featured, completed),
    }


def home_collections(user):
    key = f"home:{int(meets_age_requirement(user))}"
    version = catalog_version()
    snapshot = get_snapshot(key, version=version)
    if snapshot is None:
        result = _build(user)
        set_snapshot(key, {
            "featured": [book.pk for book in result["featured"]],
            "completed": [book.pk for book in result["completed_books"]],
            "long": [book.pk for book in result["long_books"]],
            "genres": {genre.pk: genre.public_count for genre in result["home_genres"]},
        }, version=version)
        return result
    books = _visible_books(user)
    wanted = list(dict.fromkeys([*snapshot["featured"], *snapshot["completed"], *snapshot["long"]]))
    found = {book.pk: book for book in ordered_by_ids(books, wanted)}
    featured = [found[pk] for pk in snapshot["featured"] if pk in found]
    completed = [found[pk] for pk in snapshot["completed"] if pk in found]
    long_reads = [found[pk] for pk in snapshot["long"] if pk in found]
    genres = list(Genre.objects.for_age(user).filter(is_active=True))
    for genre in genres:
        genre.public_count = snapshot["genres"].get(genre.pk, 0)
    return {
        "featured": featured, "completed_books": completed, "long_books": long_reads,
        "home_genres": genres, "featured_authors": _featured_authors(featured, completed),
    }
