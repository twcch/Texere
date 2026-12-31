"""依正式頁面內容決定廣告資格；同一請求只讀一次設定與版位。"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from books.age_access import genre_is_restricted

from .models import AdPlacement, AdSenseConfiguration


@dataclass(frozen=True)
class SlotAd:
    """一個版位交給模板的白名單參數。"""

    slot: str
    name: str
    attributes: list[tuple[str, str]]
    style: str
    show_desktop: bool
    show_mobile: bool
    preview: bool = False


@dataclass
class PageAds:
    """整頁的廣告狀態：要不要放網站驗證、要不要載入 Google 腳本，以及各版位的內容。"""

    publisher_id: str = ""
    load_ads: bool = False
    verify: bool = False
    placements: dict[str, SlotAd] = field(default_factory=dict)


def _suits_ads(book) -> bool:
    return book.is_public and not genre_is_restricted(book.genre)


def _public_books(books):
    return bool(books) and all(_suits_ads(book) for book in books)


def _home_qualifies(context) -> bool:
    books = (
        list(context.get("featured", ()))
        + list(context.get("completed_books", ()))
        + list(context.get("long_books", ()))
    )
    resume = context.get("resume_book")
    return bool(_public_books(books) and (not resume or _suits_ads(resume)))


def _shelf_qualifies(context) -> bool:
    return _public_books(list(context.get("books", ())))


def _reader_qualifies(context) -> bool:
    book, chapter = context.get("book"), context.get("chapter")
    return bool(
        book and chapter and _suits_ads(book)
        and chapter.published_at and chapter.content.strip()
    )


@dataclass(frozen=True)
class _AdPage:
    """可以放廣告的一種頁面：有哪些版位，以及這一次載入的內容夠不夠格。"""

    slots: tuple[str, ...]
    qualifies: Callable[[Mapping], bool]


_READER_PAGE = _AdPage(("reader_sidebar", "reader_end"), _reader_qualifies)
_AD_PAGES = {
    "home": _AdPage(("home_banner", "home_sidebar", "home_feed"), _home_qualifies),
    "shelf": _AdPage(("shelf_banner", "shelf_footer"), _shelf_qualifies),
    "reader": _READER_PAGE,
    "reader_chapter": _READER_PAGE,
}
# 網站驗證 meta 只放在這兩頁；頁面上沒有任何廣告時也照放。
_VERIFICATION_PAGES = ("home", "shelf")


def _books_page(request):
    """GET 請求所在的 books 頁面名稱；其他請求不算頁面，回 None。"""
    match = getattr(request, "resolver_match", None)
    if not match or request.method != "GET" or match.namespace != "books":
        return None
    return match.url_name


def page_slots(context):
    """只使用 view 已授權及載入的內容；不另外查詢資源或重複讀正文。"""
    page = _AD_PAGES.get(_books_page(context.get("request")))
    if page is None or not page.qualifies(context):
        return ()
    return page.slots


def _staff_preview_requested(request) -> bool:
    """網址帶 ?ad_preview=1，而且是看得到廣告版位設定的站方人員。"""
    if request.GET.get("ad_preview") != "1":
        return False
    user = getattr(request, "user", None)
    return bool(
        user and user.is_active and user.is_staff
        and user.has_perm("advertising.view_adplacement")
    )


def _preview_placements(slots) -> dict[str, SlotAd]:
    """版位示意：停用或還沒貼代碼的版位也畫出來，但不帶任何會向 Google 發請求的參數。"""
    stored = {item.slot: item for item in AdPlacement.objects.filter(slot__in=slots)}
    previews = {}
    for slot in slots:
        item = stored.get(slot)
        previews[slot] = SlotAd(
            slot=slot,
            name=item.name if item else AdPlacement.Slot(slot).label,
            attributes=[],
            style="display:block",
            show_desktop=item.show_desktop if item else True,
            show_mobile=item.show_mobile if item else True,
            preview=True,
        )
    return previews


def _live_placements(slots, publisher) -> dict[str, SlotAd]:
    """真的要出廣告的版位：已啟用、至少開一種裝置，代碼解析得出且屬於同一個發布者。"""
    live = {}
    for placement in AdPlacement.objects.filter(enabled=True, slot__in=slots):
        if not placement.show_desktop and not placement.show_mobile:
            continue
        unit = placement.parsed_unit()
        if not unit or unit["client"] != publisher:
            continue
        live[placement.slot] = SlotAd(
            slot=placement.slot,
            name=placement.name,
            attributes=[
                ("data-ad-client", unit["client"]),
                ("data-ad-slot", unit["ad_slot"]),
                *unit["attributes"],
            ],
            style=unit["style"],
            show_desktop=placement.show_desktop,
            show_mobile=placement.show_mobile,
        )
    return live


def _fill(ads: PageAds, request, context) -> None:
    """一關一關放行：是廣告頁、網站代碼驗證得過、全站有開，最後才輪到各版位。

    站方預覽走在最前面，連設定都不讀——版位還沒設定好時也要看得到位置。
    """
    slots = page_slots(context)
    verify_page = _books_page(request) in _VERIFICATION_PAGES
    if not slots and not verify_page:
        return
    if slots and _staff_preview_requested(request):
        ads.placements.update(_preview_placements(slots))
        return
    config = AdSenseConfiguration.get()
    publisher = config.verified_publisher() if config else ""
    if not publisher:
        return
    ads.publisher_id, ads.verify = publisher, verify_page
    if not config.enabled or not slots:
        return
    ads.placements.update(_live_placements(slots, publisher))
    ads.load_ads = bool(ads.placements)
    request.adsense_active = ads.load_ads


def prepare_ads(context) -> PageAds:
    """產生白名單參數，不把後台原始代碼交給瀏覽器執行。"""
    request = context.get("request")
    if request is None:
        return PageAds()
    if not hasattr(request, "_adsense_context"):
        # base 模板與每個版位都會來問一次；結果掛在 request 上，整個請求只算一次。
        request._adsense_context = PageAds()
        request.adsense_active = False
        _fill(request._adsense_context, request, context)
    return request._adsense_context
