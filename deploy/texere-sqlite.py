"""佈建、部署與本機共用的 SQLite 線上備份、媒體封存與還原檢查。"""
import hashlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode


def age_identity() -> Path:
    """只把檔案位置傳給 age。正式站以 root 執行，不把私鑰交給 Django。"""
    identity = Path(os.environ.get("TEXERE_BACKUP_IDENTITY", ""))
    if not identity.is_absolute() or identity.is_symlink() or not identity.is_file():
        raise SystemExit("請設定 TEXERE_BACKUP_IDENTITY 為 age 私鑰的絕對路徑。")
    info = identity.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise SystemExit("age 私鑰必須由執行者擁有，權限限 0600 或 0400。")
    return identity


def run_age(args, output, *, stdin=None):
    result = subprocess.run(
        args, stdout=output, stderr=subprocess.DEVNULL, input=stdin,
        timeout=1800, check=False,
    )
    if result.returncode:
        raise SystemExit("age 處理失敗。請確認金鑰、檔案完整性與可用磁碟空間。")
    return result.stdout


def encrypt_backup(path: Path) -> Path:
    identity = age_identity()
    recipients = run_age(["age-keygen", "-y", identity], subprocess.PIPE)
    encrypted = path.with_name(path.name + ".age")
    with encrypted.open("xb") as output:
        run_age(["age", "-e", "-R", "-", path], output, stdin=recipients)
    # 必須能用同一把私鑰重新解開且內容相符，才可以發布密文或輪替舊備份。
    with path.open("rb") as original:
        expected = transfer(original, None)
    path.unlink()
    with decrypted(encrypted) as verified, verified.open("rb") as recovered:
        if transfer(recovered, None) != expected:
            raise SystemExit("age 備份回讀結果與原始備份不符。")
    return encrypted


@contextmanager
def decrypted(path: Path):
    if path.suffix != ".age":
        yield path
        return
    identity = age_identity()
    with tempfile.TemporaryDirectory(prefix=".texere-age-") as work:
        plain = Path(work) / "archive"
        with plain.open("xb") as output:
            run_age(["age", "-d", "-i", identity, path], output, stdin=b"")
        yield plain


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


