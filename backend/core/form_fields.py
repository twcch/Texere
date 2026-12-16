"""原生表單共用欄位：純文字長文與送出識別碼的換發。

瀏覽器以 CRLF 送出換行，若在正規化前檢查長度，接近上限的內容會被誤判超長；
原生 maxlength 又會在貼上時默默截掉尾段。PlainTextField 先統一換行再驗證，
並改用 data-char-limit 讓前端計數提示，超長時由伺服器回報並保留原稿。
"""
import re
import uuid

from django import forms

from core.texts import site_text

_BLANK_RUNS = re.compile(r"\n{3,}")


def normalize_plain_text(value, *, collapse_blank_lines=False):
    """統一換行為 LF；需要時把三個以上的換行壓成一個空行。不去頭尾空白，由呼叫端決定。"""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if collapse_blank_lines:
        value = _BLANK_RUNS.sub("\n\n", value)
    return value


class PlainTextField(forms.CharField):
    """長文欄位：驗證長度前先正規化換行，不輸出 maxlength，改給 data-char-limit。

    錯誤文案以鍵記錄，由 EditingFormMixin 在表單建立時讀取，避免匯入模組時查資料庫。
    """

    def __init__(self, *, max_length, collapse_blank_lines=False, required_key=None, too_long_key=None, **kwargs):
        self.collapse_blank_lines = collapse_blank_lines
        self.required_key = required_key
        self.too_long_key = too_long_key
        super().__init__(max_length=max_length, **kwargs)

    def to_python(self, value):
        value = super().to_python(value)
        if value in self.empty_values:
            return value
        return normalize_plain_text(value, collapse_blank_lines=self.collapse_blank_lines)

    def widget_attrs(self, widget):
        attrs = super().widget_attrs(widget)
        attrs.pop("maxlength", None)
        if self.max_length is not None and not widget.is_hidden:
            attrs["data-char-limit"] = str(self.max_length)
            if self.collapse_blank_lines:
                attrs["data-char-normalize"] = "paragraphs"
        return attrs


class EditingFormMixin:
    """套用 PlainTextField 的可編輯錯誤文案，並在送出識別碼已用過時換發新的一組。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field, PlainTextField):
                continue
            # 文案不含百分號：Django 帶入 limit_value 等參數時不會誤格式化。
            if field.required_key:
                field.error_messages["required"] = site_text(field.required_key)
            if field.too_long_key:
                field.error_messages["max_length"] = site_text(field.too_long_key)

    def rebind(self, name, value):
        """替換已綁定表單的一個欄位值；只影響重新顯示的表單，不改已驗證的 cleaned_data。"""
        data = self.data.copy()
        data[name] = value
        self.data = data

    def renew_request_key(self):
        """識別碼已對應到其他內容時換一組新的，作者確認後可直接再送出；原稿保留。"""
        self.rebind("request_key", str(uuid.uuid4()))
