"""金流的畫面與綠界回呼。

兩類入口，信任程度完全不同：

* **會員自己的畫面**（前往付款、訂單狀態）：要登入、只看得到自己的單。
* **綠界打進來的回呼**（付款結果通知、付款後導回、取號結果）：沒有 session、沒有 CSRF，
  唯一的憑據是 CheckMacValue。驗章沒過就什麼都不碰；驗過了也只照訂單快照入帳。

付款後導回（OrderResultURL）是從綠界網域發出的跨站 POST，SameSite=Lax 的 session cookie
不會跟著來，所以它只做「驗章 → 套用結果 → 303 轉到訂單頁」：轉址後的 GET 會帶 cookie，
訂單頁再照一般規則檢查是不是本人。這裡刻意不渲染任何模板——模板裡的 csrf_token
會在沒有 cookie 的請求上發一顆新的 CSRF cookie，把會員原本那顆蓋掉。
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from accounts.services import SupportPackPurchaseError
from audit.services import set_audit_context
from core.models import SiteConfiguration
from core.task_return import resolve_return_task, task_return_context, task_url
from core.texts import site_text

from . import ecpay
from .models import PaymentOrder
from .services import (
    PaymentRetryLater,
    apply_payment_result,
    checkout_form,
    create_order,
    order_for_callback,
    reconcile_order,
    record_payment_info,
)

logger = logging.getLogger(__name__)

# 訂單頁在等待付款時自動重新整理的間隔與期限：信用卡通常幾秒內就有結果，
# 超過期限就不再自動刷，免得一張被放棄的單一直在背景打綠界。
AUTO_REFRESH_SECONDS = 15
AUTO_REFRESH_WINDOW_MINUTES = 30


def _order_url(order: PaymentOrder) -> str:
    """訂單狀態頁。"""
    return reverse("payments:order", kwargs={"merchant_trade_no": order.merchant_trade_no})


def _callback_urls(request, order: PaymentOrder) -> dict:
    """要交給綠界的網址。

    伺服器對伺服器的通知（ReturnURL、PaymentInfoURL）優先用設定的對外網址——
    本機的 127.0.0.1 綠界打不進來；會員的瀏覽器要去的（付款後導回 OrderResultURL、
    「返回商店」ClientBackURL）則沿用會員現在瀏覽的網址，回來才會是同一個網域、
    帶得到同一顆 session cookie。
    """
    here = request.build_absolute_uri("/").rstrip("/")
    public = settings.ECPAY_CALLBACK_BASE_URL or here
    return {
        "return_url": public + reverse("payments:ecpay_notification"),
        "payment_info_url": public + reverse("payments:ecpay_payment_info"),
        "order_result_url": here + reverse("payments:ecpay_result"),
        "client_back_url": here + _order_url(order),
    }


def begin_checkout(request, pack):
    """付費禮包：開一張現金訂單並送往綠界；付款確認前不入帳。

    開不了單（金流停用、不可購買）時回禮包頁顯示原因，保留補值回原任務的來源。
    """
    task_context = task_return_context(request)
    destination = task_url("books:support_packs", task_context["return_task"])
    if not ecpay.is_enabled():
        messages.error(request, site_text("plans.payment_unavailable_message"))
        return redirect(f"{destination}#pack-{pack.pk}")
    config = ecpay.EcpayConfig.from_settings()
    try:
        order = create_order(
            user=request.user, support_pack=pack, config=config, return_task=task_context["return_task"],
        )
    except SupportPackPurchaseError as exc:
        messages.error(request, str(exc))
        next_eligible_at = getattr(exc, "next_eligible_at", None)
        set_audit_context(
            request,
            action="billing.support_pack_checkout_denied",
            description="拒絕建立 credit 禮包付款訂單",
            succeeded=False,
            target_type="support_pack",
            target_id=pack.pk,
            target_repr=f"贊助禮包 #{pack.pk}",
            details={
                "error_code": exc.code,
                "next_eligible_at": next_eligible_at.isoformat() if next_eligible_at else "",
            },
        )
        return redirect(f"{destination}#pack-{pack.pk}")
    return _render_checkout(request, order, config, SiteConfiguration.get().site_name)


def _render_checkout(request, order, config, site_name):
    """一次性 checkout 表單不能被快取或重送；付款前不入帳。"""
    form = checkout_form(order, config, site_name=site_name, urls=_callback_urls(request, order))
    set_audit_context(
        request,
        action="billing.support_pack_checkout_started",
        description="建立 credit 禮包付款訂單並前往綠界付款",
        succeeded=True,
        target_type="payment_order",
        target_id=order.merchant_trade_no,
        details={
            "amount_twd": order.amount_twd,
            "credits": order.credits,
            "support_pack_id": order.support_pack_id,
            "environment": order.environment,
            "choose_payment": config.choose_payment,
        },
    )
    response = render(
        request,
        "payments/checkout.html",
        {"order": order, "form": form, "is_stage": config.is_stage, "order_url": _order_url(order),
         **task_return_context(request, token=order.return_task)},
    )
    # 這一頁帶著一次性的訂單編號，不能被快取、也不該被 bfcache 還原後重送
    response["Cache-Control"] = "no-store"
    return response


def _query_ecpay(request, order: PaymentOrder) -> str:
    """訂單頁順便向綠界查一次；回傳查詢失敗的代碼，查成了或這次不必查都是空字串。

    查到付款成功會當場入帳，會員的餘額也跟著重讀，頁首才不會還是入帳前的數字。
    """
    try:
        outcome = reconcile_order(order, config=ecpay.EcpayConfig.from_settings())
    except ecpay.EcpayError as exc:
        logger.info("ECPay query for %s failed: %s", order.merchant_trade_no, exc.code)
        return exc.code
    except PaymentRetryLater:
        return "retry_later"
    if outcome is not None and outcome.credited:
        request.user.refresh_from_db(fields=["credits"])
    return ""


@login_required
@require_GET
def order_detail(request, merchant_trade_no):
    """訂單狀態頁：付款結果、入帳情形；還在等待付款時順便向綠界查一次。

    只看得到自己的單，別人的一律 404（不洩漏編號是否存在）。
    """
    order = get_object_or_404(PaymentOrder, merchant_trade_no=merchant_trade_no, user=request.user)
    query_error = ""
    if order.is_open and ecpay.is_enabled():
        query_error = _query_ecpay(request, order)
        order.refresh_from_db()   # 等綠界回覆的這段時間，付款通知可能已經先入帳
    set_audit_context(
        request,
        target_type="payment_order",
        target_id=order.merchant_trade_no,
        details={"status": order.status, "query_error": query_error},
    )
    age = timezone.now() - order.created_at
    auto_refresh = (
        order.status == PaymentOrder.Status.PENDING
        and not order.payment_info
        and age.total_seconds() < AUTO_REFRESH_WINDOW_MINUTES * 60
    )
    return render(
        request,
        "payments/order.html",
        {
            "order": order,
            **task_return_context(request, token=order.return_task),
            "auto_refresh_seconds": AUTO_REFRESH_SECONDS if auto_refresh else 0,
            "query_error": query_error,
        },
    )


@login_required
@never_cache
@require_GET
def return_task(request):
    """返回只是安全導覽；目前售價及是否執行仍由目的頁重新顯示、會員再次確認。"""
    task = resolve_return_task(request.user, request.GET.get("return_task", ""))
    if task is None:
        messages.info(request, site_text("task_return.invalid"))
        return redirect("books:my_books")
    return redirect(task.destination)


class _EcpayCallback:
    """一次綠界回呼：送來的欄位、目前的金流設定，以及驗章後對到的訂單。

    order 是 None 代表驗不過（原因在 error_code），這時什麼資料都不碰，只留下稽核紀錄。
    驗過的回呼，稽核一律歸在付錢的那位會員名下——回呼本身沒有登入身分。
    """

    def __init__(self, request):
        self.request = request
        self.fields = request.POST.dict()
        self.config = ecpay.EcpayConfig.from_settings()
        self.order, self.error_code = order_for_callback(self.fields, self.config)

    def audit_rejected(self, *, action: str, description: str) -> None:
        """驗章失敗、特店不符或找不到訂單：記下對方聲稱的訂單編號與拒絕原因。"""
        set_audit_context(
            self.request,
            action=action,
            description=description,
            succeeded=False,
            target_type="payment_order",
            target_id=str(self.fields.get("MerchantTradeNo", ""))[:20],
            details={"error_code": self.error_code},
        )

    def audit_deferred(self, error_code: str) -> None:
        """暫時處理不了（資料庫忙碌、併發搶輸）：紀錄上是一次沒處理成的回呼。"""
        self._audit(succeeded=False, details={"error_code": error_code})

    def audit_outcome(self, outcome, *, action: str, description: str) -> None:
        """把一次付款結果寫進活動紀錄；轉待人工處理的算沒處理成。"""
        self._audit(
            action=action,
            description=description,
            succeeded=outcome.code != PaymentOrder.Status.NEEDS_REVIEW,
            details={
                "outcome": outcome.code,
                "changed": outcome.changed,
                "credited": outcome.credited,
                "rtn_code": str(self.fields.get("RtnCode", ""))[:20],
                "payment_type": str(self.fields.get("PaymentType", ""))[:40],
                "simulate_paid": str(self.fields.get("SimulatePaid", "")) == "1",
                "failure_code": outcome.order.failure_code,
            },
        )

    def audit_payment_info(self, saved: bool) -> None:
        """取號結果有沒有存下來。"""
        self._audit(
            details={
                "rtn_code": str(self.fields.get("RtnCode", ""))[:20],
                "payment_type": str(self.fields.get("PaymentType", ""))[:40],
                "saved": saved,
            },
        )

    def _audit(self, **context) -> None:
        set_audit_context(
            self.request,
            actor=self.order.user,
            target_type="payment_order",
            target_id=self.order.merchant_trade_no,
            **context,
        )


def _plain(text: str, status: int = 200) -> HttpResponse:
    """綠界只認純文字的 1|OK；其他內容一律視為沒收到，會照規則重送。"""
    return HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")


def _see_other(url: str) -> HttpResponseRedirect:
    """303：綠界導回是跨站 POST，讓瀏覽器改用 GET 去目的頁。"""
    response = HttpResponseRedirect(url)
    response.status_code = 303
    return response


@csrf_exempt
@require_POST
def ecpay_notification(request):
    """綠界的付款結果通知（ReturnURL）：伺服器對伺服器，入帳的權威來源。

    回 1|OK 表示「收到且處理完了」，包括重複通知與付款失敗——綠界就不會再送。
    驗章失敗回 400；資料庫忙碌回 503，讓綠界照它的規則（每 5–15 分鐘、當天 4 次）重送。
    """
    callback = _EcpayCallback(request)
    if callback.order is None:
        callback.audit_rejected(
            action="billing.ecpay_notification_rejected",
            description="拒絕無法驗證的綠界付款通知",
        )
        return _plain(f"0|{callback.error_code}", status=400)
    try:
        outcome = apply_payment_result(callback.order, callback.fields, config=callback.config)
    except PaymentRetryLater as exc:
        callback.audit_deferred(str(exc))
        return _plain("0|RetryLater", status=503)
    callback.audit_outcome(
        outcome,
        action="billing.ecpay_notification_received",
        description="收到綠界付款結果通知",
    )
    return _plain("1|OK")


@csrf_exempt
@require_POST
def ecpay_result(request):
    """付款完成後瀏覽器被綠界導回來（OrderResultURL）。

    帶的是與付款結果通知同一組、同樣簽過章的資料，所以驗章通過就照樣套用——
    本機沒有公開網址、收不到伺服器通知時，入帳就靠這一條。之後 303 轉到訂單頁。
    """
    callback = _EcpayCallback(request)
    if callback.order is None:
        callback.audit_rejected(
            action="billing.ecpay_result_rejected",
            description="拒絕無法驗證的綠界付款導回",
        )
        return _see_other(reverse("books:support_packs"))
    try:
        outcome = apply_payment_result(callback.order, callback.fields, config=callback.config)
    except PaymentRetryLater:
        # 伺服器通知或訂單頁的查詢會補上，這裡不必讓會員卡住；紀錄上仍是一次沒處理成的導回
        callback.audit_deferred("retry_later")
    else:
        callback.audit_outcome(
            outcome,
            action="billing.ecpay_result_received",
            description="付款後由綠界導回",
        )
    return _see_other(_order_url(callback.order))


@csrf_exempt
@require_POST
def ecpay_payment_info(request):
    """ATM／超商代碼／條碼的取號結果（PaymentInfoURL）：記下繳費資訊，付款還沒發生。"""
    callback = _EcpayCallback(request)
    if callback.order is None:
        callback.audit_rejected(
            action="billing.ecpay_payment_info_rejected",
            description="拒絕無法驗證的綠界取號通知",
        )
        return _plain(f"0|{callback.error_code}", status=400)
    saved = record_payment_info(callback.order, callback.fields)
    callback.audit_payment_info(saved)
    return _plain("1|OK")
