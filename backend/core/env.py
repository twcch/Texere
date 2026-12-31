"""讀取環境變數的小工具；settings 在 Django 載入前就要用，所以不能依賴 ORM。"""
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NAMED = re.compile(r"^\s*(?P<name>[^<>]*?)\s*<(?P<email>[^<>@\s]+@[^<>@\s]+)>\s*$")
_BARE = re.compile(r"^[^<>@\s]+@[^<>@\s]+$")


def load_env_file(path, environ=None) -> None:
    """把 `.env` 裡的 `KEY=VALUE` 補進環境變數，讓 IDE 或舊終端機這類不經 shell 設定的啟動方式也讀得到。

    已經存在的變數一律優先，空字串也算：在 shell 把變數設成空的，就能蓋掉檔案裡的值。
    檔案不存在就什麼都不做。值的前後空白與成對的引號會去掉，不支援行尾註解與變數展開。
    看不懂的行直接拒絕啟動並指出行號；訊息不帶內容，密碼才不會跟著進日誌。
    """
    environ = os.environ if environ is None else environ
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not _ENV_KEY.fullmatch(key):
            raise ImproperlyConfigured(f"{path.name} 第 {number} 行不是 KEY=VALUE 的格式。")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        environ.setdefault(key, value)


def env_flag(name: str, *, default: bool) -> bool:
    """開關型的變數：只有 `1` 算開，其他的值（空字串、true、yes…）一律算關；沒設定才用預設值。"""
    raw = os.environ.get(name)
    return default if raw is None else raw == "1"


def env_int(name: str, *, default: int) -> int:
    """整數型的變數：沒設定才用預設值；設了卻不是整數（空字串也算）就讓啟動失敗。"""
    raw = os.environ.get(name)
    return default if raw is None else int(raw)


def env_list(name: str, *, default: str = "") -> list[str]:
    """逗號分隔的變數：每一項去掉前後空白，空的項目略過。"""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def parse_admins(raw: str) -> list[tuple[str, str]]:
    """把 `DJANGO_ADMINS="Ops <ops@example.com>, admin@example.com"` 解析成 Django 的 ADMINS。

    看不懂的項目直接略過：一個打錯的地址不該讓整個站啟動失敗，錯誤通知少寄一位總比整站起不來好。
    """
    admins = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        named = _NAMED.match(part)
        if named:
            admins.append((named.group("name") or named.group("email"), named.group("email")))
        elif _BARE.match(part):
            admins.append((part, part))
    return admins


def parse_database_url(raw: str) -> dict:
    """把 `TEXERE_DATABASE_URL="postgres://帳號:密碼@主機:5432/資料庫"` 轉成 DATABASES 的一筆設定。

    和 parse_admins 相反，沒設定或看不懂就拒絕啟動：猜一個預設值，資料會寫進錯的資料庫。
    錯誤訊息只說明原因、不帶網址，密碼才不會跟著進日誌。
    """
    raw = (raw or "").strip()
    if not raw:
        raise ImproperlyConfigured(
            "必須設定 TEXERE_DATABASE_URL，例如 postgres://帳號:密碼@127.0.0.1:5432/texere；"
            "可以放在環境變數或專案根目錄的 .env。"
        )
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise ImproperlyConfigured(
            "TEXERE_DATABASE_URL 的主機或連接埠格式不正確"
            "（帳號或密碼含 @ : / # ? 等字元時要用百分號編碼）。"
        ) from None
    if parts.scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured("TEXERE_DATABASE_URL 只支援 postgres:// 或 postgresql:// 開頭的網址。")
    name = unquote(parts.path.removeprefix("/"))
    if not name:
        raise ImproperlyConfigured("TEXERE_DATABASE_URL 必須在主機後面寫明資料庫名稱。")
    if parts.query or parts.fragment:
        raise ImproperlyConfigured("TEXERE_DATABASE_URL 不支援查詢參數，寫了也不會生效。")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(port or ""),
    }
