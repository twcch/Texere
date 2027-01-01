"""SQLite 檔案位置與寫入鎖設定。"""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase

from core.env import sqlite_path


class SQLiteSettingsTests(SimpleTestCase):
    def test_default_and_override(self):
        with TemporaryDirectory() as directory:
            data = Path(directory)
            self.assertEqual(sqlite_path(" ", data), data / "db.sqlite3")
            self.assertEqual(sqlite_path(f" {data}/other.sqlite3 ", data), data / "other.sqlite3")

    def test_refuses_relative_paths_directories_and_public_files(self):
        with TemporaryDirectory() as directory:
            data = Path(directory)
            (data / "media").mkdir()
            (data / "link").symlink_to(data / "media")
            for path in ("db.sqlite3", data, data / "link/db", data / "cache/../staticfiles/db"):
                with self.subTest(path=path), self.assertRaises(ImproperlyConfigured):
                    sqlite_path(str(path), data)

    def test_writers_wait_before_reading(self):
        self.assertEqual(connection.vendor, "sqlite")
        self.assertEqual(connection.settings_dict["OPTIONS"]["transaction_mode"], "IMMEDIATE")
        self.assertGreater(connection.settings_dict["OPTIONS"]["timeout"], 0)
