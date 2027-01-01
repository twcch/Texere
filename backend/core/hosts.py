"""OpenRouter API 位址的主機白名單。

金鑰會以 Authorization 標頭送到「OpenRouter API 位址」指向的主機；這個位址在後台可以改，
沒有白名單的話，任何能改全站設定的人都能把它指到自己的伺服器，金鑰就跟著送過去了。
所以後台存檔時檢查一次，真的要送請求前（books.llm.transport）再檢查一次——
資料庫裡已經存著的壞位址也送不出去。
"""
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

# 本機開發可以接本機的相容服務（例如轉送用的代理），只在 DEBUG 時放行
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_validate_url = URLValidator(schemes=("http", "https"))
_INVALID_URL = "請填寫有效的 API 位址，可含連接埠和路徑，不能含帳密、查詢參數或片段。"


def allowed_openrouter_hosts() -> tuple[str, ...]:
    """設定裡允許的主機（小寫）。"""
    return tuple(host.lower() for host in getattr(settings, "OPENROUTER_ALLOWED_HOSTS", ("openrouter.ai",)))


def openrouter_url_problem(url: str) -> str:
    """位址不合規則時回傳說明，合規回空字串。

    規則：https，且主機在白名單裡；DEBUG 時另外放行 http／https 的本機位址。
    """
    try:
        _validate_url(url)
        parts = urlsplit(url)
        # urlsplit 在取用 port 時才會檢查範圍，0 也不是可連線的連接埠。
        if parts.port == 0 or parts.username is not None:
            return _INVALID_URL
    except (ValidationError, ValueError):
        return _INVALID_URL
    # 空的 ? 和 # 也會改變附加 /chat/completions 後的網址。
    if not url.isprintable() or any(char in url for char in "\\?#"):
        return _INVALID_URL
    host = parts.hostname
    allowed = allowed_openrouter_hosts()
    if parts.scheme == "https" and host in allowed:
        return ""
    if settings.DEBUG and parts.scheme in ("http", "https") and host in LOCAL_HOSTS:
        return ""
    return (
        f"只允許 https 且主機為 {'、'.join(allowed)}（可用 TEXERE_OPENROUTER_ALLOWED_HOSTS 調整；"
        "本機開發另可用 localhost）。"
    )
