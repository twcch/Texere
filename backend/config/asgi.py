"""ASGI 進入點。

章節生成與 AI 對話都是長時間的 SSE 串流，部署在 ASGI 伺服器（uvicorn／daphne）下
比 WSGI 更省連線資源；用哪一種都跑得起來，這裡只負責把 application 交出去。
"""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_asgi_application()
