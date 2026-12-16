"""搜尋索引只使用匿名訪客可見的內容，與會員身分無關。"""
from django.db.models import Exists, OuterRef

from books.age_access import genre_is_restricted
from books.models import Book, Chapter, Genre


def book_is_public(book):
    return bool(book and book.is_public and book.owner.is_active and not genre_is_restricted(book.genre))


def public_catalog_books():
    published = Chapter.objects.published().filter(book_id=OuterRef("pk"))
    return Book.objects.filter(is_public=True, owner__is_active=True).exclude(
        genre_id__in=Genre.objects.age_restricted().values("pk"),
    ).filter(Exists(published))


def public_books():
    return public_catalog_books()


def public_chapters():
    return Chapter.objects.published().filter(
        book_id__in=public_books().values("pk"),
    ).exclude(published_content__regex=r"^\s*$")
