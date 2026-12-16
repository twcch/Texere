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


class SupportRequestError(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status


def owner_digest(owner):
    return salted_hmac("accounts.recovery_request.owner", owner, algorithm="sha256").hexdigest()


def _existing(row, owner, fingerprint):
    if row.owner_digest != owner or row.fingerprint != fingerprint:
        raise SupportRequestError("conflict", 409)
    return row


def submit_request(*, owner, network, request_key, account_name, contact_email, details, request=None):
    fingerprint = hashlib.sha256(json.dumps(
        [account_name, contact_email, details], ensure_ascii=False,
    ).encode()).hexdigest()
    row = RecoveryRequest.objects.filter(request_key=request_key).first()
    if row is not None:
        return _existing(row, owner, fingerprint)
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
            if log_event(request=request, category="account", action="account.recovery_requested",
                         description="送出人工核身申請", target_type="recovery_request", target_id=row.pk) is None:
                raise DatabaseError("Unable to persist recovery request audit")
    except IntegrityError:
        row = RecoveryRequest.objects.filter(request_key=request_key).first()
        if row is None:
            raise
        return _existing(row, owner, fingerprint)
    record_failure("recovery_request", identifier=contact_email, network=network)
    record_failure("recovery_request_session", identifier=owner)
    return row


@transaction.atomic
def transition_request(row, *, user, status, request=None):
    if not (user.is_active and user.is_staff and user.has_perm("accounts.change_recoveryrequest")):
        raise PermissionDenied
    allowed = {RecoveryRequest.Status.PENDING: {RecoveryRequest.Status.REVIEWING, RecoveryRequest.Status.CLOSED},
               RecoveryRequest.Status.REVIEWING: {RecoveryRequest.Status.CLOSED}}
    if status not in allowed.get(row.status, set()):
        return False
    changed = RecoveryRequest.objects.filter(pk=row.pk, status=row.status).update(status=status, updated_at=timezone.now())
    if changed:
        if log_event(request=request, actor=user, category="account", action="account.recovery_request_updated",
                     description="更新人工核身受理狀態", target_type="recovery_request", target_id=row.pk,
                     details={"from": row.status, "to": status}) is None:
            raise DatabaseError("Unable to persist recovery handling audit")
    return bool(changed)