def require_new(target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise SystemExit(f"備份或還原目標已存在，拒絕覆寫 {target}。")


def check_database(snapshot: Path, files=None, *, drill=False) -> None:
    if not snapshot.stat().st_size:
        raise SystemExit("SQLite 快照為空。")
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        # 只讀取應用程式資料表，不執行備份中可能帶入的檢視。
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SystemExit("SQLite 備份完整性檢查失敗，已捨棄。")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise SystemExit("SQLite 備份外鍵檢查失敗。")
        if drill:
            for table in ("accounts_user", "books_book", "books_chapter", "payments_paymentorder"):
                if table not in tables:
                    raise SystemExit(f"還原演練缺少必要資料表 {table}。")
                count, = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                print(f"{table} 回讀 {count} 筆。")
        if files is None:
            return
        # 站上的舊圖可能原本就已遺失，或在取得資料庫快照後被替換。明示缺口，仍保留其餘資料。
        for table, column, label in (("accounts_user", "avatar", "頭像"), ("books_book", "cover_image", "封面")):
            if table not in tables or column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                continue
            rows = db.execute(f"SELECT {column} FROM {table} WHERE {column} != ''")
            missing = sum(f"media/{name}" not in files for (name,) in rows)
            if missing:
                if drill:
                    raise SystemExit(f"還原演練失敗，{label}有 {missing} 筆缺少對應媒體。")
                print(f"警告：資料庫引用的{label}有 {missing} 筆找不到對應檔案。", file=sys.stderr)


def backup(source: Path, target: Path, media: Path | None = None) -> None:
    if source.is_symlink() or not source.is_file() or not source.stat().st_size:
        raise SystemExit(f"找不到非空白的 SQLite 資料庫實體檔案 {source}。")
    source = source.resolve()
    require_new(target)
    if os.environ.get("TEXERE_BACKUP_IDENTITY"):
        key = age_identity().resolve()
        if media and key.is_relative_to(media.resolve()):
            raise SystemExit("備份私鑰不能放在媒體目錄。")
        if target.suffix != ".age":
            raise SystemExit("加密備份必須以 .age 結尾。")
    elif target.suffix == ".age":
        raise SystemExit("未設定 TEXERE_BACKUP_IDENTITY，拒絕產生未加密的 .age 檔案。")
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
        if media is None:
            check_database(snapshot)
            output = snapshot
        else:
            output = Path(directory) / "snapshot.zip"
            write_archive(output, snapshot, media)
            snapshot.unlink()
            # 從成品重新讀取每一個位元組，並對解出的 DB 檔實際執行完整性檢查。
            read_archive(output, Path(directory))
        if target.suffix == ".age":
            output = encrypt_backup(output)
        output.chmod(0o600)
        os.link(output, target)


def transfer(source, target) -> dict:
    """逐塊處理，不把整本資料庫或所有圖片載入記憶體。"""
    digest = hashlib.sha256()
    count = 0
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
        count += len(chunk)
        if target is not None:
            target.write(chunk)
    return {"bytes": count, "sha256": digest.hexdigest()}


def manifest(files) -> bytes:
    # 比對由實際內容重建的清單，毋須信任封存檔提供的路徑、大小或雜湊值。
    return json.dumps({"version": 1, "files": files}, sort_keys=True, ensure_ascii=False).encode("utf-8")


def walk_error(error):
    raise error


def add_media(archive, media: Path, files: dict) -> None:
    if media.is_symlink() or (media.exists() and not media.is_dir()):
        raise SystemExit("media 必須是實體目錄。")
    # 新站可能沒有 media。其他讀取錯誤一律中止，避免部分備份取代上一份。
    if not media.exists():
        return
    # 目錄由描述符定位，不循連結。讀取前再核對實際開啟的檔案，防止掃描時被替換。
    for directory, dirs, names, fd in os.fwalk(media, onerror=walk_error, follow_symlinks=False):
        for name in dirs:
            if not stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                raise SystemExit("media 目錄中有連結，已中止備份。")
        for name in names:
            entry = "media/" + (Path(directory) / name).relative_to(media).as_posix()
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise SystemExit("media 中有連結或特殊檔案，已中止備份。")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as source:
                if not os.path.samestat(before, os.fstat(source.fileno())):
                    raise SystemExit("備份時媒體檔案被替換，請重試。")
                # WebP 已經壓縮，直接存放，也能限制解開時的磁碟用量。
                with archive.open(zipfile.ZipInfo(entry), "w", force_zip64=True) as output:
                    files[entry] = transfer(source, output)
                after = os.fstat(source.fileno())
                if before.st_mtime_ns != after.st_mtime_ns or before.st_size != files[entry]["bytes"]:
                    raise SystemExit("備份時媒體檔案正在變動，請重試。")


def write_archive(path: Path, database: Path, media: Path) -> None:
    files = {}
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        with database.open("rb") as source, archive.open("db.sqlite3", "w", force_zip64=True) as output:
            files["db.sqlite3"] = transfer(source, output)
        add_media(archive, media, files)
        archive.writestr("manifest.json", manifest(files))


def validate_member(entry: zipfile.ZipInfo) -> None:
    name = entry.filename
    if (name not in ("manifest.json", "db.sqlite3") and not name.startswith("media/")) or (
        name != entry.orig_filename or "\\" in name or ":" in name or
        any(part in ("", ".", "..") for part in name.split("/")) or
        stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) or entry.external_attr & 0x10
    ):
        raise SystemExit("備份含有不安全的檔名、連結或特殊檔案。")
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or (
        name.startswith("media/") and entry.compress_type != zipfile.ZIP_STORED
    ):
        raise SystemExit("不支援此備份的壓縮格式。")


