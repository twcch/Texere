"""Word 稿件的可編輯文字、有效封裝與作者授權邊界。"""
from io import BytesIO
from urllib.parse import unquote
from xml.etree import ElementTree
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .manuscript_docx import DOCX_TYPE, WORD_NS, docx_manuscript
from .models import Book, Chapter, Genre


class DocxExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="docx-author", birth_date="1990-01-01")
        cls.reader = get_user_model().objects.create_user(username="docx-reader", birth_date="1990-01-01")
        cls.book = Book.objects.create(
            owner=cls.author, title="海港稿件", global_prompt="PRIVATE_DOCX_PROMPT", is_public=True,
        )
        cls.second = Chapter.objects.create(book=cls.book, order=2, title="待續", content="草稿內容")
        cls.first = Chapter.objects.create(
            book=cls.book, order=1, title="出航", status=Chapter.Status.DONE,
            # \x0b 是 Word 的手動換行，XML 1.0 不接受；NUL 另由下方不經資料庫的測試涵蓋。
            content='  開頭留白  \n\n<標籤> & 字元\t尾端\r\n# 純文字\x0b',
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)
        self.url = reverse("books:export_book", args=[self.book.pk])

    def test_valid_package_contains_editable_chapters_and_no_external_links(self):
        response = self.client.get(self.url, {"format": "docx"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], DOCX_TYPE)
        self.assertIn("-稿件.docx", unquote(response["Content-Disposition"]))
        self.assertIn("no-store", response["Cache-Control"])
        with ZipFile(BytesIO(response.content)) as package:
            self.assertIsNone(package.testzip())
            for name in package.namelist():
                ElementTree.fromstring(package.read(name))
                self.assertNotIn(b"PRIVATE_DOCX_PROMPT", package.read(name))
            document = ElementTree.fromstring(package.read("word/document.xml"))
            text = [node.text or "" for node in document.iter(f"{{{WORD_NS}}}t")]
            self.assertEqual(text[:4], ["海港稿件", "第一章　出航", "  開頭留白  ", ""])
            self.assertIn("<標籤> & 字元", text)
            self.assertIn("# 純文字\ufffd", text)
            self.assertLess(text.index("第一章　出航"), text.index("第二章　待續（草稿）"))
            self.assertTrue(list(document.iter(f"{{{WORD_NS}}}tab")))
            self.assertNotIn("TargetMode", package.read("word/_rels/document.xml.rels").decode())
            styles = ElementTree.fromstring(package.read("word/styles.xml"))
            self.assertEqual({node.attrib[f"{{{WORD_NS}}}styleId"] for node in styles}, {"Normal", "Title", "Heading1"})

    def test_nul_and_lone_surrogates_are_replaced_instead_of_corrupting_the_package(self):
        # PostgreSQL 的文字欄位存不進 NUL，不經資料庫直接驗封裝函式。
        book = Book(title="含\x00書名")
        chapter = Chapter(book=book, order=1, title="章", status=Chapter.Status.DONE, content="正文\x00結尾\ud800")
        with ZipFile(BytesIO(docx_manuscript(book, [chapter]))) as package:
            document = ElementTree.fromstring(package.read("word/document.xml"))
        text = [node.text or "" for node in document.iter(f"{{{WORD_NS}}}t")]
        self.assertIn("含\ufffd書名", text)
        self.assertIn("正文\ufffd結尾\ufffd", text)

    def test_generating_block_does_not_return_a_partial_document(self):
        Chapter.objects.filter(pk=self.second.pk).update(status=Chapter.Status.GENERATING)
        response = self.client.get(self.url, {"format": "docx"})
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("Content-Disposition", response)

    def test_non_author_cannot_download_public_or_private_manuscript(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.url, {"format": "docx"}).status_code, 404)
        self.book.is_public = False
        self.book.save(update_fields=["is_public"])
        self.assertEqual(self.client.get(self.url, {"format": "docx"}).status_code, 404)

    def test_author_cannot_export_when_age_access_is_revoked(self):
        genre = Genre.objects.create(name="DOCX 限制級", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        self.author.birth_date = "2010-01-01"
        self.author.save(update_fields=["birth_date"])
        response = self.client.get(self.url, {"format": "docx"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("Content-Disposition", response)
