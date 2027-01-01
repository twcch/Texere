"""Word 稿件的可編輯文字、有效封裝與作者授權邊界。"""
from io import BytesIO
from unittest.mock import patch
from urllib.parse import unquote
from xml.etree import ElementTree
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from .manuscript_docx import DOCX_TYPE, WORD_NS, _document, docx_manuscript
from .models import Book, Chapter, Genre


class ExportTransactionTests(TransactionTestCase):
    def test_docx_rendering_releases_the_write_lock_and_keeps_the_snapshot(self):
        cache.clear()
        self.addCleanup(cache.clear)
        author = get_user_model().objects.create_user(username="export-snapshot", birth_date="1990-01-01")
        book = Book.objects.create(owner=author, title="匯出前的書名")
        chapter = Chapter.objects.create(book=book, title="第一章", content="匯出前的內容")
        self.client.force_login(author)

        def render(snapshot, chapters):
            self.assertFalse(connection.in_atomic_block)
            Book.objects.filter(pk=book.pk).update(title="匯出中的新書名")
            Chapter.objects.filter(pk=chapter.pk).update(content="匯出中的新內容")
            return _document(snapshot, chapters)

        with patch("books.manuscript_docx._document", side_effect=render) as document:
            response = self.client.get(reverse("books:export_book", args=[book.pk]), {"format": "docx"})
        document.assert_called_once()
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(response.content)) as package:
            xml = package.read("word/document.xml").decode()
        self.assertIn(book.title, xml)
        self.assertIn(chapter.content, xml)
        self.assertNotIn("匯出中的", xml)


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
        # 孤立的代理碼無法編成 UTF-8，不經資料庫直接驗封裝函式。
        book = Book(title="含\x00書名")
        chapter = Chapter(book=book, order=1, title="章", status=Chapter.Status.DONE, content="正文\x00結尾\ud800")
        with ZipFile(BytesIO(docx_manuscript(book, [chapter]))) as package:
            document = ElementTree.fromstring(package.read("word/document.xml"))
        text = [node.text or "" for node in document.iter(f"{{{WORD_NS}}}t")]
        self.assertIn("含\ufffd書名", text)
        self.assertIn("正文\ufffd結尾\ufffd", text)

    def test_large_document_preserves_escaped_runs_tabs_and_final_empty_line(self):
        line = " 🐚 ]]> & </w:t><w:br/> \t\t 海風 "
        chapter = Chapter(book=self.book, title="潮汐", order=1, content=(line + "\r\n") * 1500)
        with ZipFile(BytesIO(docx_manuscript(self.book, [chapter]))) as package:
            document = ElementTree.fromstring(package.read("word/document.xml"))
        paragraphs = list(document.iter(f"{{{WORD_NS}}}p"))
        self.assertEqual(len(paragraphs), 1503)
        self.assertEqual(len(list(document.iter(f"{{{WORD_NS}}}tab"))), 3000)
        self.assertFalse(list(document.iter(f"{{{WORD_NS}}}br")))
        for row in (paragraphs[2], paragraphs[-2]):
            self.assertEqual("\t".join(t.text or "" for t in row.iter(f"{{{WORD_NS}}}t")), line)
        self.assertEqual("".join(paragraphs[-1].itertext()), "")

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
