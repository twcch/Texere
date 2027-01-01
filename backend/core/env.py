"""讀取環境變數的小工具；settings 在 Django 載入前就要用，所以不能依賴 ORM。"""
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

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


def sqlite_path(raw: str, data_dir: Path) -> Path:
    """固定使用絕對路徑，避免服務與管理指令因工作目錄不同連到不同的檔案。"""
    raw = raw.strip()
    path = Path(raw) if raw else data_dir / "db.sqlite3"
    if not path.is_absolute() or path.is_dir():
        raise ImproperlyConfigured("TEXERE_SQLITE_PATH 必須是檔案的絕對路徑。")
    public_dirs = (data_dir / "media", data_dir / "staticfiles", data_dir.parent / "frontend/static")
    for public in public_dirs:
        if path.resolve().is_relative_to(public.resolve()):
            raise ImproperlyConfigured("TEXERE_SQLITE_PATH 不可放在公開的媒體或靜態檔案目錄。")
    return path


def has_texere_data(path: Path) -> bool:
    """舊終端可能仍帶著已移除的連線網址。唯讀檢查本機綴章資料，避免誤建空庫。"""
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("""
                SELECT 1 FROM accounts_user
                WHERE EXISTS (SELECT 1 FROM django_migrations WHERE app = 'accounts')
                  AND EXISTS (SELECT 1 FROM django_migrations WHERE app = 'books')
                  AND EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'books_book')
                LIMIT 1
            """).fetchone() is not None
    except sqlite3.Error:
        return False
