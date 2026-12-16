"""專案根目錄的 .env：補進環境變數供 settings 讀取，已存在的變數優先，格式錯誤拒絕啟動。"""
import importlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from core import env


class LoadEnvFileTests(SimpleTestCase):
    def load(self, content, environ=None):
        environ = {} if environ is None else environ
        with TemporaryDirectory(prefix="texere-env-file-") as directory:
            path = Path(directory) / ".env"
            path.write_text(content, encoding="utf-8")
            env.load_env_file(path, environ)
        return environ

    def test_missing_file_changes_nothing(self):
        environ = {"KEEP": "1"}
        with TemporaryDirectory(prefix="texere-env-file-") as directory:
            env.load_env_file(Path(directory) / ".env", environ)
        self.assertEqual(environ, {"KEEP": "1"})

    def test_key_value_lines_are_loaded_and_comments_and_blank_lines_skipped(self):
        loaded = self.load(
            "# 本機設定\n"
            "\n"
            "TEXERE_DATABASE_URL=postgres://u:p@127.0.0.1:5432/texere\n"
            "  SPACED = padded value  \n"
            'QUOTED="double quoted"\n'
            "SINGLE='single quoted'\n"
            "WITH_EQUALS=a=b=c\n"
            "EMPTY=\n"
        )
        self.assertEqual(loaded, {
            "TEXERE_DATABASE_URL": "postgres://u:p@127.0.0.1:5432/texere",
            "SPACED": "padded value",
            "QUOTED": "double quoted",
            "SINGLE": "single quoted",
            "WITH_EQUALS": "a=b=c",
            "EMPTY": "",
        })

    def test_variables_already_in_the_environment_win_even_when_empty(self):
        # 空字串也算「已設定」：在 shell 設成空的，就能蓋掉 .env 裡的值。
        loaded = self.load(
            "KEEP=from file\nBLANK=from file\nNEW=from file\n",
            {"KEEP": "from shell", "BLANK": ""},
        )
        self.assertEqual(loaded, {"KEEP": "from shell", "BLANK": "", "NEW": "from file"})

    def test_malformed_lines_refuse_to_start_and_name_the_line_without_its_content(self):
        for label, bad_line in (
            ("沒有等號", "hunter2"),
            ("鍵以數字開頭", "1BAD=hunter2"),
            ("shell 的 export 寫法", "export SECRET=hunter2"),
            ("沒有鍵", "=hunter2"),
        ):
            with self.subTest(label):
                with self.assertRaises(ImproperlyConfigured) as raised:
                    self.load(f"GOOD=1\n{bad_line}\n")
                self.assertIn("第 2 行", str(raised.exception))
                self.assertNotIn("hunter2", str(raised.exception))


class SettingsEnvFileTests(SimpleTestCase):
    def test_settings_read_the_project_env_file_before_connecting_the_database(self):
        module = importlib.import_module("config.settings")
        seen = []

        def from_file(path, environ=None):
            seen.append(path)
            os.environ.setdefault("TEXERE_DATABASE_URL", "postgres://u:p@db.example:6543/from_env_file")

        try:
            with mock.patch.dict(os.environ), mock.patch.object(env, "load_env_file", from_file):
                os.environ.pop("TEXERE_DATABASE_URL", None)
                importlib.reload(module)
                database = dict(module.DATABASES["default"])
        finally:
            importlib.reload(module)  # 以真正的環境重新執行一次，模組不留下測試用的值
        self.assertEqual(seen, [settings.PROJECT_ROOT / ".env"])
        self.assertEqual(
            (database["ENGINE"], database["NAME"], database["HOST"], database["PORT"]),
            ("django.db.backends.postgresql", "from_env_file", "db.example", "6543"),
        )
