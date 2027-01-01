"""credits 帳本的原子操作。

User 上的同名方法委派到這裡。這裡僅負責 DB 帳務；估價、單次上限、
何時退款與 request 生命週期由 books/chat 應用服務決定。
跨交易等待模型時使用 reservations 的預扣收據或構想建議的批次收據。
這裡的底層函式只操作餘額和流水，重送與回收由收據狀態把關。
"""
from django.db import transaction
from django.db.models import F

from .models import CreditTransaction


def add_credits(user, amount: int, action: str, model_name: str = "—"):
    """入帳／扣帳並留下用量紀錄。amount 可為負值（扣點）。"""
    with transaction.atomic():
        type(user).objects.filter(pk=user.pk).update(credits=F("credits") + amount)
        CreditTransaction.objects.create(
            user=user, action=action, model_name=model_name, delta=amount,
        )
    user.refresh_from_db(fields=["credits"])


def reserve_credits(user, amount: int) -> bool:
    """原子性預扣：餘額足夠才扣（不留紀錄，結算時才記帳）。杜絕併發刷點。"""
    if amount <= 0:
        return True
    updated = type(user).objects.filter(pk=user.pk, credits__gte=amount).update(
        credits=F("credits") - amount
    )
    if updated:
        user.refresh_from_db(fields=["credits"])
    return bool(updated)


def settle_credits(user, reserved: int, actual_cost: int, action: str, model_name: str = "—"):
    """結算預扣：依實際費用多退少補，並留下一筆實際費用的紀錄（0 費用則不記）。"""
    with transaction.atomic():
        diff = reserved - actual_cost
        if diff:
            type(user).objects.filter(pk=user.pk).update(credits=F("credits") + diff)
        if actual_cost:
            CreditTransaction.objects.create(
                user=user, action=action, model_name=model_name, delta=-actual_cost,
            )
    user.refresh_from_db(fields=["credits"])
