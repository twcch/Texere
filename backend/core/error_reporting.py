"""錯誤報告的機密遮罩。

Django 的錯誤頁（DEBUG）與寄給管理員的錯誤報告會列出全部設定值，預設只遮名稱符合
API／TOKEN／KEY／SECRET／PASS／SIGNATURE 的設定。綠界的 ECPAY_HASH_IV 不在其中，
這裡把 HASH 加進去；函式內的金鑰變數另外由 sensitive_variables 遮掉（見 payments.ecpay）。
"""
import re

from django.views.debug import SafeExceptionReporterFilter


class TexereExceptionReporterFilter(SafeExceptionReporterFilter):
    """在 Django 預設的機密設定名稱之外，多遮一個 HASH。"""

    hidden_settings = re.compile(
        "API|TOKEN|KEY|SECRET|PASS|SIGNATURE|HTTP_COOKIE|HASH", flags=re.IGNORECASE
    )
