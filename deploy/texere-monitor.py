"""從另一台主機執行 Texere 外部驗收。只需 Python 標準函式庫，不讀取站台或資料庫憑證。"""
import argparse
import hashlib
import http.client
import json
import os
import re
import signal
import smtplib
import ssl
import sys
import time
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit


class Unhealthy(Exception):
    """只有由程式產生的固定說明才會送入外部通知。"""


def parse_origin(origin):
    try:
        url = urlsplit(origin)
        if (
            not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", origin)
            or not url.hostname or url.port == 0 or url.hostname.startswith(".")
        ):
            raise ValueError
    except ValueError:
        raise SystemExit("請提供只含網域或 IPv4 與選用埠號的 HTTPS 來源。") from None
    return url.hostname, url.port or 443


def check_site(origin, warn_days):
    host, port = parse_origin(origin)
    context = ssl.create_default_context()
    expiring = False

    def fetch(label, path, mime, limit):
        nonlocal expiring
        try:
            with closing(http.client.HTTPSConnection(host, port, timeout=8, context=context)) as conn:
                conn.connect()
                expiry = ssl.cert_time_to_seconds(conn.sock.getpeercert()["notAfter"])
                if expiry - time.time() < warn_days * 86400:
                    expiring = True
                conn.request("GET", path, headers={"User-Agent": "Texere-Monitor/1", "Accept-Encoding": "identity"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise Unhealthy(f"{label} HTTP {response.status}")
                    if response.headers.get_content_type() != mime:
                        raise Unhealthy(f"{label} 回應格式異常")
                    data = response.read(limit + 1)
                    if not data or len(data) > limit:
                        raise Unhealthy(f"{label} 回應大小異常")
                    return data
        except (OSError, http.client.HTTPException) as exc:
            raise Unhealthy(f"{label} 連線失敗（{type(exc).__name__}）") from None

    payload = fetch("健康檢查", "/healthz", "application/json", 16384)
    try:
        status = json.loads(payload)
    except ValueError:
        raise Unhealthy("健康檢查回應無法解析") from None
    checks = status.get("checks") if isinstance(status, dict) else None
    if not isinstance(checks, dict) or status.get("status") != "ok" or any(
        checks.get(key) != "ok" for key in ("database", "cache")
    ):
        raise Unhealthy("健康檢查未通過")
    html = fetch("首頁", "/", "text/html", 4 * 1024 * 1024)
    version = re.search(rb"""href=["']/static/css/texere\.css\?v=([a-f0-9]{12})["']""", html)
    if not version:
        raise Unhealthy("首頁缺少版本化的主要樣式表")
    digest = version[1].decode("ascii")
    css = fetch("樣式表", "/static/css/texere.css?v=" + digest, "text/css", 2 * 1024 * 1024)
    if hashlib.sha256(css).hexdigest()[:12] != digest:
        raise Unhealthy("樣式表內容與首頁版本不符")
    if expiring:
        raise Unhealthy(f"TLS 憑證剩餘效期不足 {warn_days} 天")


def send_alert(origin, state, *, test=False):
    host = os.environ["MONITOR_SMTP_HOST"]
    port = int(os.environ.get("MONITOR_SMTP_PORT", "587"))
    recipients = [item.strip() for item in os.environ["MONITOR_TO"].split(",") if item.strip()]
    if not host or not recipients or not os.environ["MONITOR_FROM"]:
        raise ValueError
    subject = "測試通知" if test else ("站台異常" if state else "服務恢復")
    message = EmailMessage()
    message["Subject"] = f"[Texere] {subject}"
    message["From"] = os.environ["MONITOR_FROM"]
    message["To"] = ", ".join(recipients)
    message.set_content(origin + "\n" + (state or "TLS、健康檢查、首頁及樣式表均已通過。"))
    context = ssl.create_default_context()
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=10)
    with server:
        if port != 465:
            server.starttls(context=context)
        if os.environ.get("MONITOR_SMTP_USER"):
            server.login(os.environ["MONITOR_SMTP_USER"], os.environ["MONITOR_SMTP_PASSWORD"])
        if server.send_message(message):
            raise smtplib.SMTPException("收件人拒收")


def alert_on_change(directory, origin, state):
    """首次故障、異常改變、持續六小時或已恢復才通知。寄信失敗保留前一狀態以便重試。"""
    path = directory / "status.json"
    previous = {}
    if path.exists():
        previous = json.loads(path.read_text())
    now = int(time.time())
    if previous.get("origin") != origin:
        previous = {}
    if state == previous.get("state", "") and (not state or now - previous["at"] < 21600):
        return
    send_alert(origin, state)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"state": state, "origin": origin, "at": now}))
    temp.replace(path)


def deadline(*_):
    raise Unhealthy("站台回應超過 30 秒")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default=os.getenv("MONITOR_ORIGIN", ""))
    parser.add_argument("--warn-days", type=int, default=os.getenv("MONITOR_WARN_DAYS", "2"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="只執行外部驗收，不發送通知")
    mode.add_argument("--test-mail", action="store_true", help="寄出一次監測測試信，略過異常去重")
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    parse_origin(args.origin)
    if not 1 <= args.warn_days <= 365:
        parser.error("憑證門檻必須介於 1 至 365 天。")
    state = ""
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(30)
    try:
        check_site(origin, args.warn_days)
    except Unhealthy as exc:
        state = str(exc)
    finally:
        signal.alarm(0)
    print(state or "外部 HTTPS、健康檢查、首頁及樣式表均已通過。")
    if not args.check_only:
        try:
            if args.test_mail:
                send_alert(origin, state, test=True)
            else:
                alert_on_change(Path(os.environ["STATE_DIRECTORY"]), origin, state)
        except (KeyError, ValueError, OSError, smtplib.SMTPException) as exc:
            print(f"監控通知或狀態更新失敗（{type(exc).__name__}）。", file=sys.stderr)
            return 2
    return 1 if state else 0


if __name__ == "__main__":
    sys.exit(main())
