"""使用乾淨、可拋棄的 SQLite 資料庫與本機 HTTP 伺服器跑真實瀏覽器。"""
import json
import logging
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def seed(password):
    from accounts.models import User
    from books.models import Book, Chapter, Character, Genre, LlmModel
    from books.testing import publish_chapters
    from core.models import SiteConfiguration

    config = SiteConfiguration.get()
    config.openrouter_api_key = "smoke-fixture"
    config.save()
    user = User.objects.create_user(username="writer", password=password, birth_date="1990-01-01")
    user.grant_registration_credits(amount=1000)
    User.objects.create_superuser(username="ops", password=password, birth_date="1990-01-01")
    genre = Genre.objects.get_or_create(name="奇幻")[0]
    # 分類列在手機上必須能獨立捲動，含螢幕閱讀器的作品數量標籤。
    for name in ("科幻", "冒險", "武俠", "都市", "懸疑", "愛情"):
        Genre.objects.get_or_create(name=name)
    model = LlmModel.objects.create(name="Smoke", vendor="Test", openrouter_id="test/smoke")
    book = Book.objects.create(owner=user, title="島嶼來信", is_public=True, genre=genre, default_model=model)
    for n, title in enumerate(["啟程", "返航"], 1):
        publish_chapters(Chapter.objects.create(
            book=book, order=n, title=title, content="潮水漸漸漫過港口。\n\n" * 50,
            word_count=450, status=Chapter.Status.DONE,
        ))
    for name in ("阿海", "小嵐"):
        Character.objects.create(book=book, name=name)
    return book.pk


def seed_mobile(book):
    from uuid import uuid4

    from accounts.models import User
    from accounts.reservations import refund, reserve_group, settle
    from books.models import Book, BookBookmark, Chapter
    from books.story_models import CharacterLink
    from books.testing import publish_chapters

    source, target = book.characters.all()
    CharacterLink.objects.create(source=source, target=target, label="旅伴")
    holds = reserve_group(
        book.owner, {"chapter": 20, "notes": 2},
        operation_id=uuid4(), target_id=book.chapters.get(order=1).pk,
    )
    settle(book.owner, holds["chapter"], 12, "測試正文", "Smoke")
    refund(book.owner, holds["notes"])
    author = User.objects.create_user(username="lighthouse", birth_date="1990-01-01")
    serial = Book.objects.create(owner=author, title="燈塔日記", is_public=True)
    BookBookmark.objects.create(user=book.owner, book=serial)
    for n, title in enumerate(("夜航", "靠岸"), 1):
        publish_chapters(Chapter.objects.create(
            book=serial, order=n, title=title, content="燈亮了。", status=Chapter.Status.DONE,
        ))


def reply(model, messages, config, **kwargs):
    if '"threads"' in messages[0]["content"]:
        return json.dumps({"issues": ["出發日期需要核對"], "threads": ["誰寄出那封信？"]})
    return json.dumps({"text": "海風輕拂。"})


def run(tmp):
    import django
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
    from django.core.wsgi import get_wsgi_application
    from django.db import connections

    os.environ.update(
        DJANGO_SETTINGS_MODULE="config.settings", DJANGO_DEBUG="1",
        DJANGO_SECRET_KEY=secrets.token_urlsafe(48), TEXERE_DATABASE_URL="",
        TEXERE_SQLITE_PATH=str(Path(tmp) / "smoke.sqlite3"), TEXERE_ECPAY_ENABLED="0",
    )
    with patch("core.env.load_env_file"):
        django.setup()
    from books.models import Book

    call_command("migrate", interactive=False, verbosity=0)
    password = secrets.token_urlsafe(20)
    book_id = seed(password)
    call_command("run_jobs")
    call_command("check_finops", scheduled=True)
    with (patch("books.services.complete_chat", side_effect=reply),
          patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP request")),
          ThreadedWSGIServer(("127.0.0.1", 0), WSGIRequestHandler) as server):
        server.set_app(StaticFilesHandler(get_wsgi_application()))
        logging.getLogger("django.server").setLevel(logging.WARNING)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            mobile = "--mobile" in sys.argv
            if mobile:
                seed_mobile(Book.objects.get(pk=book_id))
            script = "mobile.cjs" if mobile else "smoke.cjs"
            subprocess.run(
                ["node", str(Path(__file__).with_name(script))],
                env={**os.environ, "SMOKE_BASE": f"http://127.0.0.1:{server.server_port}",
                     "SMOKE_PASSWORD": password, "SMOKE_BOOK": str(book_id)},
                check=True, timeout=150,
            )
            if mobile:
                return
            book = Book.objects.get(title="遠方的信")
            chapter = book.chapters.get(order=1)
            assert chapter.title == "風停的午後"
            assert chapter.prompt == "從信箱中發現信件。"
            assert chapter.content == "初夏。海風輕拂。"
            assert book.threads.filter(text="誰寄出那封信？", resolved=True).exists()
            assert book.owner.transactions.filter(delta__lt=0).count() == 2
        finally:
            server.shutdown()
            thread.join()
            connections.close_all()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="texere-smoke-") as directory:
        run(directory)
