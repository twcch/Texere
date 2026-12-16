"""會員頭像：上傳裁成 256×256 WebP，顯示在會員中心與作者頁；可移除，壞檔不接受。"""
import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from books.models import Book, Chapter
from books.testing import publish_chapters
from core.media import process_avatar, replace_image

User = get_user_model()
MEDIA = tempfile.mkdtemp(prefix="texere-avatar-")


def image_file(width=300, height=200):
    buffer = io.BytesIO()
    Image.new("RGBA", (width, height), (10, 120, 200, 255)).save(buffer, "PNG")
    return SimpleUploadedFile("me.png", buffer.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=MEDIA)
class AvatarTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="avatar-user", pen_name="頭像作者", birth_date="1990-01-01")
        book = Book.objects.create(owner=self.user, title="有頭像的作者", is_public=True)
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="正文", word_count=2))
        self.client.force_login(self.user)
        self.url = reverse("accounts:avatar")

    def test_upload_shows_the_avatar_everywhere_and_remove_restores_the_initial(self):
        response = self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        with Image.open(self.user.avatar.path) as stored:
            self.assertEqual((stored.format, stored.size), ("WEBP", (256, 256)))
        self.assertContains(self.client.get(reverse("accounts:account")), self.user.avatar.url)
        self.assertContains(self.client.get(reverse("books:author_detail", args=[self.user.pk])), self.user.avatar.url)
        self.client.post(self.url, {"action": "remove"})
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)
        self.assertContains(self.client.get(reverse("accounts:account")), "頭")

    def test_invalid_file_is_rejected(self):
        bogus = SimpleUploadedFile("x.png", b"nope", content_type="image/png")
        self.assertEqual(self.client.post(self.url, {"action": "upload", "avatar": bogus}).status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)

    def test_replacing_avatar_deletes_the_previous_file_after_commit(self):
        self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        self.user.refresh_from_db()
        old_path = Path(self.user.avatar.path)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {"action": "upload", "avatar": image_file()})
            self.assertTrue(old_path.exists())
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(Path(self.user.avatar.path).exists())
        self.assertFalse(old_path.exists())

    def test_failed_database_update_removes_only_the_new_file(self):
        self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        self.user.refresh_from_db()
        old_name = self.user.avatar.name
        old_path = Path(self.user.avatar.path)
        before = set(old_path.parent.iterdir())
        with patch("django.db.models.query.QuerySet.update", side_effect=DatabaseError("write failed")):
            with self.assertRaises(DatabaseError):
                replace_image(self.user, "avatar", process_avatar(image_file()), queryset=User.objects.filter(pk=self.user.pk))
        self.user.refresh_from_db()
        self.assertEqual(self.user.avatar.name, old_name)
        self.assertEqual(set(old_path.parent.iterdir()), before)
        self.assertTrue(old_path.exists())

    def test_remove_reloads_the_latest_file_even_when_the_caller_has_a_stale_instance(self):
        self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        current = User.objects.get(pk=self.user.pk)
        path = Path(current.avatar.path)
        self.assertFalse(self.user.avatar)
        with self.captureOnCommitCallbacks(execute=True):
            replace_image(self.user, "avatar", None, queryset=User.objects.filter(pk=self.user.pk))
        current.refresh_from_db()
        self.assertFalse(current.avatar)
        self.assertFalse(path.exists())

    def test_cleanup_failure_does_not_remove_the_committed_replacement(self):
        self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        with patch("core.media.delete_file", side_effect=RuntimeError("cleanup failed")):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.url, {"action": "upload", "avatar": image_file()})
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(Path(self.user.avatar.path).exists())
