"""每日摘要信：只寄給已驗證信箱且開啟選項、確有未讀的會員，一天最多一封。"""
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from books.experience_models import InboxPreference
from books.follow_models import AuthorFollow
from books.models import Book, Chapter
from books.testing import publish_chapters

User = get_user_model()


@override_settings(EMAIL_ENABLED=True, DEFAULT_FROM_EMAIL="noreply@example.com", TEXERE_PUBLIC_BASE_URL="https://texere.example")
class UpdateDigestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username="digest-author", birth_date="1990-01-01")
        self.reader = User.objects.create_user(
            username="digest-reader", email="reader@example.com", birth_date="1990-01-01",
            email_verified_at=timezone.now(),
        )
        InboxPreference.objects.create(user=self.reader, email_digest=True)
        AuthorFollow.objects.create(user=self.reader, author=self.author)
        self.book = Book.objects.create(owner=self.author, title="更新中的書", is_public=True)
        publish_chapters(Chapter.objects.create(book=self.book, status=Chapter.Status.DONE, content="新章"))

    def test_digest_goes_to_opted_in_verified_members_with_unread_items_once_a_day(self):
        call_command("send_update_digests", verbosity=0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reader@example.com"])
        self.assertIn("/my/inbox/", mail.outbox[0].body)
        self.assertNotIn("新章", mail.outbox[0].body)
        call_command("send_update_digests", verbosity=0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIsNotNone(InboxPreference.objects.get(user=self.reader).digest_sent_at)

    def test_members_without_verification_opt_in_or_unread_are_skipped(self):
        other = User.objects.create_user(username="silent", email="s@example.com", birth_date="1990-01-01")
        InboxPreference.objects.create(user=other, email_digest=True)  # 未驗證信箱
        self.reader.email_verified_at = None
        self.reader.save(update_fields=["email_verified_at"])
        call_command("send_update_digests", verbosity=0)
        self.assertEqual(mail.outbox, [])
        self.reader.email_verified_at = timezone.now()
        self.reader.save(update_fields=["email_verified_at"])
        InboxPreference.objects.filter(user=self.reader).update(email_digest=False)
        call_command("send_update_digests", verbosity=0)
        self.assertEqual(mail.outbox, [])
