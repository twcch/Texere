"""日報只讀既有收據，價格一律取呼叫當時的快照。對帳不修改任何會員或帳本。"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import CreditReservation, CreditTransaction, SupportPackPurchase, User
from audit.models import ActivityLog
from books.idea_models import PromptIdeaBatch
from payments.models import PaymentOrder

from .models import SCALE, DailyReport, ModelGuard, Policy, ProviderUse, money


def ledger_mismatches():
    """同一個讀取快照核對餘額，三個子查詢避免一對多聯結重複加總。"""
    def totals(rows, field):
        grouped = rows.filter(user_id=OuterRef("pk")).order_by().values("user").annotate(total=Sum(field))
        return Coalesce(Subquery(grouped.values("total")), 0)

    return User.objects.annotate(
        posted=totals(CreditTransaction.objects.all(), "delta"),
        pending=totals(CreditReservation.objects.filter(status=CreditReservation.Status.PENDING), "amount"),
        ideas=totals(PromptIdeaBatch.objects.filter(status=PromptIdeaBatch.Status.PENDING), "estimated_credits"),
    ).exclude(credits=F("posted") - F("pending") - F("ideas")).order_by("pk")


def _rollup(rows):
    # 使用整數加總之後才乘以匯率。沒有匯率或點數估值時該欄留白。
    count = missing = pending = actual = credits = 0
    revenue = expenses = Decimal(0)
    valued = priced = True
    for row in rows:
        count += row["calls"]
        missing += row["calls"] - row["known"]
        pending += row["pending"] or 0
        actual += row["cost_sum"] or 0
        credits += row["billed"] or 0
        if row["credit_twd"] is None or row["charged"] != row["calls"]:
            valued = False
        else:
            revenue += row["billed"] * row["credit_twd"]
        if row["usd_twd"] is None or row["known"] != row["calls"]:
            priced = False
        else:
            expenses += Decimal(row["cost_sum"]) / SCALE * row["usd_twd"]
    return {
        "calls": count, "credits": credits, "unknown": missing,
        "actual_usd": money(actual) if count > missing else None, "pending_usd": money(pending),
        "estimated_twd": f"{revenue:.4f}" if valued and count else None,
        "estimated_margin_twd": f"{revenue - expenses:.4f}" if valued and priced and count else None,
    }


def _count_groups(rows, field, threshold):
    if not threshold:
        return 0
    return rows.order_by().values(field).annotate(n=Count("pk")).filter(n__gte=threshold).count()


def _spike_count(day, uses):
    """今日與昨日同一模型的已知平均美元成本皆滿五筆才比較。"""
    def costs(rows):
        return {
            row["model_ref"]: (row["value"], row["samples"])
            for row in rows.filter(cost__isnull=False).values("model_ref")
            .annotate(value=Sum("cost"), samples=Count("pk")).filter(samples__gte=5)
        }

    previous = costs(ProviderUse.objects.filter(day=day - timedelta(days=1)))
    return sum(
        total > 0 and total * previous[ref][1] >= 2 * previous[ref][0] * count
        for ref, (total, count) in costs(uses).items() if ref in previous
    )


def report(day):
    policy = Policy.current()
    start = timezone.make_aware(datetime.combine(day, time.min))
    end = start + timedelta(days=1)
    now = timezone.now()
    uses = ProviderUse.objects.filter(day=day)
    rows = list(uses.values("model_ref", "credit_twd", "usd_twd").annotate(
        calls=Count("pk"), known=Count("cost"), cost_sum=Sum("cost"),
        pending=Sum("reserved", filter=Q(cost__isnull=True)), charged=Count("credits"), billed=Sum("credits"),
    ))
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["model_ref"]].append(row)
    results = _rollup(rows)
    results.update(
        day=day.isoformat(),
        models=[{"model_ref": ref, **_rollup(grouped[ref])} for ref in sorted(grouped)],
        paid_twd=PaymentOrder.objects.filter(
            environment="production", status=PaymentOrder.Status.PAID, simulate_paid=False,
            paid_at__gte=start, paid_at__lt=end,
        ).aggregate(total=Sum("amount_twd"))["total"] or 0,
        paused=ModelGuard.objects.filter(Q(disabled=True) | Q(overspent=True) | Q(paused_until__gt=now)).count(),
        daily_usd=str(policy.daily_usd) if policy.daily_usd else None,
        balance_usd=None,
    )
    amounts = DailyReport.objects.filter(pk=day).values_list("exposure", flat=True).first() or 0
    results["exposure_usd"] = money(amounts)
    alerts = {}
    if policy.daily_usd and amounts >= policy.daily_usd * SCALE:
        alerts["budget"] = "每日模型預算已用完（含保留額）"
    if policy.daily_usd:
        from books.models import LlmModel

        configured = ModelGuard.objects.filter(reserve_usd__isnull=False).values("model_ref")
        if LlmModel.objects.exclude(openrouter_id__in=configured).exists():
            alerts["config"] = "有模型未設定保留額，呼叫將受限"
    if ModelGuard.objects.filter(overspent=True).exists():
        alerts["overrun"] = "上游回報成本超過單次保留額，請核對並解除鎖定"
    if ModelGuard.objects.filter(paused_until__gt=now).exists():
        alerts["paused"] = "有模型因連續失敗而暫停"
    if uses.filter(cost__isnull=True, finished_at__isnull=False).exists():
        alerts["unknown"] = "部分請求未取得供應商成本，保留額尚未釋出"
    if uses.filter(started_at__lt=now - timedelta(minutes=30)).filter(
        Q(state=ProviderUse.State.RUNNING) | Q(credits__isnull=True)
    ).exists():
        alerts["incomplete"] = "有逾 30 分鐘未完成結算的記錄"
    spikes = _spike_count(day, uses)
    if spikes:
        alerts["spike"] = f"{spikes} 個模型平均成本達昨日兩倍"
    volume = _count_groups(uses.exclude(user_id=None), "user_id", policy.volume_warning)
    if volume:
        alerts["volume"] = f"{volume} 位會員達大量生成提醒門檻"
    free = SupportPackPurchase.objects.filter(price_twd_snapshot=0, purchased_at__gte=start, purchased_at__lt=end)
    frequent = _count_groups(free, "user_id", policy.free_warning)
    if frequent:
        alerts["free"] = f"{frequent} 位會員達免費領取提醒門檻"
    if policy.network_warning:
        networks = ActivityLog.objects.filter(
            Q(action="billing.support_pack_purchased", details__payment_mode="free")
            | Q(action="auth.registered", details__registration_credits__gt=0),
            created_at__gte=start, created_at__lt=end, succeeded=True, ip_address__isnull=False,
        ).order_by().values("ip_address").annotate(people=Count("actor", distinct=True))
        shared = networks.filter(people__gte=policy.network_warning).count()
        if shared:
            alerts["network"] = f"{shared} 個網段有多位會員取得免費點數，請人工檢視"
    results.update(alerts=alerts, alert_count=len(alerts))
    return results


def dashboard():
    """首頁只讀排程快照，避免重複跑帳務統計或發出外部請求。"""
    day = timezone.localdate()
    row = DailyReport.objects.filter(pk=day).first()
    if row and row.snapshot:
        return {**row.snapshot, "updated_at": row.updated_at}
    return {
        "day": day.isoformat(), "calls": None, "credits": None, "unknown": None,
        "actual_usd": None, "pending_usd": None, "alert_count": None, "paused": None,
        "models": [], "updated_at": None,
    }
