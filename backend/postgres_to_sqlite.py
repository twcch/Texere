"""離線轉移綴章的 PostgreSQL 資料；來源唯讀，目的檔必須不存在。詳見 README。"""
import argparse
import ipaddress
import os
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import django
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.env import load_env_file, sqlite_path


def prepare_schema(source):
    # 先重現原來的 schema，讓後續 migrate 能讀到舊站資料再執行資料遷移。
    applied = set(source.execute("SELECT app, name FROM public.django_migrations"))
    executor = MigrationExecutor(connection)
    if not applied or applied - executor.loader.disk_migrations.keys():
        raise ValueError("來源遷移紀錄不完整或超出程式支援的版本。")
    # 只指定來源遷移圖的末端，避免執行跨 app 的相依項目後又退回舊版本。
    nodes = executor.loader.graph.node_map
    tips = [key for key in applied if not any(child.key in applied for child in nodes[key].children)]
    executor.migrate(sorted(tips))
    if set(executor.recorder.applied_migrations()) != applied:
        raise ValueError("來源與目的端的 Django 遷移紀錄不一致。")
    connection.close()


def convert(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).replace(tzinfo=None).isoformat(" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return value.hex
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(value)
    return value


def tables(source, target):
    names = {name for name, in source.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    )}
    expected = {name for name, in target.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}
    if names != expected:
        raise ValueError(f"兩端資料表不同：{sorted(names ^ expected)}")
    return sorted(names)


def transfer_table(source, target, name, *, verify):
    from psycopg import sql

    # 僅使用 SQLite 端由 Django migration 建立的識別字。
    fields = target.execute(f'PRAGMA table_info("{name}")').fetchall()
    columns = [row[1] for row in fields]
    pk, = [row[1] for row in fields if row[5]]
    types = dict(source.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=%s", (name,),
    ))
    if set(columns) != types.keys():
        raise ValueError(f"{name} 欄位不一致。")

    order = sql.Identifier(pk)
    if types[pk] in ("character varying", "text"):
        order += sql.SQL(' COLLATE "C"')
    query = sql.SQL("SELECT {} FROM public.{} ORDER BY {}").format(
        sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier(name), order,
    )
    projection = ", ".join(f'"{column}"' for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    insert = f'INSERT INTO "{name}" ({projection}) VALUES ({placeholders})'
    if verify:
        rows = target.execute(f'SELECT {projection} FROM "{name}" ORDER BY "{pk}"')
    else:
        target.execute(f'DELETE FROM "{name}"')

    count = 0
    with source.cursor(name="texere_rows") as cursor:
        cursor.execute(query)
        while batch := cursor.fetchmany(256):
            values = [tuple(map(convert, row)) for row in batch]
            if verify:
                if rows.fetchmany(len(values)) != values:
                    raise ValueError(f"{name} 第 {count + 1} 筆起的資料比對失敗。")
            else:
                target.executemany(insert, values)
            count += len(values)
    if verify and rows.fetchone() is not None:
        raise ValueError(f"{name} 有多餘資料。")

    # 保留已刪資料的流水號上限，避免未來重用舊 ID。
    seq, = source.execute("SELECT pg_get_serial_sequence(%s, %s)", (f"public.{name}", pk)).fetchone()
    if seq:
        last, called = source.execute(
            sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier(*seq.split(".")))
        ).fetchone()
        maximum, = target.execute(f'SELECT MAX("{pk}") FROM "{name}"').fetchone()
        high = max(maximum or 0, last if called else last - 1)
        if verify:
            if target.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (name,)).fetchall() != [(high,)]:
                raise ValueError(f"{name} 流水號比對失敗。")
        else:
            target.execute("DELETE FROM sqlite_sequence WHERE name=?", (name,))
            target.execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (name, high))
    return count


def transfer(source, target, *, verify):
    names = tables(source, target)
    if not verify:
        # 外鍵可能互相參照。整批寫完後檢查全部外鍵，再提交。
        target.execute("PRAGMA foreign_keys=OFF")
        target.execute("BEGIN IMMEDIATE")
    total = sum(transfer_table(source, target, name, verify=verify) for name in names)
    if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite 外鍵檢查失敗。")
    if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性檢查失敗。")
    if verify:
        print(f"核對通過，共 {len(names)} 張資料表、{total} 筆資料。")


def open_source(url):
    import psycopg
    from psycopg.types.json import set_json_loads

    source = psycopg.connect(url, connect_timeout=10)
    source.read_only = True
    source.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    # 原樣保留 PostgreSQL 的 JSON 文字，避免 JSON null 變成 SQL NULL 或小數被捨入。
    set_json_loads(lambda data: bytes(data).decode("utf-8"), source)
    return source


def migrate(source, path):
    # 不接受既有檔案或連結；轉移失敗只清掉本次產生的未完成檔案。
    if any(os.path.lexists(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")):
        raise FileExistsError("目的地仍有 SQLite 交易檔案，請選用全新的檔名。")
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        prepare_schema(source)
        with closing(sqlite3.connect(path)) as target, target:
            transfer(source, target, verify=False)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as target:
            transfer(source, target, verify=True)
    except BaseException:
        connection.close()
        path.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="新的 SQLite 檔案路徑")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    load_env_file(root / ".env")
    url = os.environ.pop("TEXERE_DATABASE_URL", "").strip()
    if not url:
        parser.error("請用環境變數或 .env 指定來源 TEXERE_DATABASE_URL。")
    path = sqlite_path(str(args.output.absolute()), root / "data")
    # 交付獨立的單檔快照，目的站第一次啟動時再採用該站的 WAL 設定。
    os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", TEXERE_DATABASE_URL="", TEXERE_SQLITE_WAL="0",
                      TEXERE_SQLITE_PATH=str(path))
    django.setup()
    with open_source(url) as source:
        migrate(source, path)


if __name__ == "__main__":
    main()
