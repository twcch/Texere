"""資料庫設定：只接受 TEXERE_DATABASE_URL 的 postgres:// 網址，漏設或寫錯都拒絕啟動。"""
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from core import env


class ParseDatabaseUrlTests(SimpleTestCase):
    def test_postgres_url_becomes_django_connection_settings(self):
        for scheme in ("postgres", "postgresql"):
            with self.subTest(scheme=scheme):
                self.assertEqual(
                    env.parse_database_url(f"{scheme}://texere_app:s3cret@db.internal:6543/texere"),
                    {
                        "ENGINE": "django.db.backends.postgresql",
                        "NAME": "texere",
                        "USER": "texere_app",
                        "PASSWORD": "s3cret",
                        "HOST": "db.internal",
                        "PORT": "6543",
                    },
                )

    def test_percent_encoded_credentials_are_decoded(self):
        config = env.parse_database_url("postgres://us%40er:p%40ss%2Fw%3Ard@127.0.0.1:5432/texere")
        self.assertEqual(config["USER"], "us@er")
        self.assertEqual(config["PASSWORD"], "p@ss/w:rd")

    def test_missing_credentials_and_port_fall_back_to_driver_defaults(self):
        self.assertEqual(
            env.parse_database_url("postgres://127.0.0.1/texere"),
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "texere",
                "USER": "",
                "PASSWORD": "",
                "HOST": "127.0.0.1",
                "PORT": "",
            },
        )

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(env.parse_database_url("  postgres://u:p@127.0.0.1:5432/texere\n")["NAME"], "texere")

    def test_unsupported_or_incomplete_urls_refuse_to_start(self):
        for label, url in (
            ("其他資料庫", "mysql://u:p@127.0.0.1:3306/texere"),
            ("SQLite 網址", "sqlite:///data/db.sqlite3"),
            ("沒有協定", "texere"),
            ("沒有資料庫名稱", "postgres://u:p@127.0.0.1:5432"),
            ("只有斜線", "postgres://u:p@127.0.0.1:5432/"),
            ("連接埠不是數字", "postgres://u:p@127.0.0.1:port/texere"),
            ("查詢參數會被忽略", "postgres://u:p@127.0.0.1:5432/texere?sslmode=require"),
        ):
            with self.subTest(label):
                with self.assertRaises(ImproperlyConfigured):
                    env.parse_database_url(url)

    def test_missing_url_refuses_to_start_and_names_the_variable(self):
        for raw in (None, "", "  \n"):
            with self.subTest(raw=raw):
                with self.assertRaisesMessage(ImproperlyConfigured, "必須設定 TEXERE_DATABASE_URL"):
                    env.parse_database_url(raw)

    def test_error_message_never_contains_the_password(self):
        for url in (
            "mysql://u:hunter2@127.0.0.1:3306/texere",
            "postgres://u:hunter2@127.0.0.1:5432",
            "postgres://u:hunter2@127.0.0.1:port/texere",
            "postgres://u:hunter2@127.0.0.1:5432/texere?sslmode=require",
        ):
            with self.subTest(url=url.split("@")[1]):
                with self.assertRaises(ImproperlyConfigured) as raised:
                    env.parse_database_url(url)
                self.assertNotIn("hunter2", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
