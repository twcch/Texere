"""人工受理只建立案件及處理狀態，沒有重設密碼或更動帳務的入口。"""
import hashlib
import json

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.services import log_event

from .models import RecoveryRequest
from .throttle import is_blocked, record_failure

# 受理只往前走：結案之後不再變動，也退不回上一步。
_NEXT_STATUSES = {
    RecoveryRequest.Status.PENDING: {
        RecoveryRequest.Status.REVIEWING,
        RecoveryRequest.Status.CLOSED,
    },
    RecoveryRequest.Status.REVIEWING: {RecoveryRequest.Status.CLOSED},
}


class SupportRequestError(Exception):
    """申請沒有被收下；``code`` 接在 ``support.`` 後面，就是給申請人看的那句文案的鍵。"""

    def __init__(self, code, status=400):
        self.code, self.status = code, status


def owner_digest(owner):
    """送出申請的工作階段代號只以雜湊入庫；重送時拿它確認是同一個瀏覽器。"""
    return salted_hmac("accounts.recovery_request.owner", owner, algorithm="sha256").hexdigest()


def can_process(user):
    """受理權限：帳號有效的 staff，而且被授權處理人工核身申請。"""
    return bool(
        user.is_active and user.is_staff and user.has_perm("accounts.change_recoveryrequest")
    )


def _fingerprint(account_name, contact_email, details):
    """申請內容的指紋：同一把送出鍵再來時，用它分辨是重送還是換了內容。"""
    content = json.dumps([account_name, contact_email, details], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def _filed_request(request_key, owner, fingerprint):
    """這把送出鍵已經建過的案件；還沒建過回 None。

    不是同一個工作階段送的、或內容不一樣，一律算衝突：
    別人就算拿到送出鍵，也換不到案件編號。
    """
    row = RecoveryRequest.objects.filter(request_key=request_key).first()
    if row is None:
        return None
    if row.owner_digest != owner or row.fingerprint != fingerprint:
        raise SupportRequestError("conflict", 409)
    return row


def submit_request(
    *, owner, network, request_key, account_name, contact_email, details, request=None,
):
    """建立一筆人工核身申請；同一把送出鍵帶同樣內容重送，拿回的是原來那一筆。

    這裡不查填寫的帳號或信箱存不存在：收不收件都不能透露會員資料。
    """
    fingerprint = _fingerprint(account_name, contact_email, details)
    row = _filed_request(request_key, owner, fingerprint)
    if row is not None:
        return row
    if is_blocked("recovery_request", identifier=contact_email, network=network) or is_blocked(
        "recovery_request_session", identifier=owner,
    ):
        raise SupportRequestError("throttled", 429)
    try:
        with transaction.atomic():
            row = RecoveryRequest.objects.create(
                request_key=request_key, owner_digest=owner, fingerprint=fingerprint,
                account_name=account_name, contact_email=contact_email, details=details,
            )
            event = log_event(
                request=request, category="account", action="account.recovery_requested",
                description="送出人工核身申請", target_type="recovery_request", target_id=row.pk,
            )
            if event is None:
                # 稽核寫不進去就整筆退回，不留下沒有紀錄的案件。
                raise DatabaseError("Unable to persist recovery request audit")
    except IntegrityError:
        # 同一把送出鍵的另一個請求搶先建了案。
        row = _filed_request(request_key, owner, fingerprint)
        if row is None:
            raise
        return row
    # 建案成功才計數：這兩道限流管的是建案的量，重送和被擋下的都不算。
    record_failure("recovery_request", identifier=contact_email, network=network)
    record_failure("recovery_request_session", identifier=owner)
    return row


@transaction.atomic
def transition_request(row, *, user, status, request=None):
    """把案件推進到 ``status``，有推進才回 True。

    不允許的走向、或另一位 staff 已經先處理過，都回 False 且不留稽核。
    """
    if not can_process(user):
        raise PermissionDenied
    if status not in _NEXT_STATUSES.get(row.status, set()):
        return False
    # 以讀到的狀態當更新條件：兩位 staff 同時處理同一筆時只有一位成功。
    changed = RecoveryRequest.objects.filter(pk=row.pk, status=row.status).update(
        status=status, updated_at=timezone.now(),
    )
    if not changed:
        return False
    event = log_event(
        request=request, actor=user, category="account",
        action="account.recovery_request_updated", description="更新人工核身受理狀態",
        target_type="recovery_request", target_id=row.pk,
        details={"from": row.status, "to": status},
    )
    if event is None:
        raise DatabaseError("Unable to persist recovery handling audit")
    return True
