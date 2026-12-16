"""探索、作品介紹與閱讀共用的安全返回路徑。"""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.urls import Resolver404, resolve, reverse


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


def journey_context(request, *, seed_book=None, seed_chapter=None):
    """周邊頁只延續白名單探索來源與重新授權的穩定 ID，不保存正文。"""
    from django.db.models import Q

    from core.api import clean_id
    from core.texts import site_text

    from .models import Book, Chapter

    source = reader_return_url(request.GET.get("return_to", ""))
    params = {"return_to": source} if source else {}
    book_id = clean_id(request.GET.get("return_book"))
    chapter_id = clean_id(request.GET.get("return_chapter"))
    back = label = ""
    if book_id:
        book = Book.objects.for_age(request.user).filter(pk=book_id, owner__is_active=True).filter(
            Q(is_public=True) | Q(owner_id=request.user.pk),
        ).only("pk").first()
        if book:
            published = Chapter.objects.published().filter(book_id=book.pk)
            chapter = published.filter(pk=chapter_id).only("pk", "order").first() if chapter_id else None
            if chapter:
                number = published.filter(order__lte=chapter.order).count()
                back = reverse("books:reader_chapter", args=[book.pk, number])
                params.update(return_book=book.pk, return_chapter=chapter.pk)
                label = site_text("journey.back_reading")
            elif not chapter_id and published.exists():
                # 限制級作品沒有公開介紹頁；由 reader 再次檢查資格。
                back = reverse("books:reader", args=[book.pk])
                params["return_book"] = book.pk
                label = site_text("journey.back_book")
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
