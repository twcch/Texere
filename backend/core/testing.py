"""測試共用工具；正式程式不匯入這個模組。"""
import sqlite3
from contextlib import ExitStack, contextmanager
from html.parser import HTMLParser
from unittest import mock

from django.contrib import admin
from django.db import OperationalError, connections
from django.urls import reverse


@contextmanager
def keep_database_connection():
    """測試直接呼叫 ``response.close()`` 模擬讀者斷線時，保住測試交易所在的資料庫連線。

    回應關閉會送出 request_finished，Django 掛在上面的 close_old_connections 發現連線還在
    TestCase 的交易裡，就會把連線關掉，之後的查詢得到「the connection is closed」。Django 的測試 client
    自己關閉回應時同樣會先卸下這個處理器（見 django.test.client）；這裡讓它在測試期間不關連線。

    用法：在 ``setUp`` 開頭呼叫 ``self.enterContext(keep_database_connection())``。
    """
    with ExitStack() as stack:
        for connection in connections.all():
            stack.enter_context(mock.patch.object(connection, "close_if_unusable_or_obsolete"))
        yield


def lock_conflict(code=sqlite3.SQLITE_BUSY) -> OperationalError:
    """模擬 Django 包裝原生 SQLite 例外的方式，保留驅動程式的錯誤碼。"""
    error = OperationalError("lock conflict")
    cause = sqlite3.OperationalError("database is locked")
    cause.sqlite_errorcode = code
    error.__cause__ = cause
    return error


class FormValues(HTMLParser):
    """把後台編輯頁的表單欄位抓成 dict，原樣送回去再改幾個欄位（date_joined 之類的必填欄位才齊）。"""

    def __init__(self):
        super().__init__()
        self.values = {}
        self._textarea = None
        self._select = None
        self._multiple = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        name = attributes.get("name")
        if tag == "input" and name and attributes.get("type") not in ("submit", "button"):
            if attributes.get("type") == "checkbox":
                if "checked" in attributes:
                    self.values[name] = attributes.get("value", "on")
            else:
                self.values[name] = attributes.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.values[name] = ""
        elif tag == "select" and name:
            self._select, self._multiple = name, "multiple" in attributes
            if not self._multiple:   # 沒有選取的多選欄位，瀏覽器不會送出
                self.values.setdefault(name, "")
        elif tag == "option" and self._select and "selected" in attributes:
            value = attributes.get("value", "")
            if self._multiple:
                self.values.setdefault(self._select, []).append(value)
            else:
                self.values[self._select] = value

    def handle_endtag(self, tag):
        if tag == "textarea" and self._textarea:   # 瀏覽器會丟掉緊接在 <textarea> 後面的第一個換行
            self.values[self._textarea] = self.values[self._textarea].removeprefix("\n")
            self._textarea = None
        if tag == "select":
            self._select = None

    def handle_data(self, data):
        if self._textarea:
            self.values[self._textarea] += data


def save_in_admin(client, obj, *, while_open=None, while_saving=None, **changes):
    """照瀏覽器的作法在後台改一筆資料：打開編輯頁、改幾個欄位送出。

    while_open 是頁面打開之後、送出之前別的請求做的事；while_saving 則發生在後台讀進這筆資料之後、寫回之前。
    回傳送出後的回應，obj 重新讀過。
    """
    url = reverse(f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change", args=[obj.pk])
    page = FormValues()
    page.feed(client.get(url).content.decode())
    if while_open:
        while_open()
    fields = {
        name: value.replace("\n", "\r\n") if isinstance(value, str) else value   # 瀏覽器一律以 CRLF 送出換行
        for name, value in {**page.values, **changes, "_save": "儲存"}.items()
    }
    model_admin = admin.site._registry[type(obj)]
    save_model = model_admin.save_model

    def save_after_the_other_request(*args, **kwargs):
        if while_saving:
            while_saving()
        return save_model(*args, **kwargs)

    with mock.patch.object(model_admin, "save_model", save_after_the_other_request):
        response = client.post(url, fields)
    obj.refresh_from_db()
    return response
