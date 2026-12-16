"""關站維護模式與安全標頭。

關站維護：開關在後台「全站設定 → 關站維護」。

開啟後，除了後台、登入／登出、靜態檔與綠界的付款回呼之外，所有前台頁面與 API 一律回 503 維護頁；
具後台權限（is_staff）的帳號不受影響，登入後可正常使用全站。
"""
from __future__ import annotations

import secrets

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse

from .models import SiteConfiguration

# 綠界打進來的付款通知都在這個前綴底下（見 payments.urls）
ECPAY_CALLBACK_PREFIX = "/payments/ecpay/"


class MaintenanceModeMiddleware:
    """關站維護：非 staff 的請求一律換成 503 維護頁。

    掛在 AuthenticationMiddleware 之後，才讀得到 request.user 判斷是不是 staff。
    放行清單刻意極小——後台、登入、登出、靜態檔與綠界回呼：staff 要進得來把維護模式關掉，
    一般會員要有辦法登出換帳號，維護頁本身則要載得到 CSS，已經付的款要能入帳。
    """

    def __init__(self, get_response):
        """Django middleware 的標準介面：收下鏈上的下一站。"""
        self.get_response = get_response

    def __call__(self, request):
        """該擋就回維護頁，不該擋就原樣往下傳。"""
        if self._is_blocked(request):
            return self._maintenance_response(request)
        return self.get_response(request)

    @staticmethod
    def _is_blocked(request) -> bool:
        """這個請求該不該被擋下來。

        先放行不受維護模式影響的路徑與 staff，再讀取設定；後台不需要為了
        一個不適用的開關讀取或建立全站設定。
        """
        path = request.path
        # MEDIA_URL 固定為 /media/（settings 明確設定，不會退化成 "/"）；維護頁與後台仍要顯示封面與頭像。
        # 綠界的回呼要放行：付款是在維護前完成的，錢已經收了，入帳不能等維護結束
        allowed_prefixes = (reverse("admin:index"), settings.STATIC_URL, settings.MEDIA_URL, ECPAY_CALLBACK_PREFIX)
        # 健康檢查要如實回報「站活著」；維護只是不對外服務，不是故障。
        allowed_exact = (reverse("accounts:login"), reverse("accounts:logout"), reverse("healthz"))
        if path.startswith(allowed_prefixes) or path in allowed_exact:
            return False
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_staff:
            return False
        return SiteConfiguration.get().maintenance_mode

    @staticmethod
    def _maintenance_response(request):
        """維護中的回應：API 回 JSON，頁面回維護頁，兩者都是 503。

        503 而不是 200：搜尋引擎與監控要看得出這是暫時性的停機，
        `Retry-After` 則告訴它們大概多久之後再來。
        """
        if request.path.startswith("/api/"):
            return JsonResponse(
                {"detail": "maintenance", "message": "網站維護中"}, status=503
            )
        response = render(request, "maintenance.html", status=503)
        response["Retry-After"] = "3600"
        return response


class SecurityHeadersMiddleware:
    """每個回應都加上 Content-Security-Policy（前台）與 Permissions-Policy（全站）。

    CSP 的重點是 script：只允許本站的 JS 檔，行內 `<script>` 必須帶 `nonce="{{ csp_nonce }}"`
    （每個請求一組，由 core.context_processors.security 交給模板），瀏覽器會拒絕執行任何
    被注入的腳本與 `javascript:` 連結。樣式允許本站、Google Fonts 與行內 style 屬性；
    圖片允許本站、data: 與任何 https（後台上架的商品圖片網址）；表單只能送到本站與綠界。
    Django 後台有自己的行內 script，路徑在 /admin/ 底下的回應不套 CSP。
    部署時若另有代理層負責這些標頭，可用 TEXERE_CSP_ENABLED=0 關掉 CSP。
    """

    ECPAY_FORM_TARGETS = (
        "https://payment-stage.ecpay.com.tw",
        "https://payment.ecpay.com.tw",
    )
    PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"

    def __init__(self, get_response):
        """Django middleware 的標準介面：收下鏈上的下一站。"""
        self.get_response = get_response

    def __call__(self, request):
        """先發 nonce 給這個請求，回應出去前補上標頭；已由 view 自行設定的標頭不覆寫。"""
        request.csp_nonce = secrets.token_urlsafe(18)
        response = self.get_response(request)
        response.headers.setdefault("Permissions-Policy", self.PERMISSIONS_POLICY)
        if (
            getattr(settings, "CSP_ENABLED", True)
            and not request.path.startswith(reverse("admin:index"))
            and "Content-Security-Policy" not in response.headers
        ):
            adsense = bool(
                getattr(request, "adsense_active", False)
                and response.status_code == 200
                and response.get("Content-Type", "").startswith("text/html")
            )
            response["Content-Security-Policy"] = self.policy(request.csp_nonce, adsense=adsense)
        return response

    @classmethod
    def policy(cls, nonce: str, *, adsense: bool = False) -> str:
        """有實際廣告的公開頁使用 Google 支援的 nonce／strict-dynamic。

        Google 的廣告請求及 iframe 來源會變動，僅在這些頁面允許 HTTPS；
        廣告仍只從白名單 loader 啟動，所有本站 script 都帶本次 nonce。
        登入、付款、編輯、錯誤與停用頁維持原本的限制。
        官方契約：https://support.google.com/adsense/answer/16283098
        """
        script = f"script-src 'self' 'nonce-{nonce}'"
        if adsense:
            script += " 'strict-dynamic' 'unsafe-eval' https://pagead2.googlesyndication.com"
        return "; ".join([
            "default-src 'self'",
            script,
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src 'self' https://fonts.gstatic.com",
            "img-src 'self' data: https:",
            "connect-src 'self' https:" if adsense else "connect-src 'self'",
            *(["frame-src 'self' https:"] if adsense else []),
            "form-action 'self' " + " ".join(cls.ECPAY_FORM_TARGETS),
            "frame-ancestors 'none'",
            "base-uri 'none'" if adsense else "base-uri 'self'",
            "object-src 'none'",
        ])
