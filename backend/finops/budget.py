"""每一次送往供應商的 POST 都先保留預算，HTTP 與 SSE 期間絕不持有寫入鎖。"""
import logging
from contextlib import contextmanager
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from books.llm.contracts import LlmError
from core.db_errors import drop_lost_connection

from .models import SCALE, DailyReport, ModelGuard, Policy, ProviderUse

log = logging.getLogger(__name__)
State = ProviderUse.State


def parse_cost(value):
    """僅採信供應商 usage.cost，不從 token 或會員點數猜測美元成本。"""
    if type(value) not in (int, float, str, Decimal):
        return None
    try:
        cost = Decimal(str(value))
        if cost.is_finite() and 0 <= cost < 100_000_000:
            return int((cost * SCALE).to_integral_value(rounding=ROUND_CEILING))
    except InvalidOperation:
        pass
    return None


@transaction.atomic
def reserve(model_ref, user_id):
    # SQLite 的 BEGIN IMMEDIATE 將讀取上限、計數及保留合成一個不可分割的操作。
    now = timezone.now()
    day = timezone.localdate(now)
    policy = Policy.current()
    guard, _ = ModelGuard.objects.get_or_create(model_ref=model_ref)
    if guard.disabled or guard.overspent or (guard.paused_until and guard.paused_until > now):
        raise LlmError("這個模型暫停服務，請稍後再試或改用其他模型。")

    if policy.daily_calls:
        if not user_id or ProviderUse.objects.filter(day=day, user_id=user_id).count() >= policy.daily_calls:
            raise LlmError("已達每日模型呼叫上限，請明天再試。")

    budget, _ = DailyReport.objects.get_or_create(day=day)
    amount = parse_cost(guard.reserve_usd) or 0
    if policy.daily_usd is not None:
        if not amount:
            raise LlmError("此模型尚未設定單次預算，請改用其他模型。")
        # 日中啟用預算時，不能把先前未保留、也未收到報價的呼叫視為免費。
        if (
            budget.exposure + amount > parse_cost(policy.daily_usd)
            or ProviderUse.objects.filter(day=day, reserved=0, cost__isnull=True).exists()
        ):
            raise LlmError("本站今日的模型預算不足，請稍後再試。")

    use = ProviderUse.objects.create(
        day=day, user_id=user_id, model_ref=model_ref, reserved=amount, started_at=now,
        credit_twd=policy.credit_twd, usd_twd=policy.usd_twd,
    )
    if amount:
        DailyReport.objects.filter(pk=day).update(exposure=F("exposure") + amount)
    return use


@transaction.atomic
def settle(use, state, cost):
    """只允許一次結案。沒收到成本（含斷線）時保留原額，供管理員查明。"""
    now = timezone.now()
    changed = ProviderUse.objects.filter(pk=use.pk, state=State.RUNNING).update(
        state=state, cost=cost, finished_at=now, credits=0 if state == State.RETRY else None,
    )
    if not changed:
        return
    guard = ModelGuard.objects.get(model_ref=use.model_ref)
    if cost is not None:
        DailyReport.objects.filter(pk=use.day).update(exposure=F("exposure") - use.reserved + cost)
        if use.reserved and cost > use.reserved:
            guard.overspent = True
    if state == State.FAILURE:
        policy = Policy.current()
        guard.failures += 1
        if policy.failure_limit and guard.failures >= policy.failure_limit:
            guard.paused_until = now + timedelta(minutes=policy.cooldown_minutes)
    elif state == State.SUCCESS and not (guard.paused_until and guard.paused_until > now):
        guard.failures = 0
        guard.paused_until = None
    if state in (State.FAILURE, State.SUCCESS) or guard.overspent:
        guard.save(update_fields=["failures", "paused_until", "overspent"])


@contextmanager
def attempt(record, model_ref):
    try:
        user_id = getattr(record, "billing_actor_id", None)
        use = reserve(model_ref, user_id if type(user_id) is int else None)
    except DatabaseError as exc:
        raise LlmError("暫時無法確認模型預算，請稍後重試。") from exc
    if hasattr(type(record), "billing_actor_id"):
        record.provider_use_id = use.pk
    result = {}
    state = State.FAILURE
    try:
        yield result
        if result.get("retry"):
            state = State.RETRY
        elif result.get("output"):
            state = State.SUCCESS
    except GeneratorExit:
        # 會員取消串流不算供應商故障。
        state = State.DISCONNECT
        raise
    finally:
        try:
            drop_lost_connection()
            settle(use, state, parse_cost(result.get("cost")))
        except DatabaseError:
            # 已送出的內容仍應交付。保留額留在帳上，未結案會進排程告警。
            log.exception("Provider settlement pending")


def record_charge(record, credits):
    """只複記會員實扣，絕不改會員餘額。各輪續寫等到整章結算才知道點數。"""
    pk = getattr(record, "provider_use_id", None)
    if type(pk) is not int or credits is None:
        return
    try:
        with transaction.atomic():
            ProviderUse.objects.filter(pk=pk, credits__isnull=True).update(credits=max(0, int(credits)))
    except DatabaseError:
        log.exception("Unable to attribute credits to provider use")
