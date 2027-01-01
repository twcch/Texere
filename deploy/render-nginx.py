"""從正式站明列的 Host 產生 nginx 設定，不載入 Django 或執行環境檔。"""
import ipaddress
import re
import sys
from pathlib import Path


def allowed_hosts(env_file: Path) -> list[str]:
    values = [
        line.strip().partition("=")[2].strip()
        for line in env_file.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("DJANGO_ALLOWED_HOSTS=")
    ]
    if len(values) != 1:
        raise SystemExit("請在環境檔設定一行 DJANGO_ALLOWED_HOSTS。")
    hosts = []
    for value in values[0].split(","):
        host = value.strip().lower()
        if host in {"localhost", "127.0.0.1"}:
            continue
        # 只接受完整、明列的 ASCII 主機名。不可讓環境檔內容成為 nginx 指令。
        labels = host.split(".")
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
        ):
            raise SystemExit("DJANGO_ALLOWED_HOSTS 只接受以逗號分隔的完整網域或 IPv4 位址。")
        if all(label.isdigit() for label in labels):
            try:
                ip = ipaddress.IPv4Address(host)
            except ValueError:
                raise SystemExit("DJANGO_ALLOWED_HOSTS 的 IPv4 位址無效。") from None
            if ip.is_unspecified or ip.is_loopback:
                raise SystemExit("DJANGO_ALLOWED_HOSTS 必須明列可供外部連線的 IPv4 位址。")
        if host not in hosts:
            hosts.append(host)
    if not hosts:
        raise SystemExit("DJANGO_ALLOWED_HOSTS 必須包含對外的網域或 IPv4 位址。")
    return hosts


def render(env_file: Path, nginx_version: str) -> str:
    version = re.search(r"nginx/(\d+)\.(\d+)\.(\d+)", nginx_version)
    if not version:
        raise SystemExit("無法確認 nginx 版本。")
    site = Path(__file__).with_name("nginx-texere.conf").read_text(encoding="utf-8")
    # 前綴使單段主機名也不會被當作 nginx map 的 default、include 等保留字。
    entries = "\n".join(f"    host:{host} 1;" for host in allowed_hosts(env_file))
    site = site.replace("    # TEXERE_ALLOWED_HOSTS", entries)
    # Ubuntu 24.04 等仍使用 1.24 的主機，HTTP/2 必須寫在 listen 指令上。
    if tuple(map(int, version.groups())) < (1, 25, 1):
        site = site.replace("    http2 on;\n", "").replace("443 ssl default_server;", "443 ssl http2 default_server;")
    return site


if __name__ == "__main__":
    sys.stdout.write(render(Path(sys.argv[1]), sys.argv[2]))
