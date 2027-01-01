"""離線轉移防呆。正式站不安裝 PostgreSQL 驅動也能跑這些測試。"""
import ipaddress
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID

from django.test import SimpleTestCase

import postgres_to_sqlite as migration


class DatabaseTransferTests(SimpleTestCase):
    def test_sqlite_representations(self):
        self.assertEqual(
            migration.convert(datetime(2026, 12, 1, 5, 4, 3, 123, timezone(timedelta(hours=8)))),
            "2026-11-30 21:04:03.000123",
        )
        self.assertEqual(migration.convert(date(2026, 12, 1)), "2026-12-01")
        self.assertEqual(migration.convert(UUID(int=42)), "0000000000000000000000000000002a")
        self.assertEqual(migration.convert(ipaddress.ip_address("::1")), "::1")
        for value in (None, "null", '{"作者": "甲"}', 42, 1.5):
            self.assertEqual(migration.convert(value), value)

    def test_existing_database_or_journal_is_never_overwritten(self):
        with TemporaryDirectory() as root:
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(suffix=suffix):
                    path = Path(root) / f"new{suffix}.sqlite3"
                    existing = Path(f"{path}{suffix}")
                    existing.write_bytes(b"preserve")
                    with self.assertRaises(FileExistsError):
                        migration.migrate(None, path)
                    self.assertEqual(existing.read_bytes(), b"preserve")

    def test_schema_mismatch_fails_before_copy(self):
        source = Mock()
        source.execute.return_value = [("other_table",)]
        with closing(sqlite3.connect(":memory:")) as target:
            target.execute("CREATE TABLE expected_table(id integer primary key)")
            with self.assertRaisesRegex(ValueError, "other_table"):
                migration.tables(source, target)

    def test_failed_check_removes_incomplete_file(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "new.sqlite3"
            with (
                patch.object(migration, "connection"),
                patch.object(migration, "prepare_schema"),
                patch.object(migration, "transfer", side_effect=[None, ValueError("mismatch")]),
                self.assertRaisesRegex(ValueError, "mismatch"),
            ):
                migration.migrate(None, path)
            self.assertFalse(path.exists())
