from django.core.management.base import BaseCommand, CommandError

from books.models import Book
from core.media import prepare_cover_variants


class Command(BaseCommand):
    help = "補齊既有 WebP 封面的 240 及 480 像素版本，不覆寫原稿。"

    def handle(self, **options):
        created = errors = 0
        books = Book.objects.exclude(cover_image="").only("cover_image")
        for book in books.iterator(chunk_size=100):
            field = book.cover_image
            try:
                created += prepare_cover_variants(field.storage, field.name)
            except OSError:
                errors += 1
                self.stderr.write(f"作品 {book.pk} 封面讀寫失敗")
        self.stdout.write(f"已處理 {created} 部作品")
        if errors:
            raise CommandError(f"{errors} 部作品的縮圖未完成。")
