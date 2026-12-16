"""登入／註冊切換共用來源；合法 next 優先於讀寫意圖。"""
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme


def auth_navigation(request, config):
    route = getattr(getattr(request, "resolver_match", None), "view_name", "")
    intent = request.POST.get("intent") or request.GET.get("intent", "")
    intent = intent if intent in {"read", "write"} else ""
    auth_page = route in {"accounts:login", "accounts:register"}
    destination = (request.POST.get("next") or request.GET.get("next", "")) if auth_page else request.get_full_path()
    if not url_has_allowed_host_and_scheme(destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        destination = ""
    params = {"next": destination} if destination else {}
    if auth_page and intent:
        params["intent"] = intent
    query = "?" + urlencode(params) if params else ""
    return {
        "auth_login_url": reverse("accounts:login") + query,
        "auth_register_url": reverse("accounts:register") + query,
        "creator_entry_url": reverse("books:my_books") if getattr(getattr(request, "user", None), "is_authenticated", False) else
            reverse("accounts:register" if config.registration_allowed else "accounts:login") + "?intent=write",
    }
