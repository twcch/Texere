"""帶版本戳記的靜態檔網址：內容雜湊、正式環境的程序內快取與找不到檔案的退路。"""
import os
import shutil
import tempfile
from pathlib import Path

from django.template import Context, Template
from django.test import SimpleTestCase, override_settings

from core.templatetags import sitetext


class StaticVersionTests(SimpleTestCase):
    def setUp(self):
        self.static_dir = Path(tempfile.mkdtemp())
        (self.static_dir / "css").mkdir()
        self.file = self.static_dir / "css" / "demo.css"
        self.file.write_text("a { color: red; }", encoding="utf-8")
        sitetext.clear_static_version_cache()
        self.addCleanup(sitetext.clear_static_version_cache)
        self.addCleanup(shutil.rmtree, self.static_dir, ignore_errors=True)
        self.settings_override = override_settings(STATICFILES_DIRS=[self.static_dir])
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    @staticmethod
    def render(path="css/demo.css"):
        return Template("{% load sitetext %}{% static_v path %}").render(Context({"path": path}))

    @override_settings(DEBUG=True)
    def test_stamp_follows_file_content_rather_than_modification_time(self):
        first = self.render()
        base, stamp = first.split("?v=")
        self.assertEqual(base, "/static/css/demo.css")
        self.assertRegex(stamp, r"^[0-9a-f]{12}$")
        # 只動 mtime（部署重新取出檔案就是這種情況）不改網址，長期快取仍然有效。
        os.utime(self.file, (0, 0))
        self.assertEqual(self.render(), first)
        self.file.write_text("a { color: blue; }", encoding="utf-8")
        second = self.render()
        self.assertNotEqual(second, first)
        self.assertTrue(second.startswith("/static/css/demo.css?v="))

    @override_settings(DEBUG=False)
    def test_production_computes_each_stamp_once_per_process(self):
        first = self.render()
        self.file.write_text("a { color: blue; }", encoding="utf-8")
        self.assertEqual(self.render(), first, "正式環境不為每次 render 重讀檔案")
        sitetext.clear_static_version_cache()
        self.assertNotEqual(self.render(), first, "程序重啟（快取清空）後才反映新內容")

    @override_settings(DEBUG=True)
    def test_debug_reflects_edits_immediately(self):
        first = self.render()
        self.file.write_text("a { color: blue; }", encoding="utf-8")
        self.assertNotEqual(self.render(), first)

    @override_settings(DEBUG=False)
    def test_missing_file_returns_plain_url_without_stamp(self):
        self.assertEqual(self.render("css/missing.css"), "/static/css/missing.css")
        # 之後補上檔案的情況留給下一次部署；這一輪程序不反覆找同一個不存在的路徑。
        (self.static_dir / "css" / "missing.css").write_text("b {}", encoding="utf-8")
        self.assertEqual(self.render("css/missing.css"), "/static/css/missing.css")