def read_archive(path: Path, staging: Path, *, restore=False, drill=False) -> None:
    """驗證和還原共用解碼流程。只在指定還原時寫出媒體，不採用封存檔的權限或連結。"""
    files = {}
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = set(archive.namelist())
        if len(entries) != len(names) or not {"db.sqlite3", "manifest.json"} <= names:
            raise SystemExit("備份缺少資料庫、清單或含有重複檔名。")
        for entry in entries:
            validate_member(entry)
            if any(parent.as_posix() in names for parent in Path(entry.filename).parents):
                raise SystemExit("備份含有同名的檔案與目錄。")
        required = sum(e.file_size for e in entries if restore or e.filename == "db.sqlite3")
        if required > shutil.disk_usage(staging).free:
            raise SystemExit("可用磁碟空間不足，無法驗證或還原備份。")
        if restore:
            (staging / "media").mkdir()
        for entry in entries:
            name = entry.filename
            if name == "manifest.json":
                continue
            output = staging / name
            extract = restore or name == "db.sqlite3"
            if extract:
                output.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, (output.open("xb") if extract else nullcontext()) as target:
                files[name] = transfer(source, target)
            if files[name]["bytes"] != entry.file_size:
                raise SystemExit("備份檔案大小不符。")
        expected = manifest(files)
        if archive.getinfo("manifest.json").file_size != len(expected) or archive.read("manifest.json") != expected:
            raise SystemExit("備份的檔案清單、大小或 SHA-256 核對失敗。")
    if drill:
        for name, expected in files.items():
            with (staging / name).open("rb") as restored:
                if transfer(restored, None) != expected:
                    raise SystemExit("還原後的檔案內容與封存檔不符。")
    check_database(staging / "db.sqlite3", files, drill=drill)
    print(f"SQLite 完整性、檔案清單與 SHA-256 驗證通過，含 {len(files) - 1} 個媒體檔。")


def restore_drill(path: Path, *, daily=False):
    """整份解開並從磁碟回讀，成功或失敗皆刪除暫存資料，不開啟網站的資料庫。"""
    if daily:
        path = max(
            (p for p in path.glob("db-*.zip*") if re.fullmatch(r"db-[0-9]{8}T[0-9]{6}Z\.zip(?:\.age)?", p.name)),
            default=None,
        )
        if path is None:
            raise SystemExit("找不到每日完整備份。")
    if path.is_symlink() or not path.is_file():
        raise SystemExit("請指定完整備份 ZIP 實體檔案。")
    if daily and not 0 <= time.time() - path.stat().st_mtime <= 48 * 3600:
        raise SystemExit("最新每日備份已超過 48 小時或時間異常。")
    with decrypted(path) as archive, tempfile.TemporaryDirectory(prefix=".texere-drill-") as directory:
        read_archive(archive, Path(directory), restore=True, drill=True)
    print(f"{path.name} 還原演練通過，暫存資料已移除。")


@contextmanager
def cloud_get(path, *, token=None):
    """只向指定的 GCE metadata 和 GCS 端點送出請求，不跟隨轉址。"""
    if token is None:
        connection = http.client.HTTPConnection("metadata.google.internal", timeout=10)
        headers = {"Metadata-Flavor": "Google"}
    else:
        connection = http.client.HTTPSConnection("storage.googleapis.com", timeout=60)
        headers = {"Authorization": f"Bearer {token}"}
    with closing(connection):
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            if response.status != 200:
                raise SystemExit(f"異地還原演練失敗，雲端服務回應 HTTP {response.status}。")
            yield response


def cloud_json(path, *, token=None):
    with cloud_get(path, token=token) as response:
        data = json.loads(response.read(1024 * 1024))
        if not isinstance(data, dict):
            raise SystemExit("無法識別雲端服務的回應。")
        return data


def cloud_drill(bucket, prefix):
    """不依賴本機備份清單。按物件名的 UTC 備份時間找出最近 48 小時的最新加密完整備份。"""
    age_identity()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]", bucket):
        raise SystemExit("請設定有效的 TEXERE_BACKUP_BUCKET。")
    token = cloud_json("/computeMetadata/v1/instance/service-accounts/default/token").get("access_token")
    if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable():
        raise SystemExit("無法取得 VM 服務帳號權杖。")
    base = f"/storage/v1/b/{bucket}/o"
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=48)
    folder = prefix + "/"
    params = {
        "prefix": folder + "db-",
        "startOffset": folder + since.strftime("db-%Y%m%dT%H%M%SZ"),
        "fields": "items(name,generation,size),nextPageToken",
        "maxResults": 100,
    }
    newest = None
    for _ in range(100):
        page = cloud_json(base + "?" + urlencode(params), token=token)
        for item in page.get("items", []):
            name = item.get("name", "")
            if not re.fullmatch(re.escape(folder) + r"db-[0-9]{8}T[0-9]{6}Z\.zip\.age", name):
                continue
            if newest is None or name > newest["name"]:
                newest = item
        if not page.get("nextPageToken"):
            break
        params["pageToken"] = page["nextPageToken"]
    else:
        raise SystemExit("備份清單太長，請設定專用的 TEXERE_BACKUP_PREFIX。")
    if newest is None:
        raise SystemExit("最近 48 小時內沒有可演練的異地加密備份。")
    name = newest["name"]
    filename = name.removeprefix(folder)
    created = datetime.strptime(filename, "db-%Y%m%dT%H%M%SZ.zip.age").replace(tzinfo=timezone.utc)
    if not since <= created <= now:
        raise SystemExit("最新異地備份已超過 48 小時或時間異常。")
    if not str(newest.get("generation", "")).isdigit() or not str(newest.get("size", "")).isdigit():
        raise SystemExit("異地備份缺少有效的版本或檔案大小。")
    size = int(newest["size"])
    with tempfile.TemporaryDirectory(prefix=".texere-cloud-") as work:
        archive = Path(work) / filename
        if not size or size * 2 > shutil.disk_usage(work).free:
            raise SystemExit("異地備份為空或暫存空間不足。")
        query = urlencode({"alt": "media", "generation": newest["generation"]})
        with cloud_get(f"{base}/{quote(name, safe='')}?{query}", token=token) as response, archive.open("xb") as output:
            received = 0
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > size:
                    raise SystemExit("異地備份超出記錄的大小。")
                output.write(chunk)
        if received != size:
            raise SystemExit("異地備份下載不完整。")
        restore_drill(archive)


