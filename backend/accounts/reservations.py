"""把跨請求的預扣留在資料庫。預扣、結算與退款各自只持鎖到本地交易結束。"""
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from .models import CreditReservation

LEASE = timedelta(minutes=10)
Status = CreditReservation.Status
Purpose = CreditReservation.Purpose


class ReservationClosed(Exception):
    """這筆預扣已經結案，呼叫端必須連同剛寫的生成結果一起回滾。"""


@transaction.atomic
def reserve_group(user, amounts, *, operation_id, target_id=None):
    """一次扣足整組額度，未啟用的步驟不建立預扣。"""
    if not amounts or any(
        name not in Purpose.values or type(amount) is not int or amount < 0
        for name, amount in amounts.items()
    ) or not sum(amounts.values()):
        raise ValueError("預扣用途或金額無效。")
    if not user.reserve_credits(sum(amounts.values())):
        return None
    deadline = timezone.now() + LEASE
    holds = {
        name: CreditReservation(
            user=user, operation_id=operation_id, purpose=name, target_id=target_id,
            amount=amount, expires_at=deadline,
        )
        for name, amount in amounts.items() if amount
    }
    CreditReservation.objects.bulk_create(holds.values())
    return holds


def reserve(user, amount, purpose, *, target_id=None):
    holds = reserve_group(user, {purpose: amount}, operation_id=uuid4(), target_id=target_id)
    return holds[purpose] if holds else None


def _pending(user, hold):
    return CreditReservation.objects.filter(
        pk=hold.pk, user_id=user.pk, operation_id=hold.operation_id, purpose=hold.purpose,
        amount=hold.amount, target_id=hold.target_id, status=Status.PENDING,
    )


def renew_operation(operation_id):
    """串流仍有進度時，後續步驟的預扣也一起展期。"""
    return CreditReservation.objects.filter(
        operation_id=operation_id, status=Status.PENDING,
    ).update(expires_at=timezone.now() + LEASE)


def renew(hold):
    return bool(_pending(hold.user, hold).update(expires_at=timezone.now() + LEASE))


@transaction.atomic
def settle(user, hold, cost, action, model_name="—"):
    """與生成結果在同一交易呼叫。只有搶到結案權的請求可以寫入帳本。"""
    if type(cost) is not int or not 0 <= cost <= hold.amount:
        raise ValueError("實收點數必須介於零與預扣額度之間。")
    if not _pending(user, hold).update(
        status=Status.SETTLED, charged_credits=cost, completed_at=timezone.now(),
    ):
        raise ReservationClosed
    user.settle_credits(hold.amount, cost, action, model_name)
    if hold.purpose in (Purpose.CHAPTER, Purpose.NOTES):
        renew_operation(hold.operation_id)


@transaction.atomic
def refund(user, hold):
    """重複關閉串流或例外重試時，已結案的預扣一律略過。"""
    if not _pending(user, hold).update(status=Status.REFUNDED, completed_at=timezone.now()):
        return False
    user.settle_credits(hold.amount, 0, "")
    return True


def expired(user=None):
    rows = CreditReservation.objects.filter(status=Status.PENDING, expires_at__lte=timezone.now())
    if user is not None:
        rows = rows.filter(user_id=user.pk)
    return rows.order_by("expires_at", "pk")


@transaction.atomic
def _expire(hold, user):
    # 列出候選後，串流可能又有進度或剛結算，寫入時必須重驗期限與狀態。
    now = timezone.now()
    if not _pending(user, hold).filter(expires_at__lte=now).update(status=Status.EXPIRED, completed_at=now):
        return False
    user.settle_credits(hold.amount, 0, "")
    if hold.target_id and hold.purpose == Purpose.CHAPTER:
        from books.models import Chapter
        from books.utils import release_interrupted_chapters

        release_interrupted_chapters(Chapter.objects.filter(
            pk=hold.target_id, book__owner_id=user.pk, generation_token=str(hold.operation_id),
        ))
    elif hold.target_id and hold.purpose == Purpose.CHAT:
        from chat.responding import remove_abandoned_question

        remove_abandoned_question(hold)
    return True


def recover_expired(user=None, *, limit=100):
    """先取有限批候選，再逐筆交易。回傳實際退回的筆數及點數。"""
    rows = expired(user)
    if user is None:
        rows = rows.select_related("user")
    count = credits = 0
    for hold in list(rows[:limit]):
        if _expire(hold, user if user is not None else hold.user):
            count += 1
            credits += hold.amount
    return count, credits
