"""全站路由的總表。

只負責分派，實際的路徑寫在各自的模組裡：

    /healthz  健康檢查（部署與監測用，core.views.healthz）
    /admin/   Django 後台
    /api/     JSON 與 SSE（config.api_urls，namespace: api）
    /         搜尋引擎用的 robots.txt 與 sitemap（core.seo_urls）
    /         廣告授權賣家清單 ads.txt（advertising.urls）
    /         會員相關的登入註冊與帳號（accounts.urls）
    /         付款訂單與綠界回呼（payments.urls：/my/payment-orders/、/payments/ecpay/）
    /         前台頁面與工作台（books.urls）

這幾組都掛在根目錄下，彼此的路徑不重疊；順序上 accounts 在 books 前面，
`/login/`、`/logout/` 這類固定路徑不會被 books 的 `/books/<id>/` 之類吃掉。
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.views import healthz

handler400 = "core.views.bad_request"
handler403 = "core.views.permission_denied"
handler404 = "core.views.page_not_found"
handler500 = "core.views.server_error"

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/", include("config.api_urls")),
    path("", include("core.seo_urls")),
    path("", include("advertising.urls")),
    path("", include("accounts.urls")),
    path("", include("payments.urls")),
    path("", include("books.urls")),
]

# 本機開發直接由 Django 提供上傳檔；正式環境 DEBUG=0 時這一行不加任何路由，由 nginx 的 /media/ 處理。
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