def validate_backup(path: Path, target: Path | None = None) -> None:
    if path.is_symlink() or not path.is_file():
        raise SystemExit("請指定備份實體檔案。")
    if target:
        require_new(target)
    with decrypted(path) as plain, tempfile.TemporaryDirectory(
        prefix=".texere-restore-", dir=target.parent if target else None
    ) as directory:
        path = plain
        staging = Path(directory) / "verified"
        staging.mkdir(mode=0o700)
        with path.open("rb") as source:
            legacy = source.read(16) == b"SQLite format 3\x00"
        if legacy:
            if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                raise SystemExit("請使用獨立的 SQLite 備份檔，不要直接還原使用中的資料庫。")
            if target:
                path = Path(shutil.copyfile(path, staging / "db.sqlite3"))
            check_database(path)
            print("SQLite 完整性驗證通過。此備份僅含資料庫，不含媒體。")
        else:
            read_archive(path, staging, restore=bool(target))
        if target:
            require_new(target)
            staging.rename(target)
            print(f"已還原至 {target}，未變更網站資料。")


def main(args) -> None:
    os.umask(0o077)
    if len(args) == 3 and args[0] == "drill-cloud":
        return cloud_drill(args[1], args[2])
    if len(args) == 2 and args[0] in ("drill", "drill-daily"):
        return restore_drill(Path(args[1]).absolute(), daily=args[0] == "drill-daily")
    if len(args) == 2 and args[0] == "verify":
        return validate_backup(Path(args[1]).absolute())
    if len(args) == 3 and args[0] == "restore":
        target = Path(args[2]).absolute()
        if os.environ.get("TEXERE_ROOT"):
            check_private_path(Path(os.environ["TEXERE_ROOT"]), target.resolve())
        return validate_backup(Path(args[1]).absolute(), target)
    if len(args) == 4 and args[0] == "create":
        source, media, target = (Path(value).absolute() for value in args[1:])
        for path in (source.resolve(), target.resolve()):
            if any(path.is_relative_to(public.resolve()) for public in (
                media, media.parent / "staticfiles", media.parent.parent / "frontend/static",
            )):
                raise SystemExit("資料庫與備份不能放在公開的媒體或靜態檔案目錄。")
        return backup(source, target, media)
    # 保留部署腳本原有的「根目錄 環境檔 [SQLite 目標]」介面。
    full = args[:1] == ["archive"]
    if full:
        args = args[1:]
    if len(args) not in (2, 3) or full and len(args) != 3:
        raise SystemExit("用法：texere-sqlite.py create 資料庫 media 備份.zip | verify 備份 | restore 備份 新目錄")
    root = Path(args[0])
    database = database_path(root, Path(args[1]))
    if len(args) == 2:
        print(database)
    else:
        target = Path(args[2]).absolute()
        check_private_path(root, target.resolve())
        backup(database, target, root / "shared/data/media" if full else None)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, sqlite3.Error, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError,
            http.client.HTTPException, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"檢查、備份或還原失敗，{exc}") from exc
