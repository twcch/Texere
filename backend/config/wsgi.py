"""WSGI 進入點（gunicorn／uWSGI 等傳統部署用）。

SSE 串流在 WSGI 下會整段佔住一個 worker，串流量大時請改用 config.asgi。
"""
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()
