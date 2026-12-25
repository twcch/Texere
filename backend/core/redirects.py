"""導回使用者帶來的目的地（next、Referer）之前共用的同站檢查。"""
from django.http import HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme


def same_site_url(request, url: str | None) -> str:
    """站內網址原樣傳回；外站、協定降級或空值一律回空字串，由呼叫端換成自己的預設頁。"""
    return url if url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ) else ""


def redirect_back(request, fallback: str) -> HttpResponseRedirect:
    """導回表單帶來的 next，沒有或不在站內就去 fallback。

    不用 redirect()：它會把不含斜線的字當成路由名稱反查，查不到就變成 500。
    """
    return HttpResponseRedirect(same_site_url(request, request.POST.get("next")) or fallback)
