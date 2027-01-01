"""後台 TOTP。每位管理員獨立設定，伺服器只接受尚未使用的時間步。"""
from base64 import urlsafe_b64encode
from datetime import UTC, datetime
from time import time

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from django.contrib.auth.hashers import check_password
from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from .models import AdminAuthenticator, SecurityNotice, User
from .security import GRANT, _notice
from .throttle import clear_failures, is_blocked, record_failure, request_network


def _cipher():
    # 以 Django SECRET_KEY 衍生用途獨立的金鑰，資料庫備份不包含金鑰。
    key = salted_hmac("accounts.admin-authenticator.v1", "fernet", algorithm="sha256").digest()
    return Fernet(urlsafe_b64encode(key))


@sensitive_variables()
def protect_secret(secret):
    return _cipher().encrypt(secret.encode("ascii"))


@sensitive_variables()
def match_counter(secret, code):
    """容許前後一個時間步的時差，回傳實際驗證成功的時間步編號。"""
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    verifier = pyotp.TOTP(secret)
    now = datetime.fromtimestamp(time(), UTC)
    for offset in (0, -1, 1):
        counter = verifier.timecode(now) + offset
        if verifier.verify(code, for_time=datetime.fromtimestamp(counter * verifier.interval, UTC)):
            return counter
    return None


@sensitive_variables()
def _confirm(request, password, code):
    user = request.user
    authenticator = AdminAuthenticator.objects.filter(user=user).first()
    if not authenticator or not check_password(password, user.password):
        return False
    try:
        secret = _cipher().decrypt(authenticator.secret_ciphertext).decode("ascii")
    except InvalidToken:
        # 環境金鑰已更換，必須在可信終端重新設定。
        return False
    counter = match_counter(secret, code)
    if counter is None:
        return False
    with transaction.atomic():
        if not User.objects.filter(
            pk=user.pk, is_staff=True, is_active=True, password=user.password,
        ).exists() or not Session.objects.filter(pk=request.session.session_key).exists():
            return False
        if not AdminAuthenticator.objects.filter(
            user=user, revision=authenticator.revision, last_counter__lt=counter,
        ).update(last_counter=counter):
            return False
        # 權限提升時輪換登入工作階段，通行紀錄只存在新的伺服器端 Session。
        request.session.cycle_key()
        request.session[GRANT] = {
            "user": user.pk, "issued": int(time()), "revision": str(authenticator.revision),
        }
    return True


@sensitive_variables()
def verify_admin(request):
    scope = "admin_mfa"
    limits = {"identifier": str(request.user.pk), "network": request_network(request)}
    if is_blocked(scope, **limits):
        return "auth.too_many_attempts"
    # 先保留帳號的一次驗證名額。共用網段只計失敗，不讓成功驗證也耗掉上限。
    record_failure(scope, identifier=limits["identifier"])
    if _confirm(request, request.POST.get("password", ""), request.POST.get("otp", "").strip()):
        clear_failures(scope, **limits)
        return ""
    record_failure(scope, network=limits["network"])
    if is_blocked(scope, **limits):
        _notice(request.user, SecurityNotice.Kind.FAILED_MFA)
    return "security.invalid"
