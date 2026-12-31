"""由已授權的頁面 context 組成 metadata；不額外查詢正文或會員資料。

每一種公開頁面各有一個函式，只決定自己的標題、描述、canonical、能否索引與結構化資料；
分頁標題、分享圖、robots 與麵包屑由 prepare_seo 統一補上。不在 _PAGE_BUILDERS 的頁面一律 noindex。
"""
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.html import strip_tags

from .media import COVER_SIZE
from .seo_policy import book_is_public
from .seo_urls_helpers import absolute_url, indexing_enabled
from .texts import site_text

SOCIAL_COVER_PATH = "/static/images/social-cover.png"
SOCIAL_COVER_SIZE = (1200, 630)
INDEX_ROBOTS = "index, follow, max-image-preview:large"
NOINDEX_ROBOTS = "noindex, follow"
SCHEMA_LANGUAGE = "zh-Hant"


def summary(value, limit=160):
    text = re.sub(r"\s+", " ", strip_tags(str(value or ""))).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def json_ld(value):
    # HTML parser 會在 JSON 字串中辨認 </script>；必須使用 JSON Unicode escapes。
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c",
    ).replace(">", "\\u003e").replace("&", "\\u0026")


@dataclass(frozen=True)
class _Site:
    """每一頁共用的全站資料；後台把站名留空時退回品牌字樣。"""

    name: str          # 麵包屑第一層與 WebSite 的名稱
    latin: str         # WebSite 的別名
    brand: str         # 接在每個標題後面
    description: str   # 頁面沒有自己的描述時使用

    @classmethod
    def from_context(cls, context):
        config = context.get("site_config", {})
        name, latin = config.get("site_name", ""), config.get("site_name_latin", "")
        brand = " ".join(filter(None, [name, latin])) or "Texere"
        return cls(name or brand, latin or brand, brand,
                   summary(site_text("seo.default_description")))


@dataclass(frozen=True)
class _Page:
    """一個公開頁面自己決定的部分；其餘由 _public_metadata 補齊。"""

    title: str
    path: str                                    # canonical 用的站內路徑
    indexable: bool
    description: str | None = None               # None：沿用全站預設描述
    schema_type: str = "CollectionPage"
    nodes: list = field(default_factory=list)    # 這一頁自己的 schema.org 節點
    crumbs: list = field(default_factory=list)   # 首頁之後的麵包屑：（名稱, 站內路徑）
    book: object = None                          # 作品頁與閱讀頁才有；分享圖優先用它的封面


def _person(request, user):
    return {"@type": "Person", "name": user.author_name,
            "url": absolute_url(request, reverse("books:author_detail", args=[user.pk]))}


def _page_parameters(context, values=None):
    params = {key: value for key, value in (values or {}).items() if value}
    page = context.get("page_obj")
    if page is not None and page.number > 1:
        params["page"] = page.number
    return params


def _with_query(path, values):
    return path + ("?" + urlencode(values) if values else "")


def _book_description(book):
    return summary(book.blurb) or site_text(
        "seo.book_description", title=book.title, author=book.author_name,
    )


def _book_schema(request, book):
    url = absolute_url(request, reverse("books:book_detail", args=[book.pk]))
    result = {"@type": "Book", "@id": url + "#book", "url": url, "name": book.title,
              "author": _person(request, book.owner), "inLanguage": SCHEMA_LANGUAGE,
              "description": _book_description(book)}
    if book.genre:
        result["genre"] = book.genre.name
    return result


def _book_crumbs(book):
    return [(site_text("nav.shelf"), reverse("books:shelf")),
            (book.title, reverse("books:book_detail", args=[book.pk]))]


def _home_page(request, context, site):
    home = reverse("books:home")
    url = absolute_url(request, home)
    return _Page(
        title=site_text("seo.home_title"), path=home, indexable=True,
        nodes=[{"@type": "WebSite", "@id": url + "#website", "url": url, "name": site.name,
                "alternateName": site.latin, "inLanguage": SCHEMA_LANGUAGE}],
    )


def _shelf_page(request, context, site):
    shelf = reverse("books:shelf")
    genre = context.get("current_genre", "")
    query, state = (context.get(key, "") for key in ("search_query", "current_state"))
    tag, exclude_tag = (context.get(key, "") for key in ("current_tag", "current_exclude_tag"))
    sort = context.get("current_sort", "updated")
    custom_sort = sort != "updated"
    path = _with_query(shelf, _page_parameters(context, {
        "genre": genre, "q": query, "state": state, "tag": tag, "exclude_tag": exclude_tag,
        "sort": sort if custom_sort else "",
    }))
    page_obj = context.get("page_obj")
    books = list(context.get("books", []))
    # 只有單一公開分類可索引；任意搜尋／排序／組合條件避免大量重複網址。
    indexable = bool(page_obj and page_obj.paginator.count
                     and not any([query, state, tag, exclude_tag, custom_sort]))
    indexable = indexable and all(book_is_public(book) for book in books)
    if genre:
        indexable = indexable and any(
            item.name == genre and not item.is_age_restricted
            for item in context.get("genres", [])
        )
    crumbs = [(site_text("nav.shelf"), shelf)]
    if genre:
        crumbs.append((genre, path))
    return _Page(
        title=site_text("seo.genre_title", genre=genre) if genre else site_text("nav.shelf"),
        description=site_text("seo.shelf_description"),
        path=path, indexable=indexable, crumbs=crumbs,
        nodes=[_book_list(request, books, page_obj)],
    )


