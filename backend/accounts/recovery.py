"""高熵備援碼找回帳號；不把未驗證的歷史信箱當成身分證明。"""
import secrets

from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from .models import User, UserRecoveryCode

CODE_COUNT = 8
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def password_fingerprint(password_hash):
    return salted_hmac("accounts.recovery.password", password_hash, algorithm="sha256").hexdigest()


@sensitive_variables("raw", "normalized")
def code_digest(raw):
    normalized = "".join(str(raw).upper().split()).replace("-", "")
    return salted_hmac("accounts.recovery.code", normalized, algorithm="sha256").hexdigest()


def _new_code():
    """五組五個字，中間以連字號分開；字母表避開容易看錯的 0／O、1／I。"""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(5))


@sensitive_variables("password", "codes")
@transaction.atomic
def replace_codes(user, password):
    """只在目前密碼仍一致時換碼；只保存雜湊，一次顯示原碼。"""
    current = User.objects.select_for_update().filter(pk=user.pk, is_active=True).first()
    if current is None or not check_password(password, current.password):
        return None
    codes = [_new_code() for _ in range(CODE_COUNT)]
    UserRecoveryCode.objects.filter(user=current).delete()
    UserRecoveryCode.objects.bulk_create([
        UserRecoveryCode(user=current, digest=code_digest(code), password_fingerprint=password_fingerprint(current.password))
        for code in codes
    ])
    return codes


@sensitive_variables("code", "new_password")
@transaction.atomic
def recover_password(username, code, new_password):
    """消耗一碼與只更新密碼同交易；CAS 防止舊請求覆蓋剛變更的密碼或重用。"""
    user = User.objects.filter(username=username, is_active=True).first()
    if user is None:
        return False
    row = UserRecoveryCode.objects.filter(user=user, digest=code_digest(code), used_at__isnull=True).first()
    if row is None or not constant_time_compare(row.password_fingerprint, password_fingerprint(user.password)):
        return False
    password_validation.validate_password(new_password, user)
    if not UserRecoveryCode.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=timezone.now()):
        return False
    new_hash = make_password(new_password)
    if not User.objects.filter(pk=user.pk, password=user.password, is_active=True).update(password=new_hash):
        # 若另一請求先改密碼，撤銷本次消耗；不影響對方的變動。
        transaction.set_rollback(True)
        return False
    # 剩餘未使用碼可繼續備援；一般改密碼會因快照不同使整批碼失效。
    UserRecoveryCode.objects.filter(user=user, used_at__isnull=True, password_fingerprint=password_fingerprint(user.password)).update(
        password_fingerprint=password_fingerprint(new_hash),
    )
    return True
