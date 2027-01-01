"""不讀取網站的實際資料，測試本機整站備份與還原。"""
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


class BackupSiteTests(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.media = self.data / "media"
        self.db = self.data / "site.sqlite3"
        self.enterContext(override_settings(DATA_DIR=self.data, MEDIA_ROOT=self.media))
        self.enterContext(patch.dict(settings.DATABASES["default"], NAME=self.db))

    def run_command(self, *options):
        call_command("backup_site", *map(str, options), stdout=StringIO(), stderr=StringIO())

    @skipUnless(shutil.which("age") and shutil.which("age-keygen"), "需安裝 age")
    def test_developer_backup_uses_separate_key_and_new_name(self):
        key = self.data / "test-key"
        subprocess.run(["age-keygen", "-o", key], capture_output=True, check=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE test(value TEXT)")
        plain = self.data / "custom.zip"
        encrypted = self.data / "custom.zip.age"
        with patch.dict(os.environ, TEXERE_BACKUP_IDENTITY=str(key)):
            self.run_command("--output", plain)
            self.assertFalse(plain.exists())
            self.assertTrue(encrypted.is_file())
            self.run_command("--verify", encrypted)
            self.run_command("--restore", encrypted, self.data / "new")
            with self.assertRaises(CommandError):
                self.run_command("--output", plain)
        self.assertTrue((self.data / "new/db.sqlite3").is_file())

    def test_live_backup_and_staged_restore_with_media(self):
        cover = self.media / "covers" / "封面.webp"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"image")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE draft (text TEXT)")
            db.execute("INSERT INTO draft VALUES ('test')")
            db.commit()
            self.run_command()
        archive, = (self.data / "backups/site").glob("site-*.zip")
        self.run_command("--verify", archive)
        with self.assertRaisesMessage(CommandError, "缺少必要資料表"):
            self.run_command("--drill", archive)
        target = self.data / "restored"
        self.run_command("--restore", archive, target)
        self.assertEqual((target / "media/covers/封面.webp").read_bytes(), b"image")
        with closing(sqlite3.connect(target / "db.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT * FROM draft").fetchall(), [("test",)])
        with self.assertRaises(CommandError):
            self.run_command("--restore", archive, target)
        with self.assertRaises(CommandError):
            self.run_command("--output", archive)

    def test_missing_database_and_public_targets_are_rejected(self):
        with self.assertRaises(CommandError):
            self.run_command("--output", self.data / "empty.zip")
        self.assertFalse(self.db.exists())
        with self.assertRaisesMessage(CommandError, "公開目錄"):
            self.run_command("--output", self.media / "leak.zip")
        with self.assertRaisesMessage(CommandError, "公開目錄"):
            self.run_command("--restore", "archive.zip", Path(settings.STATIC_ROOT) / "leak")

    def test_inconsistent_references_never_publish_a_new_backup(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                PRAGMA foreign_keys=OFF;
                CREATE TABLE book(id INTEGER PRIMARY KEY);
                CREATE TABLE chapter(book_id INTEGER REFERENCES book(id));
                INSERT INTO chapter VALUES(99);
            """)
        target = self.data / "invalid.zip"
        with self.assertRaisesMessage(CommandError, "外鍵"):
            self.run_command("--output", target)
        self.assertFalse(target.exists())