def _book_list(request, books, page_obj):
    """書櫃這一頁的作品清單；位置沿用整份清單的序號，被略過的作品不補位。"""
    first = page_obj.start_index() if books and page_obj else 1
    return {"@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": position, "name": book.title,
         "url": absolute_url(request, reverse("books:book_detail", args=[book.pk]))}
        for position, book in enumerate(books, start=first)
        if book_is_public(book) and book.done_count
    ]}


def _book_page(request, context, site):
    book = context.get("book")
    if not book_is_public(book):
        return None
    return _Page(
        title=book.title, path=reverse("books:book_detail", args=[book.pk]),
        indexable=bool(context.get("chapters")), description=_book_description(book),
        schema_type="WebPage", nodes=[_book_schema(request, book)],
        crumbs=_book_crumbs(book), book=book,
    )


def _chapter_page(request, context, site):
    book, chapter = context.get("book"), context.get("chapter")
    if not book_is_public(book):
        return None
    if not (chapter and chapter.published_at and chapter.content.strip()):
        return None
    path = reverse("books:reader_chapter", args=[book.pk, context.get("current", 1)])
    return _Page(
        title=f"{book.title}｜{chapter.title}", path=path, indexable=True,
        description=summary(chapter.content), schema_type="WebPage",
        nodes=[{"@type": "Chapter", "name": chapter.title,
                "url": absolute_url(request, path), "inLanguage": SCHEMA_LANGUAGE,
                "author": _person(request, book.owner),
                "dateModified": chapter.updated_at.isoformat(),
                "isPartOf": _book_schema(request, book)}],
        crumbs=[*_book_crumbs(book), (chapter.title, path)], book=book,
    )


_PAGE_BUILDERS = {
    "books:home": _home_page,
    "books:shelf": _shelf_page,
    "books:book_detail": _book_page,
    "books:reader": _chapter_page,
    "books:reader_chapter": _chapter_page,
}


def _page_title(page, context):
    page_obj = context.get("page_obj")
    if page_obj is not None and page_obj.number > 1:
        return page.title + "｜" + site_text("seo.page_number", n=page_obj.number)
    return page.title


def _share_image(request, book):
    if book is not None and getattr(book, "cover_image", None):
        # 作者上傳的封面才是作品自己的圖；圖庫插畫與全站分享圖一樣是通用素材。
        url, size, alt = book.cover_image.url, COVER_SIZE, book.title
    else:
        url, size, alt = SOCIAL_COVER_PATH, SOCIAL_COVER_SIZE, site_text("seo.image_alt")
    return {"image": absolute_url(request, url), "image_alt": alt,
            "image_width": size[0], "image_height": size[1]}


def _breadcrumbs(request, crumbs):
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": position, "name": label,
         "item": absolute_url(request, url)}
        for position, (label, url) in enumerate(crumbs, 1)
    ]}


def _structured_data(request, site, page, metadata):
    canonical = metadata["canonical"]
    return json_ld({"@context": "https://schema.org", "@graph": [
        *page.nodes,
        {"@type": page.schema_type, "@id": canonical + "#page", "url": canonical,
         "name": metadata["title"], "description": metadata["description"],
         "inLanguage": SCHEMA_LANGUAGE},
        _breadcrumbs(request, [(site.name, reverse("books:home")), *page.crumbs]),
    ]})


def _public_metadata(request, context, site, page):
    """公開頁面共用的部分：canonical、分頁標題、分享圖、robots 與結構化資料。"""
    description = site.description if page.description is None else page.description
    indexable = bool(
        page.indexable and indexing_enabled(request) and "ad_preview" not in request.GET
    )
    metadata = {
        "title": f"{summary(_page_title(page, context), 100)} — {site.brand}",
        "description": summary(description),
        "canonical": absolute_url(request, page.path),
        "public": True,
        **_share_image(request, page.book),
        "indexable": indexable,
        "robots": INDEX_ROBOTS if indexable else NOINDEX_ROBOTS,
    }
    # 看的是頁面本身的條件，不是上面的 indexable：關閉收錄或預覽廣告的回應仍帶結構化資料。
    if page.indexable:
        metadata["schema"] = _structured_data(request, site, page, metadata)
    return metadata


def prepare_seo(context):
    request = context.get("request")
    if request is None:
        return {"robots": NOINDEX_ROBOTS}
    cached = getattr(request, "_seo_context", None)
    if cached is not None:
        return cached
    site = _Site.from_context(context)
    result = {"title": "", "description": site.description, "robots": NOINDEX_ROBOTS,
              "canonical": "", "public": False, "indexable": False, "schema": ""}
    match = getattr(request, "resolver_match", None)
    build = _PAGE_BUILDERS.get(match.view_name if match else "")
    page = build(request, context, site) if build else None
    # 沒有標題（例如後台把文案清空）的頁面當成非公開頁面處理。
    if page is not None and page.title and request.method in {"GET", "HEAD"}:
        result.update(_public_metadata(request, context, site, page))
    request.seo_indexable = result["indexable"]
    request._seo_context = result
    return result
