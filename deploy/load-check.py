"""本機混合負載演練。只接受自己建立的 loopback socket，不讀 .env、不寄信或呼叫模型。"""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from math import ceil
from pathlib import Path
from threading import Barrier

import requests

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
HOST = "stories.example"
HEADERS = {"Host": HOST, "Origin": f"https://{HOST}", "X-Forwarded-Proto": "https", "Connection": "close"}


def seed():
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from django.middleware.csrf import get_token
    from django.test import Client, RequestFactory

    from accounts.models import User
    from books.models import Book, Chapter, LlmModel
    from books.testing import publish_chapters
    from chat.models import Conversation
    from core.models import SiteConfiguration

    call_command("check", deploy=True, fail_level="WARNING")
    call_command("migrate", verbosity=0, interactive=False)
    site = SiteConfiguration.get()
    site.openrouter_api_key = "local-test"
    site.chat_enabled = True
    site.save()
    model = LlmModel.objects.create(name="local", vendor="test", openrouter_id="test/local", rate_per_kchars=1)
    actors = []
    for i in range(50):
        author = User.objects.create_user(f"author{i}", birth_date="1990-01-01", credits=1000)
        conversation = Conversation.objects.create(owner=author, model=model)
        client = Client()
        client.force_login(author)
        session = client.cookies[settings.SESSION_COOKIE_NAME].value
        csrf = get_token(RequestFactory().get("/"))
        headers = {**HEADERS, "X-CSRFToken": csrf, "Cookie": (
            f"{settings.SESSION_COOKIE_NAME}={session}; {settings.CSRF_COOKIE_NAME}={csrf}"
        )}
        actors.append((f"/api/chat/conversations/{conversation.pk}/messages/", headers))
    books = Book.objects.bulk_create([Book(owner=author, title=f"書籍 {i}", is_public=True) for i in range(120)])
    for book in books:
        publish_chapters(Chapter.objects.bulk_create([
            Chapter(book=book, order=n, title=f"章節 {n}", content="文" * 600, word_count=600,
                    status="done" if n <= 40 else "draft") for n in range(1, 51)
        ]))
    connection.close()
    return actors


@contextmanager
def server(work):
    # 覆寫模型邊界，額外停用向外傳送 HTTP。實際走 Django 的預扣、串流、結算與排隊。
    (work / "fixture.py").write_text(f"""
import sys, time, requests
sys.path.insert(0, {str(BACKEND)!r})
import core.env
core.env.load_env_file = lambda _: None
from config.wsgi import application
from chat import responding

def reply(*args, **kwargs):
    for _ in range(4):
        time.sleep(.25)
        yield "合成回應"

def blocked(*args, **kwargs):
    raise AssertionError("external HTTP disabled")

responding.llm.stream_chat = reply
requests.sessions.Session.request = blocked
""")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        command = [sys.executable, "-m", "gunicorn", "fixture:application", "--bind", f"fd://{fd}",
                   "--workers", "1", "--worker-class", "gthread", "--threads", "16", "--no-control-socket"]
        worker = subprocess.Popen(command, cwd=work, pass_fds=(fd,))
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(base + "/healthz", headers=HEADERS, timeout=10, allow_redirects=False)
            response.raise_for_status()
            assert response.json()["status"] == "ok"
        yield base
    finally:
        worker.terminate()
        worker.wait(timeout=15)


def exercise(base, actors):
    barrier = Barrier(len(actors), timeout=15)

    def visit(pair):
        i, (path, headers) = pair
        with requests.Session() as session:
            session.trust_env = False

            def post(endpoint, data, **extra):
                return session.post(base + endpoint, json=data, headers={**headers, **extra},
                                    allow_redirects=False, timeout=30)

            barrier.wait()
            start = time.monotonic()
            if i % 2:
                r = session.get(base + ("/books/" if i % 4 == 1 else "/"), headers=headers,
                                allow_redirects=False, timeout=30)
                assert r.status_code == 200 and "no-store" in r.headers.get("Cache-Control", ""), r.status_code
                return "page", time.monotonic() - start, False
            token = "join"
            while time.monotonic() - start < 60:
                response = post(path, {"text": "合成測試"}, **{"X-Texere-Queue": token})
                if response.status_code == 200:
                    events = [json.loads(x[5:]) for x in response.text.splitlines() if x.startswith("data:")]
                    assert events[-1].get("done") and "error" not in events[-1], "stream incomplete"
                    return "stream", time.monotonic() - start, token != "join"
                assert response.status_code == 429, response.status_code
                token = response.json()["error"]["queue"]["token"]
                while time.monotonic() - start < 60:
                    time.sleep(.5)
                    status = post("/api/ai/queue/", {"action": "poll", "token": token})
                    assert status.status_code == 200, status.status_code
                    if status.json()["ready"]:
                        break
            raise TimeoutError("queue never drained")

    with ThreadPoolExecutor(max_workers=len(actors)) as pool:
        results = list(pool.map(visit, enumerate(actors)))
    summary = {"clients": len(actors), "queued": sum(queued for _, _, queued in results)}
    for label in ("page", "stream"):
        values = sorted(elapsed for kind, elapsed, _ in results if kind == label)
        summary[label + "_p95_ms"] = round(values[ceil(.95 * len(values)) - 1] * 1000)
    print(json.dumps(summary), flush=True)


def run(work):
    for key in list(os.environ):
        if key.startswith(("DJANGO_", "TEXERE_", "GUNICORN_")):
            del os.environ[key]
    os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_DEBUG="0",
                      DJANGO_SECRET_KEY=secrets.token_urlsafe(64), DJANGO_ALLOWED_HOSTS=HOST,
                      DJANGO_TRUST_X_FORWARDED_PROTO="1", TEXERE_ECPAY_ENABLED="0",
                      TEXERE_SQLITE_PATH=str(work / "test.sqlite3"), TEXERE_DATABASE_URL="")
    sys.path.insert(0, str(BACKEND))
    import django

    import core.env

    core.env.load_env_file = lambda _: None
    django.setup()
    from django.db import connection

    from accounts.models import CreditReservation

    assert Path(connection.settings_dict["NAME"]) == work / "test.sqlite3"
    actors = seed()
    with server(work) as base:
        for count in (10, 30, 50):
            exercise(base, actors[:count])
    assert not CreditReservation.objects.filter(status="pending").exists(), "unsettled holds"
    with connection.cursor() as cursor:
        assert cursor.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not cursor.execute("PRAGMA foreign_key_check").fetchall()
    connection.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("請以一般模式執行檢查。")
    with tempfile.TemporaryDirectory(prefix="texere-load-") as directory:
        run(Path(directory))
