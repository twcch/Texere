#!/usr/bin/env python
"""Django 的指令列入口。

所有 `python manage.py <指令>` 都由這裡轉交給 Django；設定模組固定指向 config.settings。
本專案自訂的指令有 `bootstrap`（種入預設文案、提示詞與示範資料）與
`purge_ai_logs`（依保留天數清除 AI 呼叫記錄鏈）。
"""
import os
import sys


def main():
    """設好設定模組後，把指令列參數原樣交給 Django 處理。"""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        # 幾乎都是忘了啟動虛擬環境；訊息保留 Django 原文，搜尋得到的人比較多
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
