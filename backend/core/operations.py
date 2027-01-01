"""後台與 check_operations 共用的唯讀營運指標。只取彙總數字，不載入稿件、提示詞和訂單明細。"""
from datetime import timedelta

from django.conf import settings
from django.db.models import Avg, Count, F, IntegerField, Max, Q, Sum
from django.db.models.functions import Cast
from django.utils import timezone

from .db_errors import SLOW_BEGIN_MS


def _metric(key, label, value, unit="", *, alert=False):
    return {"key": key, "label": label, "value": value, "unit": unit, "alert": bool(alert)}


def _section(title, note, *metrics):
    return {
        "title": title, "note": note, "metrics": metrics,
        "alerts": sum(item["alert"] for item in metrics),
    }


def _ai(logs, since, now):
    resolved = Q(status__in=["succeeded", "failed"])
    totals = logs.filter(created_at__range=(since, now)).aggregate(
        calls=Count("pk"), resolved=Count("pk", filter=resolved),
        failures=Count("pk", filter=Q(status="failed")),
        disconnected=Count("pk", filter=Q(status="disconnected")),
        duration=Avg("duration_ms", filter=resolved),
        credits=Sum("charged_credits", default=0),
        over=Count("pk", filter=Q(charged_credits__gt=F("estimated_credits"))),
        stalled=Count("pk", filter=Q(status="pending", created_at__lt=now - timedelta(minutes=30))),
    )
    n = totals["resolved"]
    rate = round(100 * totals["failures"] / n, 1) if n else None
    latency = round(totals["duration"]) if totals["duration"] is not None else None
    return _section(
        "AI 服務", "成功與失敗計入失敗率及平均耗時。滿 10 次時，失敗率達 10% 或平均耗時達 60 秒會提醒。",
        _metric("ai_calls", "模型呼叫", totals["calls"]),
        _metric("ai_failures", "失敗", totals["failures"]),
        _metric("ai_failure_rate", "失敗率", rate, "%", alert=n >= 10 and totals["failures"] * 10 >= n),
        _metric("ai_duration_ms", "平均耗時", latency, "ms", alert=n >= 10 and (latency or 0) >= 60_000),
        _metric("ai_disconnected", "中途斷線", totals["disconnected"]),
        _metric("ai_stalled", "逾半小時未結束", totals["stalled"], alert=totals["stalled"]),
        _metric("ai_charged", "記錄實扣", totals["credits"], "點"),
        _metric("ai_over_estimate", "實扣高於預扣", totals["over"], alert=totals["over"]),
    )


def _activity(logs, since, now):
    public = Q(succeeded=True, source__in=("web", "api"))
    data = logs.filter(created_at__range=(since, now)).aggregate(
        users=Count("actor_id", distinct=True, filter=public),
        reads=Count("pk", filter=public & Q(action__in=("book.read", "book.chapter_read"))),
        writers=Count("actor_id", distinct=True, filter=public & Q(action__in=(
            "chapter.updated", "chapter.created", "ai.chapter_generation_started",
        ))),
        errors=Count("pk", filter=Q(status_code__gte=500)),
        slow=Sum(Cast("details__sqlite_slow", IntegerField()), default=0),
        longest=Max(Cast("details__sqlite_wait_ms", IntegerField())),
        conflicts=Sum(Cast("details__sqlite_conflicts", IntegerField()), default=0),
        reconcile_failures=Count("pk", filter=Q(action="payments.reconciled", succeeded=False)),
    )
    return _section(
        "使用情況與 SQLite",
        f"依已記錄的請求統計，重複瀏覽可能合併。只計回應送出前，取得寫入權耗時達 {SLOW_BEGIN_MS} ms 的交易。",
        _metric("active_members", "活躍會員", data["users"]),
        _metric("active_writers", "新增、編輯或生成章節的會員", data["writers"]),
        _metric("read_events", "閱讀紀錄", data["reads"]),
        _metric("http_5xx", "伺服器錯誤", data["errors"], alert=data["errors"]),
        _metric("sqlite_slow", "寫入等待", data["slow"], alert=data["slow"] >= 5),
        _metric("sqlite_max_ms", "最長等待", data["longest"] or None, "ms"),
        _metric("sqlite_conflicts", "鎖定衝突", data["conflicts"], alert=data["conflicts"]),
        _metric("reconcile_failures", "對帳異常批次", data["reconcile_failures"], alert=data["reconcile_failures"]),
    )


def _payments(orders, since, now):
    # 已付款待處理不能因時間或換特店而消失。補查時效只看目前啟用特店的 72 小時排程範圍。
    review = Q(status="needs_review")
    paid = Q(status="paid", paid_at__range=(since, now))
    overdue = Q(
        status__in=("pending", "failed"), last_queried_at__isnull=True,
        created_at__range=(now - timedelta(hours=72), now - timedelta(minutes=30)),
        merchant_id=settings.ECPAY_MERCHANT_ID,
    ) if settings.ECPAY_ENABLED and settings.ECPAY_ENVIRONMENT == "production" else Q(pk__in=[])
    data = orders.filter(review | paid | overdue, environment="production", simulate_paid=False).aggregate(
        review=Count("pk", filter=review), overdue=Count("pk", filter=overdue),
        paid=Count("pk", filter=paid), revenue=Sum("amount_twd", filter=paid, default=0),
    )
    return _section(
        "正式金流", "僅計正式訂單。待處理涵蓋所有時間，待補查指最近 72 小時內建立逾半小時且仍未查詢的未結訂單。",
        _metric("paid_orders", "已入帳訂單", data["paid"]),
        _metric("paid_twd", "已入帳金額", data["revenue"], "元"),
        _metric("payment_review", "已付款待人工處理", data["review"], alert=data["review"]),
        _metric("payment_overdue", "待補查", data["overdue"], alert=data["overdue"]),
    )


def _reservations(rows, since, now):
    totals = rows.filter(status="pending").aggregate(
        count=Count("pk"), amount=Sum("amount", default=0),
        overdue=Count("pk", filter=Q(expires_at__lte=now)),
    )
    return _section(
        "AI 點數預扣", "顯示目前尚未結算的預扣，構想建議另有獨立收據。",
        _metric("credits_pending", "待結算", totals["count"], "筆"),
        _metric("credits_held", "暫扣點數", totals["amount"], "點"),
        _metric("credits_overdue", "逾時待退回", totals["overdue"], "筆", alert=totals["overdue"]),
    )


def _members(users, since, now):
    data = users.aggregate(
        new=Count("pk", filter=Q(date_joined__range=(since, now))),
        negative=Count("pk", filter=Q(credits__lt=0)),
    )
    return _section(
        "會員與點數", "負餘額統計所有會員的目前狀態。",
        _metric("new_members", "新增會員", data["new"]),
        _metric("negative_balances", "點數餘額為負", data["negative"], alert=data["negative"]),
    )


def operations_report(queryset_for, *, hours=24, now=None):
    """來源為模型標籤到 queryset 的函式。回傳 None 時略過整個分區，避免透露未授權資料。"""
    now = now or timezone.now()
    since = now - timedelta(hours=hours)
    sections = []
    for model, collect in (
        ("audit.AiCallLog", _ai), ("audit.ActivityLog", _activity),
        ("payments.PaymentOrder", _payments), ("accounts.User", _members),
        ("accounts.CreditReservation", _reservations),
    ):
        queryset = queryset_for(model)
        if queryset is not None:
            sections.append(collect(queryset, since, now))
    return {"hours": hours, "generated_at": now, "sections": sections}
