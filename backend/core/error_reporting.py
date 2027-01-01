"""正式環境的錯誤摘要，以及 Django 除錯頁的機密設定遮罩。"""
import logging
import re
from copy import copy
from os.path import basename
from traceback import walk_tb
from uuid import UUID

from django.conf import settings
from django.utils.log import AdminEmailHandler
from django.views.debug import SafeExceptionReporterFilter


class TexereExceptionReporterFilter(SafeExceptionReporterFilter):
    """在 Django 預設的機密設定名稱之外，多遮綠界的 HASH。"""

    hidden_settings = re.compile(
        "API|TOKEN|KEY|SECRET|PASS|SIGNATURE|HTTP_COOKIE|HASH", flags=re.IGNORECASE
    )


def _summary(record):
    """只讀固定欄位。網址、表單、例外字串、區域變數都可能含有私密資料。"""
    request = getattr(record, "request", None)
    match = getattr(request, "resolver_match", None)
    request_id = getattr(request, "activity_request_id", None)
    fields = [
        f"status={getattr(record, 'status_code', '-')}",
        f"view={getattr(match, 'view_name', None) or '-'}",
        f"request_id={request_id if isinstance(request_id, UUID) else '-'}",
        f"source={record.filename}:{record.lineno}",
    ]
    if record.exc_info and record.exc_info[0]:
        exc_type, _, tb = record.exc_info
        fields.append(f"exception={exc_type.__name__}")
        for frame, line in walk_tb(tb) if tb is not None else ():
            code = frame.f_code
            fields.append(f"{basename(code.co_filename)}:{line}({code.co_name})")
    return " ".join(fields)


class ProductionFormatter(logging.Formatter):
    """正式機的 Django 訊息與應用程式例外只記錄定位資料，不改別的 handler 收到的記錄。"""

    def format(self, record):
        if not settings.DEBUG and (
            record.name == "django" or record.name.startswith("django.")
            or hasattr(record, "request") or record.exc_info or record.exc_text or record.stack_info
        ):
            record = copy(record)
            record.msg = _summary(record)
            record.args = ()
            record.exc_info = record.exc_text = record.stack_info = None
        return super().format(record)


class BriefAdminEmailHandler(AdminEmailHandler):
    """管理員信箱只收錯誤摘要，不附帶 Django 完整的請求與設定報告。"""

    def emit(self, record):
        if settings.ADMINS:
            subject = self.format_subject(f"{record.levelname} {record.name}")
            self.send_mail(subject, _summary(record), fail_silently=True)
