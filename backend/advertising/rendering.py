"""依正式頁面內容決定廣告資格；同一請求只讀一次設定與版位。"""
from django.core.exceptions import ValidationError

from books.age_access import genre_is_restricted

from .models import AdPlacement, AdSenseConfiguration
from .parser import parse_site_code, parse_unit_code

PAGE_SLOTS = {
    "home": ("home_banner", "home_sidebar", "home_feed"),
    "shelf": ("shelf_banner", "shelf_footer"),
    "reader": ("reader_sidebar", "reader_end"),
    "reader_chapter": ("reader_sidebar", "reader_end"),
}


def _public_books(books):
    return bool(books) and all(book.is_public and not genre_is_restricted(book.genre) for book in books)


def page_slots(context):
    """只使用 view 已授權及載入的內容；不另外查詢資源或重複讀正文。"""
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    if not match or request.method != "GET":
        return ()
    name, namespace = match.url_name, match.namespace
    if namespace == "books":
        if name == "home":
            books = list(context.get("featured", ())) + list(context.get("completed_books", ())) + list(context.get("long_books", ()))
            resume = context.get("resume_book")
            if _public_books(books) and (not resume or (resume.is_public and not genre_is_restricted(resume.genre))):
                return PAGE_SLOTS[name]
        elif name == "shelf":
            if _public_books(list(context.get("books", ()))):
                return PAGE_SLOTS[name]
        elif name in ("reader", "reader_chapter"):
            book, chapter = context.get("book"), context.get("chapter")
            if (book and chapter and book.is_public and not genre_is_restricted(book.genre)
                    and chapter.published_at and chapter.content.strip()):
                return PAGE_SLOTS[name]
    return ()


def prepare_ads(context):
    """產生白名單參數，不把後台原始代碼交給瀏覽器執行。"""
    request = context.get("request")
    if request is None:
        return {"publisher_id": "", "load_ads": False, "verify": False, "placements": {}}
    if hasattr(request, "_adsense_context"):
        return request._adsense_context
    result = {"publisher_id": "", "load_ads": False, "verify": False, "placements": {}}
    request._adsense_context = result
    request.adsense_active = False
    slots = page_slots(context)
    match = getattr(request, "resolver_match", None)
    verify_page = bool(match and match.namespace == "books" and match.url_name in ("home", "shelf") and request.method == "GET")
    if not slots and not verify_page:
        return result
    user = getattr(request, "user", None)
    if (slots and request.GET.get("ad_preview") == "1" and user and user.is_active
            and user.is_staff and user.has_perm("advertising.view_adplacement")):
        placements = {item.slot: item for item in AdPlacement.objects.filter(slot__in=slots)}
        for slot in slots:
            item = placements.get(slot)
            result["placements"][slot] = {
                "slot": slot, "name": item.name if item else AdPlacement.Slot(slot).label,
                "preview": True, "style": "display:block", "attributes": [],
                "show_desktop": item.show_desktop if item else True,
                "show_mobile": item.show_mobile if item else True,
            }
        return result
    config = AdSenseConfiguration.get()
    if config is None or not config.site_code:
        return result
    try:
        publisher = parse_site_code(config.site_code)
    except ValidationError:
        return result
    if not publisher or publisher != config.publisher_id:
        return result
    result.update(publisher_id=publisher, verify=verify_page)
    if not config.enabled or not slots:
        return result
    for placement in AdPlacement.objects.filter(enabled=True, slot__in=slots):
        if not placement.show_desktop and not placement.show_mobile:
            continue
        try:
            parsed = parse_unit_code(placement.code)
        except ValidationError:
            continue
        if not parsed or parsed["client"] != publisher:
            continue
        result["placements"][placement.slot] = {
            "slot": placement.slot, "name": placement.name,
            "attributes": [("data-ad-client", parsed["client"]), ("data-ad-slot", parsed["ad_slot"]), *parsed["attributes"]],
            "style": parsed["style"], "show_desktop": placement.show_desktop,
            "show_mobile": placement.show_mobile,
        }
    result["load_ads"] = bool(result["placements"])
    request.adsense_active = result["load_ads"]
    return result
