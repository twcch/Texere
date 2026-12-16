"""發布到期的排程章節。由 systemd 的 texere-publish-scheduled.timer 每兩分鐘執行一次。

    python manage.py publish_scheduled_chapters [--dry-run]
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from books.chapter_publication import publish_due_chapters
from books.models import Chapter


class Command(BaseCommand):
    help = "依排程發布到期的章節；草稿變更、生成中或空稿會略過並留下原因"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只列出到期的章節，不發布。")

    def handle(self, *args, **options):
        now = timezone.now()
        if options["dry_run"]:
            due = Chapter.objects.filter(scheduled_publish_at__lte=now).select_related("book").order_by("scheduled_publish_at")
            for chapter in due:
                self.stdout.write(f"{chapter.book.title}／{chapter.title}（{chapter.scheduled_publish_at:%Y-%m-%d %H:%M}）")
            self.stdout.write(f"共 {due.count()} 章到期。")
            return
        counts = publish_due_chapters(now=now)
        self.stdout.write(self.style.SUCCESS(f"已發布 {counts['published']} 章，略過 {counts['skipped']} 章。"))
