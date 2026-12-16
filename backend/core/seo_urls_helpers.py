"""SEO 網址使用固定正式來源；未設定時只採用 Django 已驗證的 Host。"""
import ipaddress
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def validate_public_base_url(value):
    value = value.strip().rstrip("/")
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in {"http", "https"} and parsed.hostname
            and not parsed.username and not parsed.password
            # urlsplit 對空的 ?／# 回傳空字串，仍須拒絕分隔符，才能直接接上站內路徑。
            and not parsed.path and "?" not in value and "#" not in value
            and not any(char.isspace() or ord(char) < 32 for char in value)
        )
        parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ImproperlyConfigured("TEXERE_PUBLIC_BASE_URL 必須是完整的 http(s) 網站來源，不含路徑、帳密或查詢參數。")
    return value


def public_origin(request):
    # 設定固定來源時仍驗證 Host；不能用 SEO 功能繞過 ALLOWED_HOSTS。
    host = request.get_host()
    configured = validate_public_base_url(getattr(settings, "TEXERE_PUBLIC_BASE_URL", ""))
    return configured or f"{request.scheme}://{host}"


def absolute_url(request, path):
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ValueError("SEO 網址必須是本站絕對路徑。")
    return public_origin(request) + path


def indexing_enabled(request):
    if not getattr(settings, "TEXERE_SEO_INDEXING_ENABLED", True):
        return False
    hostname = urlsplit(public_origin(request)).hostname.lower()
    if hostname in {"localhost", "testserver"} or hostname.endswith((".localhost", ".local")):
        return False
    try:
        address = ipaddress.ip_address(hostname)
        return not (address.is_loopback or address.is_private or address.is_unspecified or address.is_link_local)
    except ValueError:
        return True
