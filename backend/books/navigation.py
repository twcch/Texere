"""探索、作品介紹與閱讀共用的安全返回路徑。"""
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.urls import Resolver404, resolve, reverse

from core.api import clean_id
from core.texts import site_text

from .chapter_publication import published_number
from .models import Book, Chapter


def reader_return_url(value):
    """閱讀來源只接受已知的本站探索、追更與書單頁面。"""
    if not isinstance(value, str) or len(value) > 2000 or not value.startswith("/"):
        return ""
    if "\\" in value or any(ord(char) < 32 for char in value):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme or parsed.netloc or parsed.fragment:
        return ""
    try:
        match = resolve(parsed.path)
    except Resolver404:
        return ""
    if match.view_name not in {
        "books:inbox", "books:home", "books:shelf", "books:reading_library",
        "books:author_detail", "books:reading_list", "books:book_updates",
    }:
        return ""
    return value


def append_journey(url, query):
    """只合併伺服器已驗證的接續欄位；保留原網址的定位片段。"""
    if not query:
        return url
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    params.update(parse_qsl(query))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


@dataclass(frozen=True)
class _ReadingOrigin:
    """訪客原本在讀的作品或章節：回去的連結、連結上的字，以及要繼續帶著走的參數。"""

    url: str
    label: str
    params: dict


def _reading_origin(user, book_id, chapter_id):
    """重新授權網址帶來的作品與章節；已經讀不到的就當作沒有來源。"""
    visible = Book.objects.for_age(user).readable_by(user).filter(pk=book_id)
    if chapter_id:
        number = (
            Chapter.objects.published().filter(pk=chapter_id, book__in=visible)
            .annotate(number=published_number()).values_list("number", flat=True).first()
        )
        if not number:
            return None
        return _ReadingOrigin(
            url=reverse("books:reader_chapter", args=[book_id, number]),
            label=site_text("journey.back_reading"),
            params={"return_book": book_id, "return_chapter": chapter_id},
        )
    if visible.with_published_chapter().exists():
        # 限制級作品沒有公開介紹頁；由 reader 再次檢查資格。
        return _ReadingOrigin(
            url=reverse("books:reader", args=[book_id]),
            label=site_text("journey.back_book"),
            params={"return_book": book_id},
        )
    return None


def journey_context(request, *, seed_book=None, seed_chapter=None):
    """周邊頁只延續白名單探索來源與重新授權的穩定 ID，不保存正文。"""
    source = reader_return_url(request.GET.get("return_to", ""))
    params = {"return_to": source} if source else {}
    book_id = clean_id(request.GET.get("return_book"))
    chapter_id = clean_id(request.GET.get("return_chapter"))
    back = label = ""
    if book_id:
        origin = _reading_origin(request.user, book_id, chapter_id)
        if origin:
            back, label = origin.url, origin.label
            params.update(origin.params)
    elif seed_book:
        # 來源頁已授權的物件只用來建立離開此頁時的參數，不額外查正文。
        params["return_book"] = seed_book.pk
        if seed_chapter:
            params["return_chapter"] = seed_chapter.pk
    if back and source:
        back = append_journey(back, urlencode({"return_to": source}))
    return {
        "journey_query": urlencode(params), "journey_back_url": back, "journey_back_label": label,
        "journey_source_url": source,
    }
