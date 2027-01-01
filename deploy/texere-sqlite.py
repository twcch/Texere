"""佈建、部署與每日備份共用的 SQLite 路徑檢查及線上備份。"""
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path


def check_private_path(root: Path, path: Path) -> None:
    data = root / "shared" / "data"
    if any(path.is_relative_to((data / public).resolve()) for public in ("media", "staticfiles")):
        raise SystemExit("資料庫與備份不能放在公開的 media 或 staticfiles 目錄。")


def database_path(root: Path, env_file: Path) -> Path:
    # 正式站使用單行 KEY=VALUE。只讀資料庫設定，不以 root 執行環境檔裡的指令。
    data = root / "shared" / "data"
    path = data / "db.sqlite3"
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, _, value = line.strip().partition("=")
        key = key.removeprefix("export ").strip()
        if key == "TEXERE_DATABASE_URL" and value.strip():
            raise SystemExit("仍設有 TEXERE_DATABASE_URL。請先備份、移轉並驗證舊資料，再移除舊設定。")
        if key == "TEXERE_SQLITE_PATH":
            path = Path(value) if value else data / "db.sqlite3"

    if not path.is_absolute() or path.is_dir():
        raise SystemExit("TEXERE_SQLITE_PATH 必須是檔案的絕對路徑。")
    if path.is_symlink():
        raise SystemExit("請將 TEXERE_SQLITE_PATH 直接指向資料庫檔案，勿使用檔案連結。")
    path = path.resolve()
    check_private_path(root, path)
    backups = (root / "shared" / "backups").resolve()
    daily = Path(os.environ.get("TEXERE_DAILY_DIR", backups / "daily")).resolve()
    pruned = (backups, (root / "releases").resolve(), (root / "venvs").resolve())
    if path.parent == daily or any(path.is_relative_to(directory) for directory in pruned):
        raise SystemExit("資料庫不能放在會自動清理的備份、版本或虛擬環境目錄。")
    current = root / "current"
    if current.exists() or current.is_symlink():
        if not path.is_file() or not path.stat().st_size:
            raise SystemExit(f"已有上線版本，但找不到非空白的 SQLite 資料庫 {path}，請先確認資料。")
    return path


def backup(source: Path, target: Path) -> None:
    if not source.is_file() or not source.stat().st_size:
        raise SystemExit(f"找不到非空白的 SQLite 資料庫 {source}。")
    if target.exists() or target.is_symlink():
        raise SystemExit(f"備份目標已存在，拒絕覆寫 {target}。")
    if target.resolve() in (source.with_name(source.name + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise SystemExit("備份目標不能與 SQLite 的交易日誌或共享記憶體檔案同名。")

    # mode=ro 防止誤建空庫，backup 會包含 WAL 中已提交但尚未寫回主檔的交易。
    # 以同一檔案系統的私人目錄暫存，只有完整且通過驗證的單一檔案會出現在目標路徑。
    deadline = time.monotonic() + 600

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite 備份逾時，請確認是否有長時間鎖定資料庫的程序。")

    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".sqlite-backup-") as directory:
        snapshot = Path(directory) / "snapshot.sqlite3"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(snapshot)) as copy:
                original.backup(copy, pages=256, progress=progress)
                copy.execute("PRAGMA journal_mode=DELETE")
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SystemExit("SQLite 備份完整性檢查失敗，已捨棄。")
        snapshot.chmod(0o600)
        os.link(snapshot, target)


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("用法：texere-sqlite.py 根目錄 環境檔 [備份目標]")
    try:
        root = Path(sys.argv[1])
        database = database_path(root, Path(sys.argv[2]))
        if len(sys.argv) == 3:
            print(database)
        else:
            destination = Path(sys.argv[3]).absolute()
            check_private_path(root, destination.resolve())
            backup(database, destination)
    except (OSError, sqlite3.Error) as exc:
        raise SystemExit(f"SQLite 檢查或備份失敗，{exc}") from exc
