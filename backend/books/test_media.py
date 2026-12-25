"""封面上傳：驗證、裁切成 2:3 的 WebP、取代圖庫封面、可移除；列表查詢不逐本補查封面欄位。"""
import io
import struct
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from books.duplication import duplicate_book
from books.following import _book_cards
from books.models import Book, Chapter
from books.publication import publication_context
from books.testing import publish_chapters
from core.media import MAX_PIXELS

User = get_user_model()
MEDIA = tempfile.mkdtemp(prefix="texere-media-")


def image_file(width=400, height=600, fmt="PNG", name="cover.png", color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")


def png_claiming(width, height):
    """只在檔頭宣告尺寸的 PNG：不必真的產生上億像素，也不到 100 bytes。"""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    content = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")
    return SimpleUploadedFile("bomb.png", content, content_type="image/png")


@override_settings(MEDIA_ROOT=MEDIA)
class CoverUploadTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username="cover-up", birth_date="1990-01-01")
        self.other = User.objects.create_user(username="cover-other", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.author, title="上傳封面作品", is_public=True, cover_key="rose")
        publish_chapters(Chapter.objects.create(book=self.book, status=Chapter.Status.DONE, content="正文", word_count=2))
        self.url = reverse("books:book_cover", args=[self.book.pk])
        self.client.force_login(self.author)

    def upload(self, file):
        return self.client.post(self.url, {"action": "upload", "cover_image": file})

    def test_valid_upload_is_cropped_to_webp_and_replaces_the_gallery_cover(self):
        response = self.upload(image_file(900, 900, "JPEG", "photo.jpg"))
        self.assertEqual(response.status_code, 302)
        self.book.refresh_from_db()
        self.assertTrue(self.book.cover_image.name.startswith(f"covers/{self.book.pk}/"))
        self.assertTrue(self.book.cover_image.name.endswith(".webp"))
        with Image.open(self.book.cover_image.path) as stored:
            self.assertEqual((stored.format, stored.size), ("WEBP", (600, 900)))
        page = self.client.get(self.url)
        self.assertContains(page, self.book.cover_image.url)
        detail = self.client.get(reverse("books:book_detail", args=[self.book.pk]))
        self.assertContains(detail, self.book.cover_image.url)
        # 分享圖換成直式封面，尺寸與替代文字要跟著換，不能沿用全站橫式分享圖的 1200×630。
        for name, value in (
            ("image", f"http://testserver{self.book.cover_image.url}"),
            ("image:width", 600), ("image:height", 900), ("image:alt", "上傳封面作品"),
        ):
            self.assertContains(detail, f'<meta property="og:{name}" content="{value}">', html=True)
        self.assertNotContains(detail, "cover-rose.webp")

    def test_remove_clears_the_upload_and_falls_back_to_the_gallery(self):
        self.upload(image_file())
        self.book.refresh_from_db()
        path = self.book.cover_image.path
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {"action": "remove"})
        self.assertEqual(response.status_code, 302)
        self.book.refresh_from_db()
        self.assertFalse(self.book.cover_image)
        self.assertFalse(__import__("os").path.exists(path))
        self.assertContains(self.client.get(self.url), "cover-rose.webp")

    def test_replacing_cover_deletes_previous_file_without_changing_book_timestamps(self):
        self.upload(image_file())
        self.book.refresh_from_db()
        old_path = Path(self.book.cover_image.path)
        updated_at = self.book.updated_at
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload(image_file())
            self.assertTrue(old_path.exists())
        self.assertEqual(response.status_code, 302)
        self.book.refresh_from_db()
        self.assertTrue(Path(self.book.cover_image.path).exists())
        self.assertFalse(old_path.exists())
        self.assertEqual(self.book.updated_at, updated_at)

    def test_invalid_oversized_or_tiny_files_are_rejected_without_changes(self):
        bogus = SimpleUploadedFile("notes.png", b"<html>not an image</html>", content_type="image/png")
        self.assertEqual(self.upload(bogus).status_code, 400)
        self.assertEqual(self.upload(image_file(100, 150)).status_code, 400)
        huge = SimpleUploadedFile("huge.png", b"\\x89PNG" + b"0" * (3 * 1024 * 1024 + 1), content_type="image/png")
        self.assertEqual(self.upload(huge).status_code, 400)
        self.book.refresh_from_db()
        self.assertFalse(self.book.cover_image)
        self.assertEqual(self.book.cover_key, "rose")

    def test_small_files_that_unpack_into_huge_images_are_rejected_before_decoding(self):
        """檔案大小擋不住「幾百 KB 解開後上億像素」的圖；要在解碼之前就依檔頭尺寸拒絕。"""
        self.assertEqual(self.upload(png_claiming(20_000, 20_000)).status_code, 400)
        with patch("core.media.MAX_PIXELS", 400 * 600 - 1), patch("PIL.ImageFile.ImageFile.load") as decode:
            self.assertEqual(self.upload(image_file(400, 600)).status_code, 400)
            decode.assert_not_called()
        self.book.refresh_from_db()
        self.assertFalse(self.book.cover_image)

    def test_full_frame_camera_photos_are_still_within_the_limit(self):
        self.assertGreaterEqual(MAX_PIXELS, 6240 * 4160)

    def test_strangers_cannot_upload_and_duplicates_copy_the_file(self):
        self.client.force_login(self.other)
        self.assertEqual(self.upload(image_file()).status_code, 404)
        self.client.force_login(self.author)
        self.upload(image_file())
        self.book.refresh_from_db()
        copied = duplicate_book(self.book)
        copied.refresh_from_db()
        self.assertTrue(copied.cover_image)
        self.assertNotEqual(copied.cover_image.name, self.book.cover_image.name)
        self.assertTrue(__import__("os").path.exists(copied.cover_image.path))

    def test_card_projections_include_the_upload_so_lists_do_not_requery(self):
        self.upload(image_file())
        card = _book_cards(Book.objects.filter(pk=self.book.pk)).get()
        self.assertNotIn("cover_image", card.get_deferred_fields())
        context = publication_context(self.book.pk)
        self.assertNotIn("cover_image", context["book"].get_deferred_fields())
