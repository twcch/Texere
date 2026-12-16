"""全站共用的錯誤頁與健康檢查。"""
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import defaults as error_views
from django.views.decorators.http import require_GET

from .defaults import DEFAULT_SITE_TEXTS
from .models import SiteText
from .texts import site_text

ERROR_PAGE_KEYS = {
    400: ("errors.page_400_title", "errors.page_400_body"),
    403: ("errors.page_403_title", "errors.page_403_body"),
    404: ("errors.page_404_title", "errors.page_404_body"),
    500: ("errors.page_500_title", "errors.page_500_body"),
}


def _error_page(request, status, exception=None):
    """公開錯誤頁也使用後台文案；資料庫故障時仍能提供安全的錯誤頁。"""
    if request.path.startswith(reverse("admin:index")):
        handler = {
            400: error_views.bad_request,
            403: error_views.permission_denied,
            404: error_views.page_not_found,
            500: error_views.server_error,
        }[status]
        return handler(request) if status == 500 else handler(request, exception)
    try:
        texts = SiteText.all_texts()
    except DatabaseError:
        texts = {}
    title_key, body_key = ERROR_PAGE_KEYS[status]
    context = {
        name: texts.get(key, DEFAULT_SITE_TEXTS[key][1])
        for name, key in {
            "title": title_key, "body": body_key, "home_label": "errors.page_home",
        }.items()
    }
    context["status_code"] = status
    # 不傳 request，避免錯誤頁再觸發帳號、聊天及全站設定的 context processors。
    return HttpResponse(render_to_string("errors/http_error.html", context), status=status)


def bad_request(request, exception):
    return _error_page(request, 400, exception)


def permission_denied(request, exception):
    from books.age_access import AgeRestricted

    if isinstance(exception, AgeRestricted):
        from django.utils.cache import patch_cache_control

        from .api import api_error

        if request.path.startswith("/api/"):
            response = api_error("age_restricted", site_text("age_restriction.message"), 403)
        else:
            response = render(
                request, "books/age_restricted.html",
                {"age_restriction_reason": exception.reason}, status=403,
            )
        patch_cache_control(response, private=True, no_store=True, max_age=0)
        return response
    return _error_page(request, 403, exception)


def page_not_found(request, exception):
    return _error_page(request, 404, exception)


def server_error(request):
    return _error_page(request, 500)


def _csrf_debug(request, reason):
    """開發模式下，把「為什麼對不起來」直接寫在頁面上。

    最難查的一種情況是瀏覽器同時存了兩顆同名的 CSRF cookie（同網域同路徑、但一顆是
    舊專案留下的），瀏覽器會兩顆一起送，Django 只讀得到其中一顆——重新整理也救不回來。
    這裡直接數原始 Cookie 標頭裡出現幾次，一眼就能判斷。
    """
    name = settings.CSRF_COOKIE_NAME
    raw = request.META.get("HTTP_COOKIE", "")
    dupes = sum(1 for part in raw.split(";") if part.strip().startswith(name + "="))
    bits = [reason, f"cookie {name} ×{dupes}"]
    if dupes > 1:
        bits.append("瀏覽器存了重複的同名 cookie，請清掉 127.0.0.1 的 cookie")
    elif dupes == 0:
        bits.append("瀏覽器沒有送出 cookie")
    return "　·　".join(bits)


def csrf_failure(request, reason=""):
    """CSRF 驗證失敗時的頁面。

    絕大多數不是攻擊，而是表單頁開太久、或期間在別的分頁（例如 /admin/）重新登入，
    導致頁面裡的權杖與瀏覽器現有的 csrftoken cookie 對不起來。Django 內建的 403 頁
    只有英文說明、也沒有回到表單的出口，這裡換成站內樣式並直接指路：重新整理再送一次。
    """
    # 回到原本那張表單：優先用 referer（表單本身可能是 POST-only 的送出端點），
    # 但只接受同站網址，免得這顆按鈕變成外站跳板。
    referer = request.META.get("HTTP_REFERER") or ""
    same_site = url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return render(
        request,
        "csrf_failure.html",
        {
            "retry_url": referer if same_site else request.path,
            # 內部細節只在開發模式露出，正式站不對外洩漏
            "reason": _csrf_debug(request, reason) if settings.DEBUG else "",
        },
        status=403,
    )


def run_health_checks() -> dict:
    """逐項檢查資料庫與快取；只回報錯誤類型，不把路徑或連線字串送到外面。"""
    checks = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 - 健康檢查要把任何故障都報出來
        checks["database"] = f"error: {type(exc).__name__}"
    try:
        cache.set("core.healthz", "1", 10)
        checks["cache"] = "ok" if cache.get("core.healthz") == "1" else "error: readback"
    except Exception as exc:  # noqa: BLE001
        checks["cache"] = f"error: {type(exc).__name__}"
    return checks


@require_GET
def healthz(request):
    """GET /healthz：部署腳本與外部 uptime 監測用。全部正常回 200，任一項故障回 503。

    不經過活動紀錄（audit middleware 排除）、不受維護模式影響（維護中的站是「活著」的），
    也不快取——監測看到的必須是現在的狀態。
    """
    checks = run_health_checks()
    healthy = all(value == "ok" for value in checks.values())
    response = JsonResponse({"status": "ok" if healthy else "error", "checks": checks}, status=200 if healthy else 503)
    response["Cache-Control"] = "no-store"
    return response
