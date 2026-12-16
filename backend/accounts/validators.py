"""會員欄位的共用驗證，表單與管理指令使用相同規則。"""

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.texts import site_text


def validate_birth_date(value):
    """生日不能落在網站時區的未來日期。"""
    if value > timezone.localdate():
        raise ValidationError(site_text("auth.birth_date_future"), code="birth_date_future")
