"""訪客可存取內容的 robots.txt 與分段 sitemap；不載入稿件正文。"""
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode
from xml.etree import ElementTree

from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Count, Exists, Max, OuterRef, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_safe

from books.models import Chapter, Genre

from .seo_policy import (
    public_books,
    public_catalog_books,
    public_chapters,
)
from .seo_urls_helpers import absolute_url, indexing_enabled

SITEMAP_PAGE_SIZE = 5000
SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
SITEMAP_SECTIONS = ("static", "books", "chapters", "genres")


@dataclass(frozen=True)
class _Entry:
    path: str
    lastmod: datetime | None = None


class _QueryItems:
    """Paginator 只計數與讀取本頁；不把全站資料轉成 Python list。"""

    ordered = True

    def __init__(self, queryset, entry):
        self.queryset = queryset
        self.entry = entry

    def count(self):
        return self.queryset.count()

    def __getitem__(self, item):
        return [self.entry(row) for row in self.queryset[item]]


def _section_items(section):
    if section == "static":
        entries = [_Entry(reverse("books:home"))]
        if public_catalog_books().exists():
            entries.append(_Entry(reverse("books:shelf")))
        # 首頁與書櫃沒有可靠的頁面更新時間，省略 lastmod。
        return entries
    if section == "books":
        completed = (
            Chapter.objects.published().filter(book_id=OuterRef("pk"))
            .order_by().values("book_id").annotate(value=Max("published_at")).values("value")
        )
        books = (
            public_books().annotate(
                _seo_lastmod=Greatest("updated_at", Coalesce(Subquery(completed), "updated_at")),
            ).order_by("pk").values("pk", "_seo_lastmod")
        )
        return _QueryItems(
            books, lambda row: _Entry(reverse("books:book_detail", args=[row["pk"]]), row["_seo_lastmod"]),
        )
    if section == "chapters":
        # 閱讀網址使用全部已發布章節的序號，包含舊空章；不能用稀疏的 raw order，
        # 也不能只在有正文的章節內重新編號，否則會指到不同的正文。
        completed_rank = (
            Chapter.objects.published().filter(
                book_id=OuterRef("book_id"), order__lte=OuterRef("order"),
            ).order_by().values("book_id").annotate(value=Count("pk")).values("value")
        )
        chapters = (
            public_chapters().annotate(_seo_order=Subquery(completed_rank))
            .order_by("book_id", "order", "pk").values("book_id", "_seo_order", "published_at")
        )
        return _QueryItems(chapters, lambda row: _Entry(
            reverse("books:reader_chapter", args=[row["book_id"], row["_seo_order"]]), row["published_at"],
        ))
    if section == "genres":
        categorized = public_catalog_books().filter(genre_id=OuterRef("pk"))
        genres = (
            Genre.objects.filter(is_active=True).exclude(pk__in=Genre.objects.age_restricted().values("pk"))
            .filter(Exists(categorized)).order_by("pk").values("name")
        )
        return _QueryItems(genres, lambda row: _Entry(
            reverse("books:shelf") + "?" + urlencode({"genre": row["name"]}),
        ))
    raise Http404


def _xml_response(root):
    content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    response = HttpResponse(content, content_type="application/xml; charset=utf-8")
    # Sitemap 本身不作為搜尋結果；Google 仍可讀取 XML 中的公開內容網址。
    response["X-Robots-Tag"] = "noindex"
    response["Cache-Control"] = "no-cache"
    return response


@require_safe
def robots_txt(request):
    lines = ["User-agent: *"]
    if indexing_enabled(request):
        lines.extend(("Disallow: /api/", "Disallow: /admin/", "Allow: /static/"))
        lines.append("Sitemap: " + absolute_url(request, reverse("seo:sitemap_index")))
    else:
        lines.append("Disallow: /")
    response = HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")
    response["X-Robots-Tag"] = "noindex"
    response["Cache-Control"] = "no-cache"
    return response


@require_safe
def sitemap_index(request):
    root = ElementTree.Element("sitemapindex", xmlns=SITEMAP_NAMESPACE)
    for section in SITEMAP_SECTIONS:
        paginator = Paginator(_section_items(section), SITEMAP_PAGE_SIZE)
        if not paginator.count:
            continue
        for number in paginator.page_range:
            path = reverse("seo:sitemap_section", args=[section])
            if number > 1:
                path += f"?p={number}"
            item = ElementTree.SubElement(root, "sitemap")
            ElementTree.SubElement(item, "loc").text = absolute_url(request, path)
    return _xml_response(root)


@require_safe
def sitemap_section(request, section):
    if section not in SITEMAP_SECTIONS:
        raise Http404
    paginator = Paginator(_section_items(section), SITEMAP_PAGE_SIZE)
    try:
        page = paginator.page(request.GET.get("p", "1"))
    except (PageNotAnInteger, EmptyPage) as error:
        raise Http404 from error
    root = ElementTree.Element("urlset", xmlns=SITEMAP_NAMESPACE)
    for entry in page.object_list:
        item = ElementTree.SubElement(root, "url")
        ElementTree.SubElement(item, "loc").text = absolute_url(request, entry.path)
        if entry.lastmod is not None:
            ElementTree.SubElement(item, "lastmod").text = entry.lastmod.isoformat()
    return _xml_response(root)
