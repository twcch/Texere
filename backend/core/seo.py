"""由已授權的頁面 context 組成 metadata；不額外查詢正文或會員資料。"""
import json
import re
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.html import strip_tags

from .media import COVER_SIZE
from .seo_policy import book_is_public
from .seo_urls_helpers import absolute_url, indexing_enabled
from .texts import site_text

SOCIAL_COVER_SIZE = (1200, 630)   # static/images/social-cover.png
INDEX_ROBOTS = "index, follow, max-image-preview:large"
NOINDEX_ROBOTS = "noindex, follow"


def summary(value, limit=160):
    text = re.sub(r"\s+", " ", strip_tags(str(value or ""))).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def json_ld(value):
    # HTML parser 會在 JSON 字串中辨認 </script>；必須使用 JSON Unicode escapes。
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c",
    ).replace(">", "\\u003e").replace("&", "\\u0026")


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


def _book_schema(request, book):
    url = absolute_url(request, reverse("books:book_detail", args=[book.pk]))
    result = {"@type": "Book", "@id": url + "#book", "url": url, "name": book.title,
              "author": _person(request, book.owner), "inLanguage": "zh-Hant",
              "description": summary(book.blurb) or site_text("seo.book_description", title=book.title, author=book.author_name)}
    if book.genre:
        result["genre"] = book.genre.name
    return result


def prepare_seo(context):
    request = context.get("request")
    if request is None:
        return {"robots": NOINDEX_ROBOTS}
    cached = getattr(request, "_seo_context", None)
    if cached is not None:
        return cached
    site = context.get("site_config", {})
    brand = " ".join(filter(None, [site.get("site_name", ""), site.get("site_name_latin", "")])) or "Texere"
    default_description = summary(site_text("seo.default_description"))
    result = {"title": "", "description": default_description, "robots": NOINDEX_ROBOTS,
              "canonical": "", "public": False, "indexable": False, "schema": ""}
    match = getattr(request, "resolver_match", None)
    name = match.view_name if match else ""
    title, description, path, indexable, nodes, crumbs = "", default_description, request.path, False, [], []
    home = reverse("books:home")
    shelf = reverse("books:shelf")
    crumbs.append((site.get("site_name") or brand, home))
    eligible = request.method in {"GET", "HEAD"}

    if name == "books:home":
        title = site_text("seo.home_title")
        path, indexable = home, True
        nodes.append({"@type": "WebSite", "@id": absolute_url(request, home) + "#website",
                      "url": absolute_url(request, home), "name": site.get("site_name") or brand,
                      "alternateName": site.get("site_name_latin") or brand, "inLanguage": "zh-Hant"})
    elif name == "books:shelf":
        genre = context.get("current_genre", "")
        query, state = (context.get(key, "") for key in ("search_query", "current_state"))
        sort = context.get("current_sort", "updated")
        tag, exclude_tag = (context.get(key, "") for key in ("current_tag", "current_exclude_tag"))
        values = {"genre": genre, "q": query, "state": state,
                  "tag": tag, "exclude_tag": exclude_tag,
                  "sort": sort if sort != "updated" else ""}
        path = _with_query(shelf, _page_parameters(context, values))
        title = site_text("seo.genre_title", genre=genre) if genre else site_text("nav.shelf")
        description = site_text("seo.shelf_description")
        # 只有單一公開分類可索引；任意搜尋／排序／組合條件避免大量重複網址。
        page = context.get("page_obj")
        books = list(context.get("books", []))
        indexable = bool(page and page.paginator.count and not any([query, state, tag, exclude_tag, sort != "updated"]))
        indexable = indexable and all(book_is_public(book) for book in books)
        if genre:
            indexable = indexable and any(item.name == genre and not item.is_age_restricted
                                         for item in context.get("genres", []))
        crumbs.append((site_text("nav.shelf"), shelf))
        if genre:
            crumbs.append((genre, path))
        items = [{"@type": "ListItem", "position": i, "name": book.title,
                  "url": absolute_url(request, reverse("books:book_detail", args=[book.pk]))}
                 for i, book in enumerate(books, start=page.start_index() if books and page else 1)
                 if book_is_public(book) and book.done_count]
        nodes.append({"@type": "ItemList", "itemListElement": items})
    elif name in {"books:reader", "books:reader_chapter", "books:book_detail"}:
        book, chapter = context.get("book"), context.get("chapter")
        if book_is_public(book):
            overview = reverse("books:book_detail", args=[book.pk])
            crumbs.extend([(site_text("nav.shelf"), shelf), (book.title, overview)])
            if name == "books:book_detail":
                path, title, indexable = overview, book.title, bool(context.get("chapters"))
                description = summary(book.blurb) or site_text("seo.book_description", title=book.title, author=book.author_name)
                nodes.append(_book_schema(request, book))
            elif chapter and chapter.published_at and chapter.content.strip():
                path = reverse("books:reader_chapter", args=[book.pk, context.get("current", 1)])
                title = f"{book.title}｜{chapter.title}"
                description = summary(chapter.content)
                indexable = True
                crumbs.append((chapter.title, path))
                nodes.append({"@type": "Chapter", "name": chapter.title,
                              "url": absolute_url(request, path), "inLanguage": "zh-Hant",
                              "author": _person(request, book.owner), "dateModified": chapter.updated_at.isoformat(),
                              "isPartOf": _book_schema(request, book)})

    if title and eligible:
        canonical = absolute_url(request, path)
        page = context.get("page_obj")
        if page is not None and page.number > 1:
            title += "｜" + site_text("seo.page_number", n=page.number)
        image, image_size, image_alt = (
            absolute_url(request, "/static/images/social-cover.png"), SOCIAL_COVER_SIZE, site_text("seo.image_alt"),
        )
        book_for_image = context.get("book") if name in {"books:book_detail", "books:reader", "books:reader_chapter"} else None
        if book_for_image is not None and getattr(book_for_image, "cover_image", None):
            # 作者上傳的封面才是作品自己的圖；圖庫插畫與全站分享圖一樣是通用素材。
            image, image_size, image_alt = (
                absolute_url(request, book_for_image.cover_image.url), COVER_SIZE, book_for_image.title,
            )
        result.update(title=f"{summary(title, 100)} — {brand}", description=summary(description), canonical=canonical,
                      public=True, image=image, image_alt=image_alt,
                      image_width=image_size[0], image_height=image_size[1])
        is_indexable = bool(indexable and indexing_enabled(request) and "ad_preview" not in request.GET)
        result.update(indexable=is_indexable, robots=INDEX_ROBOTS if is_indexable else NOINDEX_ROBOTS)
        if indexable:
            nodes.append({"@type": "WebPage" if name in {"books:book_detail", "books:reader", "books:reader_chapter"} else "CollectionPage",
                          "@id": canonical + "#page", "url": canonical, "name": result["title"],
                          "description": result["description"], "inLanguage": "zh-Hant"})
            nodes.append({"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": i, "name": label, "item": absolute_url(request, url)}
                for i, (label, url) in enumerate(crumbs, 1)
            ]})
            result["schema"] = json_ld({"@context": "https://schema.org", "@graph": nodes})
    request.seo_indexable = result["indexable"]
    request._seo_context = result
    return result
