"""綠界金流：簽章、開單、付款通知、導回、對帳，以及它們跟入帳規則的接縫。

這一組測試守的是「錢收到了才入帳、而且只入帳一次」：

* CheckMacValue 必須跟綠界一模一樣——用官方文件的範例與 stage 實際接受過的訂單當測試向量；
* 付費 credit 禮包按下購買只開現金訂單，付款確認前不入帳；免費禮包不經金流直接領取；
* 驗章沒過的通知什麼都不能碰；驗過的通知不論重送幾次、從哪條路來，都只入帳一次；
* 付了錢卻不能入帳（限購重複付款、金額不符、已停用的舊制儲值單）要停在「待人工處理」，
  不能吞掉、也不能重複給；
* 入帳照下單當下的快照，下單後禮包下架、改 credits 都不影響已經付錢的人。
"""
import re
import subprocess
import sys
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, patch
from uuid import uuid4

from django.conf import settings
from django.contrib import admin as django_admin
from django.contrib.auth.models import AnonymousUser, Permission
from django.contrib.messages import get_messages
from django.core.cache import cache, caches
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    CreditTransaction,
    SupportPack,
    SupportPackPurchase,
    SupportPackPurchaseState,
    User,
)
from accounts.services import SupportPackPurchaseError, purchase_support_pack
from audit.models import ActivityLog
from core.models import SiteConfiguration
from core.testing import lock_conflict
from core.texts import site_text

from . import ecpay
from .models import PaymentOrder
from .services import (
    QUERY_BLOCKED_KEY,
    QUERY_GLOBAL_KEY,
    apply_payment_result,
    create_order,
    reconcile_order,
)

KEY = "pwFHCqoQZGmho4w6"
IV = "EkRm7iFT261dpevs"
MERCHANT = "3002607"
CONFIG = ecpay.EcpayConfig(
    environment="stage",
    merchant_id=MERCHANT,
    hash_key=KEY,
    hash_iv=IV,
    choose_payment="Credit",
    accept_simulated_payments=True,
)
# 節流狀態的快取在正式設定裡是 data/ 底下的檔案快取；測試一律換成記憶體，不碰真正的資料夾
TEST_CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "payments": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "payments-tests",
    },
}
ECPAY_SETTINGS = {
    "ECPAY_ENABLED": True,
    "ECPAY_ENVIRONMENT": "stage",
    "ECPAY_MERCHANT_ID": MERCHANT,
    "ECPAY_HASH_KEY": KEY,
    "ECPAY_HASH_IV": IV,
    "ECPAY_CALLBACK_BASE_URL": "https://pay.example.test",
    "ECPAY_CHOOSE_PAYMENT": "Credit",
    "ECPAY_ACCEPT_SIMULATED_PAYMENTS": True,
}


def signed(fields, key=KEY, iv=IV):
    """幫一組欄位簽上 CheckMacValue，模擬綠界送來的資料。"""
    fields = dict(fields)
    fields["CheckMacValue"] = ecpay.check_mac_value(fields, key, iv)
    return fields


def notice(order, **overrides):
    """一份付款成功的通知（欄位與綠界文件的範例相同），可覆寫任何欄位後再簽章。"""
    fields = {
        "CustomField1": "",
        "CustomField2": "",
        "CustomField3": "",
        "CustomField4": "",
        "MerchantID": order.merchant_id,
        "MerchantTradeNo": order.merchant_trade_no,
        "PaymentDate": "2026/09/26 16:20:05",
        "PaymentType": "Credit_CreditCard",
        "PaymentTypeChargeFee": "3",
        "RtnCode": "1",
        "RtnMsg": "交易成功",
        "SimulatePaid": "0",
        "StoreID": "",
        "TradeAmt": str(order.amount_twd),
        "TradeDate": "2026/09/26 16:19:40",
        "TradeNo": "2609261619401234",
    }
    fields.update(overrides)
    return signed(fields)


def query_body(order, trade_status="1", **overrides):
    """QueryTradeInfo 的原始回應：沒有 URL 編碼的 k=v&k=v，最後附上簽章。"""
    fields = {
        "CustomField1": "",
        "CustomField2": "",
        "CustomField3": "",
        "CustomField4": "",
        "HandlingCharge": "0",
        "ItemName": f"綴章 贊助禮包 {order.support_pack_name} x 1",
        "MerchantID": order.merchant_id,
        "MerchantTradeNo": order.merchant_trade_no,
        "PaymentDate": "2026/09/26 16:20:05" if trade_status == "1" else "",
        "PaymentType": "Credit_CreditCard" if trade_status == "1" else "",
        "PaymentTypeChargeFee": "0",
        "StoreID": "",
        "TradeAmt": str(order.amount_twd),
        "TradeDate": "2026/09/26 16:19:40",
        "TradeNo": "2609261619401234",
        "TradeStatus": trade_status,
    }
    fields.update(overrides)
    fields = signed(fields)
    return "&".join(f"{key}={value}" for key, value in fields.items())


def http_response(body, status=200):
    """requests.post 的替身。"""
    return Mock(status_code=status, text=body, encoding=None)


def pack_card(page: str, pack) -> str:
    """從禮包頁的 HTML 取出某個禮包的卡片。"""
    return re.search(rf'<article[^>]+id="pack-{pack.pk}".*?</article>', page, re.S).group()


@override_settings(CACHES=TEST_CACHES)
class PaymentTestCase(TestCase):
    """共用的會員、禮包與下單工具。"""

    def setUp(self):
        """每一則都從乾淨的快取開始：查詢節流與全站設定都存在快取裡。"""
        cache.clear()
        caches["payments"].clear()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="payer")

    def pack(self, **overrides):
        """建一個付費禮包（新台幣售價，付款確認後才入帳）。"""
        spec = {
            "name": f"測試禮包 {SupportPack.objects.count() + 1}",
            "credits": 500,
            "price_twd": 120,
            "purchase_interval_days": 30,
        }
        spec.update(overrides)
        return SupportPack.objects.create(**spec)

    def order(self, pack=None, user=None, **overrides):
        """直接建立一張與 create_order 相同快照的禮包現金訂單。

        略過開單時的資格檢查，結算、對帳與回呼測試才能自由安排「同時開了兩張單」這類情境。
        """
        pack = pack or self.pack()
        order = PaymentOrder.objects.create(
            user=user or self.user, kind=PaymentOrder.Kind.SUPPORT_PACK,
            support_pack=pack, support_pack_name=pack.name,
            credits=pack.credits, amount_twd=pack.price_twd,
            environment=CONFIG.environment, merchant_id=CONFIG.merchant_id,
        )
        if overrides:
            PaymentOrder.objects.filter(pk=order.pk).update(**overrides)
            order.refresh_from_db()
        return order

    def legacy_topup(self, user=None, **overrides):
        """已停用的舊制儲值單：只留現金金額與綠界紀錄，沒有禮包、credits 或購買紀錄。"""
        spec = {
            "user": user or self.user,
            "kind": PaymentOrder.Kind.COIN_TOPUP,
            "amount_twd": 250,
            "environment": CONFIG.environment,
            "merchant_id": CONFIG.merchant_id,
        }
        spec.update(overrides)
        return PaymentOrder.objects.create(**spec)

    def credits(self, user=None):
        """重新讀一次餘額。"""
        user = user or self.user
        user.refresh_from_db(fields=["credits"])
        return user.credits


class CheckMacValueTests(TestCase):
    """檢查碼要跟綠界算得一模一樣，差一個字元整筆交易就會被退回。"""

    def test_official_example_from_the_ecpay_documentation(self):
        """綠界文件（developers.ecpay.com.tw/2902）的官方範例。"""
        params = {
            "TradeDesc": "促銷方案",
            "PaymentType": "aio",
            "MerchantTradeDate": "2023/03/12 15:30:23",
            "MerchantTradeNo": "ecpay20230312153023",
            "MerchantID": "3002607",
            "ReturnURL": "https://www.ecpay.com.tw/receive.php",
            "ItemName": "Apple iphone 15",
            "TotalAmount": "30000",
            "ChoosePayment": "ALL",
            "EncryptType": "1",
        }
        self.assertEqual(
            ecpay.check_mac_value(params, KEY, IV),
            "6C51C9E6888DE861FD62FB1DD17029FC742634498FD813DC43D4243B5685B840",
        )

    def test_vectors_accepted_by_the_stage_server(self):
        """中文、空白與 `~`：這兩組訂單都被 stage 實際接受過。`~` 要編成 %7e（官方 Python SDK 漏了）。"""
        base = {
            "MerchantID": "3002607",
            "PaymentType": "aio",
            "TotalAmount": "100",
            "ReturnURL": "https://example.com/ecpay/return",
            "ChoosePayment": "Credit",
            "EncryptType": "1",
        }
        chinese = {
            **base,
            "MerchantTradeNo": "TXPROBE260926161002",
            "MerchantTradeDate": "2026/09/26 16:10:02",
            "TradeDesc": "Texere 綴章 贊助",
            "ItemName": "綴章贊助禮包 x1",
        }
        tilde = {
            **base,
            "MerchantTradeNo": "TXPROBE260926161030",
            "MerchantTradeDate": "2026/09/26 16:10:30",
            "TradeDesc": "Texere 綴章~贊助",
            "ItemName": "綴章贊助禮包 A~B x1",
        }
        self.assertEqual(
            ecpay.check_mac_value(chinese, KEY, IV),
            "BC709B52033CD77E19F084168FE8E6FE5109D17E27B2997ACB6C59FA42A249A6",
        )
        self.assertEqual(
            ecpay.check_mac_value(tilde, KEY, IV),
            "2CA4DB07BB5AA601C6C056BDDF0D21DCE4F14531648721A59E138AA2A87BE73A",
        )

    def test_responses_generated_by_ecpay_verify(self):
        """綠界自己簽的查詢回應（一筆未付款、一筆查無此單）驗得過。"""
        unpaid = (
            "CustomField1=&CustomField2=&CustomField3=&CustomField4=&HandlingCharge=0"
            "&ItemName=綴章贊助禮包 x1&MerchantID=3002607&MerchantTradeNo=TXPROBE260926161002"
            "&PaymentDate=&PaymentType=&PaymentTypeChargeFee=0&StoreID=&TradeAmt=100"
            "&TradeDate=2026/09/26 16:10:03&TradeNo=2609261610039322&TradeStatus=0"
            "&CheckMacValue=D4DEC91EE1DF597967CEAEC68FE7AE77C7F0B2E245798623DE2B1D8D952D266F"
        )
        not_found = (
            "HandlingCharge=0&ItemName=&MerchantID=3002607&MerchantTradeNo=TXNOSUCHORDER000001"
            "&PaymentDate=&PaymentType=&PaymentTypeChargeFee=0&TradeAmt=0&TradeDate=&TradeNo="
            "&TradeStatus=10200047"
            "&CheckMacValue=CBFFD0BB6CE9B9E3D4DB748F9B26AC9E25038622C5B1D0BB37D16BA1C8FA89AF"
        )
        for body in (unpaid, not_found):
            with self.subTest(body=body[:60]):
                self.assertTrue(ecpay.verify_check_mac_value(ecpay.parse_raw_response(body), KEY, IV))

    def test_tampering_or_a_missing_signature_fails(self):
        """改任何一個欄位、少了簽章、或用別組金鑰簽的，一律驗不過。"""
        fields = signed({"MerchantID": MERCHANT, "RtnCode": "1", "TradeAmt": "120"})
        self.assertTrue(ecpay.verify_check_mac_value(fields, KEY, IV))
        self.assertTrue(
            ecpay.verify_check_mac_value({**fields, "CheckMacValue": fields["CheckMacValue"].lower()}, KEY, IV)
        )
        self.assertFalse(ecpay.verify_check_mac_value({**fields, "TradeAmt": "1"}, KEY, IV))
        self.assertFalse(ecpay.verify_check_mac_value({**fields, "Extra": ""}, KEY, IV))
        self.assertFalse(ecpay.verify_check_mac_value({k: v for k, v in fields.items() if k != "CheckMacValue"}, KEY, IV))
        self.assertFalse(ecpay.verify_check_mac_value(fields, "otherkey00000000", IV))

    def test_malformed_signatures_are_rejected_without_crashing(self):
        """非 ASCII、長度不對的 CheckMacValue 直接判失敗；compare_digest 碰到非 ASCII 字串會擲例外。"""
        fields = signed({"MerchantID": MERCHANT, "RtnCode": "1"})
        for bad in ("é", "ａ" * 64, "0" * 63, fields["CheckMacValue"] + "0", " " + fields["CheckMacValue"]):
            with self.subTest(bad=bad[:8]):
                self.assertFalse(ecpay.verify_check_mac_value({**fields, "CheckMacValue": bad}, KEY, IV))

    def test_keys_never_show_up_in_reprs_or_error_reports(self):
        """設定物件的 repr 不帶金鑰；錯誤頁的設定清單也會遮掉 ECPAY_HASH_IV。"""
        self.assertNotIn(KEY, repr(CONFIG))
        self.assertNotIn(IV, repr(CONFIG))
        from core.error_reporting import TexereExceptionReporterFilter

        with override_settings(ECPAY_HASH_KEY=KEY, ECPAY_HASH_IV=IV):
            safe = TexereExceptionReporterFilter().get_safe_settings()
        self.assertNotEqual(safe["ECPAY_HASH_IV"], IV)
        self.assertNotEqual(safe["ECPAY_HASH_KEY"], KEY)

    def test_rearranged_signed_fields_are_flagged(self):
        """簽章把鍵名轉小寫、又把 &k=v 串起來：改鍵名大小寫或把欄位摺進前一個值，簽章不變——這些要另外擋。"""
        genuine = {"MerchantID": MERCHANT, "RtnCode": "1", "RtnMsg": "交易成功", "SimulatePaid": "1", "StoreID": ""}
        folded = {"MerchantID": MERCHANT, "RtnCode": "1", "RtnMsg": "交易成功&SimulatePaid=1", "StoreID": ""}
        renamed = {"MerchantID": MERCHANT, "RtnCode": "1", "RtnMsg": "交易成功", "simulatepaid": "1", "StoreID": ""}
        self.assertEqual(
            ecpay.check_mac_value(genuine, KEY, IV), ecpay.check_mac_value(folded, KEY, IV)
        )
        self.assertEqual(
            ecpay.check_mac_value(genuine, KEY, IV), ecpay.check_mac_value(renamed, KEY, IV)
        )
        self.assertFalse(ecpay.ambiguous_fields(genuine))
        self.assertTrue(ecpay.ambiguous_fields(folded))
        self.assertTrue(ecpay.ambiguous_fields(renamed))
        self.assertTrue(ecpay.ambiguous_fields({**genuine, "rtncode": "1"}))

    def test_raw_response_parsing_keeps_plus_and_percent_literal(self):
        """查詢回應沒有編碼，`+`、`%`、`/`、空白都要原樣保留，驗章才對得上。"""
        parsed = ecpay.parse_raw_response("ItemName=A+B 100% x/1&TradeStatus=0&Empty=")
        self.assertEqual(parsed, {"ItemName": "A+B 100% x/1", "TradeStatus": "0", "Empty": ""})

    def test_item_text_is_stripped_of_characters_ecpay_rejects(self):
        """# 是多品項分隔、& 會切壞查詢回應、<> 會被當成 HTML：送出前先清掉並截短。"""
        self.assertEqual(ecpay.safe_text("限定#禮包 & <b>好物</b> 100%+", 200), "限定 禮包 b 好物 /b 100")
        self.assertEqual(len(ecpay.safe_text("字" * 500, 200)), 200)

    def test_order_numbers_fit_ecpay_rules(self):
        """訂單編號：20 碼以內的英數字，帶時間、尾碼隨機。"""
        numbers = {PaymentOrder.generate_no() for _ in range(50)}
        self.assertEqual(len(numbers), 50)
        for number in numbers:
            self.assertRegex(number, r"^TX\d{12}[A-Z2-9]{6}$")
            self.assertEqual(len(number), 20)


@override_settings(**ECPAY_SETTINGS)
class CheckoutTests(PaymentTestCase):
    """付費 credit 禮包：按下購買就開一張現金訂單並送往綠界；付款確認前不入帳。"""

    def buy(self, pack, **data):
        """以登入的會員在禮包頁按下購買（帶著頁面發的請求識別碼）。"""
        self.client.force_login(self.user)
        return self.client.post(
            reverse("books:buy_support_pack"), {"pack": pack.pk, "request_key": str(uuid4()), **data},
        )

    def messages_of(self, response):
        """這一個請求留給下一頁顯示的訊息。"""
        return [str(message) for message in get_messages(response.wsgi_request)]

    def test_buying_a_paid_pack_creates_a_pending_order_and_a_signed_form_to_ecpay(self):
        """回應是一張自動送出的表單：欄位齊全、簽章正確、網址對、不帶金鑰、不快取、不入帳。"""
        pack = self.pack(name="創作加油禮包")

        response = self.buy(pack)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "payments/checkout.html")
        self.assertEqual(response["Cache-Control"], "no-store")
        order = PaymentOrder.objects.get()
        self.assertEqual(
            (order.kind, order.status, order.support_pack_id, order.support_pack_name, order.credits, order.amount_twd),
            (PaymentOrder.Kind.SUPPORT_PACK, PaymentOrder.Status.PENDING, pack.pk, "創作加油禮包", 500, 120),
        )
        self.assertEqual((order.environment, order.merchant_id, order.return_task), ("stage", MERCHANT, ""))
        self.assertIsNone(order.purchase_id)
        form = response.context["form"]
        fields = form["fields"]
        self.assertEqual(form["action"], "https://payment-stage.ecpay.com.tw/Cashier/AioCheckOut/V5")
        self.assertEqual(fields["MerchantTradeNo"], order.merchant_trade_no)
        self.assertEqual(fields["TotalAmount"], "120")
        self.assertEqual(fields["ChoosePayment"], "Credit")
        self.assertEqual(fields["EncryptType"], "1")
        self.assertEqual(fields["ReturnURL"], "https://pay.example.test/payments/ecpay/notifications/")
        self.assertEqual(fields["OrderResultURL"], "http://testserver/payments/ecpay/results/")
        self.assertEqual(
            fields["ClientBackURL"],
            f"http://testserver{reverse('payments:order', args=[order.merchant_trade_no])}",
        )
        self.assertNotIn("PaymentInfoURL", fields)
        self.assertRegex(fields["MerchantTradeDate"], r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertIn("創作加油禮包", fields["ItemName"])
        self.assertTrue(ecpay.verify_check_mac_value(fields, KEY, IV))
        content = response.content.decode()
        self.assertNotIn(KEY, content)
        self.assertNotIn(IV, content)
        self.assertIn(fields["CheckMacValue"], content)
        self.assertIn(order.merchant_trade_no, content)
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())
        started = ActivityLog.objects.get(action="billing.support_pack_checkout_started")
        self.assertTrue(started.succeeded)
        self.assertEqual(started.target_id, order.merchant_trade_no)
        self.assertEqual(
            (started.details["amount_twd"], started.details["credits"], started.details["support_pack_id"]),
            (120, 500, pack.pk),
        )

    def test_every_checkout_gets_a_fresh_order_number(self):
        """綠界的訂單編號用過就不能再用，所以重按一次就是一張新單（付款前都不入帳）。"""
        pack = self.pack()
        self.buy(pack)
        self.buy(pack)
        numbers = list(PaymentOrder.objects.values_list("merchant_trade_no", flat=True))
        self.assertEqual(len(set(numbers)), 2)
        self.assertEqual(self.credits(), 0)

    def test_client_supplied_amounts_cannot_change_the_order_snapshot(self):
        """金額、credits 與名稱只取伺服器上的禮包；表單多塞欄位也改不了訂單與送往綠界的金額。"""
        pack = self.pack()

        response = self.buy(
            pack, amount_twd="1", price_twd="1", TotalAmount="1", credits="999999", support_pack_name="偽造禮包",
        )

        self.assertEqual(response.status_code, 200)
        order = PaymentOrder.objects.get()
        self.assertEqual((order.amount_twd, order.credits, order.support_pack_name), (120, 500, pack.name))
        self.assertEqual(response.context["form"]["fields"]["TotalAmount"], "120")

    def test_checkout_requires_login_csrf_post_and_a_real_pack(self):
        """沒登入導去登入、少了 CSRF 回 403、GET 不收、亂填禮包回 404：都不開單。"""
        url = reverse("books:buy_support_pack")
        pack = self.pack()

        anonymous = self.client.post(url, {"pack": pack.pk})
        self.assertEqual(anonymous.status_code, 302)
        self.assertTrue(anonymous["Location"].startswith(reverse("accounts:login")))
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(url, {"pack": pack.pk}).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url, {"pack": pack.pk}).status_code, 405)
        for raw in ("987654", "abc", ""):
            with self.subTest(pack=raw):
                self.assertEqual(self.client.post(url, {"pack": raw}).status_code, 404)
        self.assertFalse(PaymentOrder.objects.exists())

    def test_site_names_are_cleaned_before_they_reach_ecpay(self):
        """網站名稱裡的 # & < > 送出前清掉，保留原有綠界欄位保護。"""
        config = SiteConfiguration.get()
        config.site_name = "A#B & <C>"
        config.save()
        fields = self.buy(self.pack()).context["form"]["fields"]
        self.assertNotRegex(fields["ItemName"], r"[#&<>]")
        self.assertNotRegex(fields["TradeDesc"], r"[#&<>]")
        self.assertTrue(ecpay.verify_check_mac_value(fields, KEY, IV))

    @override_settings(ECPAY_CHOOSE_PAYMENT="ALL")
    def test_offline_payment_methods_also_send_the_payment_info_url(self):
        """可以選 ATM／超商代碼時才附上取號結果的網址（純信用卡時綠界不認得它）。"""
        fields = self.buy(self.pack()).context["form"]["fields"]
        self.assertEqual(fields["ChoosePayment"], "ALL")
        self.assertEqual(fields["PaymentInfoURL"], "https://pay.example.test/payments/ecpay/payment-info/")

    def test_ineligible_members_are_stopped_before_paying(self):
        """限購一次已經買過：付款前就擋下，不開單、不讓人付了錢才發現買不了。"""
        pack = self.pack(purchase_interval_days=0)
        order = self.order(pack)
        apply_payment_result(order, notice(order), config=CONFIG)

        response = self.buy(pack)

        self.assertRedirects(
            response, f"{reverse('books:support_packs')}#pack-{pack.pk}", fetch_redirect_response=False
        )
        self.assertEqual(self.messages_of(response), [site_text("plans.error_already_purchased")])
        self.assertEqual(PaymentOrder.objects.count(), 1)
        self.assertEqual(self.credits(), 500)
        denied = ActivityLog.objects.get(action="billing.support_pack_checkout_denied")
        self.assertFalse(denied.succeeded)
        self.assertEqual(denied.target_id, str(pack.pk))
        self.assertEqual(denied.details["error_code"], "already_purchased")

    def test_cooldown_inactive_and_sale_window_stop_new_orders(self):
        """回購冷卻中、停用、尚未開賣或已結束販售的禮包都不開單，稽核記下原因。"""
        now = timezone.now()
        cooling = self.pack(purchase_interval_days=30)
        paid = self.order(cooling)
        apply_payment_result(paid, notice(paid), config=CONFIG)
        cases = (
            (cooling, "purchase_cooldown"),
            (self.pack(is_active=False), "inactive"),
            (self.pack(available_from=now + timedelta(days=1)), "not_started"),
            (self.pack(available_until=now - timedelta(minutes=1)), "ended"),
        )
        for pack, code in cases:
            with self.subTest(code=code):
                response = self.buy(pack)
                self.assertRedirects(
                    response, f"{reverse('books:support_packs')}#pack-{pack.pk}", fetch_redirect_response=False
                )
                denied = ActivityLog.objects.get(
                    action="billing.support_pack_checkout_denied", target_id=str(pack.pk),
                )
                self.assertEqual(denied.details["error_code"], code)
        self.assertEqual(list(PaymentOrder.objects.values_list("pk", flat=True)), [paid.pk])
        self.assertEqual(self.credits(), 500)

    def test_free_packs_are_claimed_directly_without_ecpay(self):
        """免費禮包沒有款項可收（綠界也不收 0 元），直接入帳、不開訂單。"""
        pack = self.pack(price_twd=0, credits=50, purchase_interval_days=0)

        response = self.buy(pack)

        self.assertRedirects(
            response, f"{reverse('books:support_packs')}#pack-{pack.pk}", fetch_redirect_response=False
        )
        self.assertEqual(self.messages_of(response), [site_text("plans.purchased", pack=pack.name, n="50")])
        self.assertFalse(PaymentOrder.objects.exists())
        self.assertEqual(self.credits(), 50)
        purchase = SupportPackPurchase.objects.get()
        self.assertEqual((purchase.credits_granted, purchase.price_twd_snapshot), (50, 0))

    def test_the_pack_page_keeps_checkout_actions_without_intro_or_test_instructions(self):
        """禮包頁省略三段說明，保留購買與免費領取操作。"""
        paid = self.pack(name="付費禮包")
        free = self.pack(name="免費禮包", price_twd=0, credits=30)
        self.client.force_login(self.user)

        response = self.client.get(reverse("books:support_packs"))

        for key in ("plans.lede", "plans.ecpay_stage_notice", "plans.purchase_rule"):
            self.assertNotContains(response, site_text(key))
        self.assertContains(response, site_text("plans.title"))
        self.assertContains(response, site_text("plans.packs_title"))
        cards = {card["pack"].pk: card for card in response.context["pack_cards"]}
        self.assertTrue(cards[paid.pk]["can_purchase"])
        self.assertTrue(cards[free.pk]["can_purchase"])
        page = response.content.decode()
        paid_card, free_card = pack_card(page, paid), pack_card(page, free)
        self.assertIn(f'action="{reverse("books:buy_support_pack")}"', paid_card)
        self.assertIn(site_text("plans.buy"), paid_card)
        self.assertIn(site_text("common.amount_twd", n="120"), paid_card)
        self.assertIn(site_text("plans.claim_free"), free_card)
        self.assertIn(site_text("plans.price_free"), free_card)
        with override_settings(ECPAY_ENVIRONMENT="production"):
            production = self.client.get(reverse("books:support_packs"))
        self.assertNotContains(production, site_text("plans.ecpay_stage_notice"))

    @override_settings(ECPAY_ENABLED=False)
    def test_without_ecpay_paid_packs_are_unavailable(self):
        """金流未啟用時付費禮包不開單也不入帳；免費禮包照常可領。"""
        paid = self.pack()
        free = self.pack(price_twd=0, credits=30, purchase_interval_days=0)

        response = self.buy(paid)

        self.assertRedirects(
            response, f"{reverse('books:support_packs')}#pack-{paid.pk}", fetch_redirect_response=False
        )
        self.assertEqual(self.messages_of(response), [site_text("plans.payment_unavailable_message")])
        self.assertFalse(PaymentOrder.objects.exists())
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertEqual(self.credits(), 0)
        page = self.client.get(reverse("books:support_packs"))
        cards = {card["pack"].pk: card for card in page.context["pack_cards"]}
        self.assertEqual((cards[paid.pk]["can_purchase"], cards[paid.pk]["status"]), (False, "payment_unavailable"))
        self.assertTrue(cards[free.pk]["can_purchase"])
        html = page.content.decode()
        paid_card = pack_card(html, paid)
        self.assertIn(site_text("plans.payment_unavailable"), paid_card)
        self.assertNotIn("<form", paid_card)
        self.assertIn(site_text("plans.claim_free"), pack_card(html, free))


@override_settings(**ECPAY_SETTINGS)
class NotificationTests(PaymentTestCase):
    """綠界的付款結果通知（ReturnURL）：驗章、冪等、照快照入帳。"""

    url = reverse("payments:ecpay_notification")

    def post(self, fields, client=None):
        """以綠界伺服器的身分送出通知（沒有 session、沒有 CSRF）。"""
        return (client or Client(enforce_csrf_checks=True)).post(self.url, fields)

    def test_a_verified_payment_credits_the_order_snapshot_once(self):
        """驗章通過 → 回 1|OK、入帳一次、留下不可變的購買紀錄，並歸到付款的會員名下。"""
        order = self.order()

        response = self.post(notice(order))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"1|OK")
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(order.ecpay_trade_no, "2609261619401234")
        self.assertEqual(order.payment_type, "Credit_CreditCard")
        self.assertIsNotNone(order.paid_at)
        self.assertEqual(self.credits(), 500)
        purchase = order.purchase
        self.assertEqual((purchase.credits_granted, purchase.price_twd_snapshot), (500, 120))
        self.assertIn(order.merchant_trade_no, purchase.transaction.action)
        log = ActivityLog.objects.get(action="billing.ecpay_notification_received")
        self.assertEqual(log.actor_id, self.user.pk)
        self.assertEqual(log.target_type, "payment_order")
        self.assertEqual(log.target_id, order.merchant_trade_no)
        self.assertTrue(log.details["credited"])
        self.assertNotIn(KEY, str(log.details))

    def test_repeated_notifications_are_idempotent(self):
        """綠界沒收到 1|OK 會重送：第二次、第三次都回 1|OK，但只入帳一次。"""
        order = self.order()
        fields = notice(order)
        for _ in range(3):
            self.assertEqual(self.post(fields).content, b"1|OK")
        self.assertEqual(self.credits(), 500)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)

    def test_query_notification_and_browser_result_together_credit_only_once(self):
        """訂單頁查詢、伺服器通知與付款後導回三條路都抵達：不論先後與次數，只入帳一次。"""
        order = self.order()
        self.client.force_login(self.user)
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(order))):
            page = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
        self.assertContains(page, 'data-status="paid"')
        self.assertEqual(page.context["user"].credits, 500)
        for _ in range(2):
            self.assertEqual(self.post(notice(order)).content, b"1|OK")
            self.assertEqual(Client().post(reverse("payments:ecpay_result"), notice(order)).status_code, 303)
        self.assertEqual(self.credits(), 500)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)

    def test_a_busy_database_asks_ecpay_to_retry_and_then_credits_once(self):
        """帳本寫入遇到鎖定衝突：整筆回滾、回 503 讓綠界重送；下一次重送照常入帳一次。"""
        order = self.order()
        with patch(
            "accounts.services.CreditTransaction.objects.create",
            side_effect=lock_conflict(),
        ):
            response = self.post(notice(order))
        self.assertEqual(response.status_code, 503)
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())

        self.assertEqual(self.post(notice(order)).content, b"1|OK")
        self.assertEqual(self.credits(), 500)
        self.assertEqual(SupportPackPurchase.objects.count(), 1)
        self.assertEqual(CreditTransaction.objects.count(), 1)

    def test_a_paid_legacy_topup_order_is_held_for_review_and_grants_nothing(self):
        """已停用的舊制儲值單之後才收到付款成功：錢是事實，轉待人工處理；不發 credits、不留購買紀錄。"""
        User.objects.filter(pk=self.user.pk).update(credits=37)
        order = self.legacy_topup()

        with self.assertLogs("payments.services", "WARNING"):
            response = self.post(notice(order))

        self.assertEqual(response.content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(
            (order.status, order.failure_code, order.purchase_id, order.paid_at),
            (PaymentOrder.Status.NEEDS_REVIEW, "coin_topup_retired", None, None),
        )
        self.assertEqual(order.ecpay_trade_no, "2609261619401234")
        self.assertEqual(self.credits(), 37)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())
        flagged = ActivityLog.objects.get(action="billing.ecpay_notification_received")
        self.assertFalse(flagged.succeeded)
        self.assertFalse(flagged.details["credited"])
        self.assertEqual(flagged.details["failure_code"], "coin_topup_retired")

        self.assertEqual(self.post(notice(order)).content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.NEEDS_REVIEW)
        self.assertEqual(self.credits(), 37)

    @override_settings(ACTIVITY_LOG_ANONYMOUS=False)
    def test_forged_notifications_change_nothing_and_are_always_audited(self):
        """簽章不對：回 400、不入帳；即使關掉匿名紀錄，偽造的通知也要留下紀錄。"""
        order = self.order()
        forged = {**notice(order), "TradeAmt": "1"}

        response = self.post(forged)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.content, b"0|check_mac_value_mismatch")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 0)
        rejected = ActivityLog.objects.get(action="billing.ecpay_notification_rejected")
        self.assertFalse(rejected.succeeded)
        self.assertEqual(rejected.details["error_code"], "check_mac_value_mismatch")

    def test_garbage_signatures_get_a_clean_rejection_on_every_callback(self):
        """亂填的簽章（含非 ASCII）三條回呼都要乾淨地拒絕，不能 500。"""
        order = self.order()
        forged = {**notice(order), "CheckMacValue": "é"}
        self.assertEqual(self.post(forged).status_code, 400)
        self.assertEqual(Client().post(reverse("payments:ecpay_result"), forged).status_code, 303)
        self.assertEqual(Client().post(reverse("payments:ecpay_payment_info"), forged).status_code, 400)
        self.assertEqual(self.credits(), 0)

    @override_settings(ECPAY_ACCEPT_SIMULATED_PAYMENTS=False)
    def test_a_simulated_payment_cannot_be_disguised_by_rearranging_fields(self):
        """把 SimulatePaid=1 摺進 RtnMsg（簽章不變）送來：拒絕，不入帳。"""
        order = self.order()
        genuine = notice(order, SimulatePaid="1")
        folded = {k: v for k, v in genuine.items() if k != "SimulatePaid"}
        folded["RtnMsg"] = genuine["RtnMsg"] + "&SimulatePaid=1"
        self.assertTrue(ecpay.verify_check_mac_value(folded, KEY, IV))

        response = self.post(folded)

        self.assertEqual(response.content, b"0|ambiguous_fields")
        self.assertEqual(self.credits(), 0)

    def test_other_merchants_and_unknown_orders_are_rejected(self):
        """別家特店的通知、找不到的訂單：都不碰資料。"""
        order = self.order()
        other_merchant = notice(order, MerchantID="2000132")
        unknown = notice(order, MerchantTradeNo="TX000000000000ZZZZZZ")
        self.assertEqual(self.post(other_merchant).content, b"0|merchant_mismatch")
        self.assertEqual(self.post(unknown).content, b"0|order_not_found")
        self.assertEqual(self.credits(), 0)

    def test_a_different_amount_is_held_for_review_instead_of_credited(self):
        """付款金額跟訂單對不起來：不入帳，轉待人工處理，仍回 1|OK 讓綠界停止重送。"""
        order = self.order()
        with self.assertLogs("payments.services", "WARNING"):
            response = self.post(notice(order, TradeAmt="12"))
        self.assertEqual(response.content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.NEEDS_REVIEW)
        self.assertEqual(order.failure_code, "amount_mismatch")
        self.assertEqual(self.credits(), 0)

    def test_a_failed_payment_can_still_be_followed_by_a_successful_one(self):
        """刷卡被拒記為付款未完成；之後同一張單真的付款成功，錢是事實，照樣入帳。"""
        order = self.order()
        self.post(notice(order, RtnCode="10100248", RtnMsg="拒絕交易"))
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.FAILED)
        self.assertEqual(order.rtn_msg, "拒絕交易")
        self.assertEqual(self.credits(), 0)

        self.post(notice(order))

        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(order.failure_code, "")
        self.assertEqual(self.credits(), 500)

    def test_failed_payments_with_the_dotnet_minimum_date_are_recorded(self):
        """付款失敗時綠界把 PaymentDate 填成 0001/01/01 00:00:00：要記為付款未完成，不能 500。

        2026-09-26 在 stage 實際發生：3D 驗證後付款失敗（10100058），換算 UTC 時溢位，
        伺服器回 500、綠界只會一直重送。
        """
        order = self.order()
        response = self.post(notice(
            order, RtnCode="10100058", RtnMsg="付款失敗", PaymentDate="0001/01/01 00:00:00",
        ))
        self.assertEqual(response.content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.FAILED)
        self.assertEqual(order.rtn_code, "10100058")
        self.assertIsNone(order.payment_date)
        self.assertEqual(self.credits(), 0)

    def test_payment_results_awaiting_confirmation_stay_pending(self):
        """10300066 是「付款結果待確認」，不是失敗：訂單維持等待付款。"""
        order = self.order()
        self.assertEqual(self.post(notice(order, RtnCode="10300066")).content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)

    def test_a_paid_order_ignores_later_failure_notices(self):
        """已入帳的單不會被一則較晚到的失敗通知改回去。"""
        order = self.order()
        self.post(notice(order))
        self.post(notice(order, RtnCode="10100248", RtnMsg="拒絕交易"))
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(self.credits(), 500)

    @override_settings(ECPAY_ACCEPT_SIMULATED_PAYMENTS=False)
    def test_simulated_payments_are_not_credited_when_not_accepted(self):
        """綠界後台的「模擬付款」不是真的收到錢：不接受時只記下來，訂單維持等待付款。"""
        order = self.order()
        response = self.post(notice(order, SimulatePaid="1"))
        self.assertEqual(response.content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        self.assertTrue(order.simulate_paid)
        self.assertEqual(self.credits(), 0)

    def test_simulated_payments_are_credited_on_stage_when_accepted(self):
        """stage 預設接受模擬付款，ATM／超商代碼才測得到入帳；訂單上會標示是模擬的。"""
        order = self.order()
        self.post(notice(order, SimulatePaid="1"))
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertTrue(order.simulate_paid)
        self.assertEqual(self.credits(), 500)

    def test_the_order_snapshot_wins_over_later_pack_changes(self):
        """下單後禮包改了 credits、停用又結束販售：已經付款的人照下單當時的條件入帳。"""
        pack = self.pack(credits=500)
        order = self.order(pack)
        pack.credits = 999
        pack.name = "改名後"
        pack.is_active = False
        pack.save()

        self.post(notice(order))

        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(self.credits(), 500)
        self.assertEqual(order.purchase.support_pack_name, order.support_pack_name)

    def test_paying_twice_for_a_once_only_pack_credits_once_and_flags_the_second(self):
        """兩個分頁各下一張限購一次的單、兩張都付了：只入帳一次，第二張轉待人工處理（要退款）。"""
        pack = self.pack(purchase_interval_days=0)
        first = self.order(pack)
        second = self.order(pack)

        self.post(notice(first))
        with self.assertLogs("payments.services", "WARNING"):
            self.post(notice(second, TradeNo="2609261619409999"))

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, PaymentOrder.Status.PAID)
        self.assertEqual(second.status, PaymentOrder.Status.NEEDS_REVIEW)
        self.assertEqual(second.failure_code, "already_purchased")
        self.assertIsNone(second.purchase)
        self.assertEqual(self.credits(), 500)
        flagged = ActivityLog.objects.get(
            action="billing.ecpay_notification_received", target_id=second.merchant_trade_no
        )
        self.assertFalse(flagged.succeeded)
        self.assertEqual(flagged.details["failure_code"], "already_purchased")

    def test_transient_conflicts_ask_ecpay_to_retry(self):
        """資料庫忙碌：什麼都不寫，回 503 讓綠界照規則重送。"""
        order = self.order()
        with patch(
            "payments.services.purchase_support_pack",
            side_effect=SupportPackPurchaseError("purchase_conflict", "busy"),
        ):
            response = self.post(notice(order))
        self.assertEqual(response.status_code, 503)
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 0)
        self.assertEqual(self.post(notice(order)).content, b"1|OK")
        self.assertEqual(self.credits(), 500)

    def test_losing_the_race_to_another_notification_rolls_the_credit_back(self):
        """入帳到一半發現訂單已被另一條通知定案：剛剛那筆入帳整個撤回，不多給一份、也不佔購買資格。"""
        order = self.order()
        with patch("payments.services._settle", return_value=False):
            outcome = apply_payment_result(order, notice(order), config=CONFIG)
        self.assertFalse(outcome.changed)
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)

    def test_callbacks_still_work_during_maintenance(self):
        """關站維護時綠界的通知照收：錢是維護前收的，不能等維護結束才入帳。"""
        config = SiteConfiguration.get()
        config.maintenance_mode = True
        config.save()
        order = self.order()
        self.assertEqual(self.post(notice(order)).content, b"1|OK")
        self.assertEqual(self.credits(), 500)

    def test_only_post_is_accepted(self):
        """通知只收 POST。"""
        self.assertEqual(self.client.get(self.url).status_code, 405)


@override_settings(**ECPAY_SETTINGS)
class OrderResultTests(PaymentTestCase):
    """付款後由綠界導回（OrderResultURL）：同一組簽章，驗過就入帳，然後轉到訂單頁。"""

    url = reverse("payments:ecpay_result")

    def test_a_verified_result_credits_and_redirects_to_the_order_page(self):
        """跨站 POST 沒有 session：驗章 → 入帳 → 303 到訂單頁，而且不發新的 CSRF cookie。"""
        order = self.order()
        client = Client(enforce_csrf_checks=True)

        response = client.post(self.url, notice(order))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], reverse("payments:order", args=[order.merchant_trade_no]))
        self.assertNotIn(settings.CSRF_COOKIE_NAME, response.cookies)
        self.assertEqual(self.credits(), 500)
        client.force_login(self.user)
        page = client.get(response["Location"])
        self.assertContains(page, 'data-status="paid"')

    def test_a_failed_payment_redirect_lands_on_the_order_page(self):
        """付款失敗也會被導回：帶著 0001/01/01 的付款時間，照樣記為付款未完成並轉到訂單頁。"""
        order = self.order()
        response = Client(enforce_csrf_checks=True).post(self.url, notice(
            order, RtnCode="10100058", RtnMsg="付款失敗", PaymentDate="0001/01/01 00:00:00",
        ))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], reverse("payments:order", args=[order.merchant_trade_no]))
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.FAILED)

    def test_a_deferred_result_is_audited_as_not_succeeded(self):
        """導回時資料庫忙碌：照樣轉到訂單頁，但稽核記為沒處理成。"""
        order = self.order()
        with patch(
            "payments.services.purchase_support_pack",
            side_effect=SupportPackPurchaseError("purchase_conflict", "busy"),
        ):
            response = self.client.post(self.url, notice(order))
        self.assertEqual(response.status_code, 303)
        log = ActivityLog.objects.get(target_id=order.merchant_trade_no, path=self.url)
        self.assertFalse(log.succeeded)
        self.assertEqual(log.details["error_code"], "retry_later")

    def test_an_unverifiable_result_changes_nothing(self):
        """簽章不對：不入帳，送回贊助禮包頁。"""
        order = self.order()
        response = self.client.post(self.url, {**notice(order), "RtnCode": "1", "TradeAmt": "999"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], reverse("books:support_packs"))
        self.assertEqual(self.credits(), 0)


@override_settings(**ECPAY_SETTINGS)
class OrderPageTests(PaymentTestCase):
    """訂單頁：只有本人看得到；還在等待付款時會（有節流地）向綠界查詢。"""

    def page(self, order, user=None):
        """以某位會員打開訂單頁。"""
        self.client.force_login(user or self.user)
        return self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))

    def test_only_the_owner_can_see_an_order(self):
        """別人的單回 404（不洩漏編號存不存在），也不會替別人向綠界查詢；沒登入導去登入。"""
        order = self.order()
        other = User.objects.create_user(birth_date="1990-01-01", username="stranger")
        with patch("payments.ecpay.requests.post") as gateway:
            self.assertEqual(self.page(order, other).status_code, 404)
            self.client.logout()
            anonymous = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
        gateway.assert_not_called()
        self.assertEqual(anonymous.status_code, 302)
        order.refresh_from_db()
        self.assertIsNone(order.last_queried_at)

    def test_a_legacy_topup_order_stays_a_read_only_record(self):
        """舊制儲值單只留付款紀錄：訂單頁說明已停用、顯示項目與金額，不提 credits，也不再向綠界查詢。"""
        order = self.legacy_topup(
            status=PaymentOrder.Status.PAID, ecpay_trade_no="2611231619400001", paid_at=timezone.now(),
        )
        with patch("payments.ecpay.requests.post") as gateway:
            page = self.page(order)
            account = self.client.get(reverse("accounts:account"))
        gateway.assert_not_called()
        self.assertEqual(order.get_kind_display(), "舊制儲值（已停用）")
        self.assertContains(page, 'data-status="paid"')
        self.assertContains(page, site_text("payment.retired_topup_note"))
        self.assertContains(page, f"<dt>{site_text('payment.label_item')}</dt>", html=True)
        self.assertContains(page, f"<dd>{order.get_kind_display()}</dd>", html=True)
        self.assertContains(page, site_text("common.amount_twd", n="250"))
        self.assertContains(page, "2611231619400001")
        self.assertNotContains(page, f"<dt>{site_text('payment.label_credits')}</dt>", html=True)
        self.assertNotContains(page, "金幣")
        self.assertContains(
            account,
            f'<a href="{reverse("payments:order", args=[order.merchant_trade_no])}">{order.get_kind_display()}</a>',
            html=True,
        )

    def test_a_pending_order_is_reconciled_by_querying_ecpay(self):
        """通知沒送到（例如本機沒有公開網址）：打開訂單頁時向綠界查，已付款就入帳。"""
        order = self.order()
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(order))) as post:
            response = self.page(order)
        self.assertEqual(post.call_count, 1)
        sent = post.call_args.kwargs["data"]
        self.assertTrue(ecpay.verify_check_mac_value(sent, KEY, IV))
        self.assertContains(response, 'data-status="paid"')
        self.assertEqual(self.credits(), 500)

    def test_query_redirect_never_resends_order_or_grants_credit(self):
        order = self.order()
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(order), status=307)) as post:
            response = self.page(order)
        post.assert_called_once()
        self.assertIs(post.call_args.kwargs["allow_redirects"], False)
        self.assertEqual(self.credits(), 0)
        self.assertContains(response, 'data-status="pending"')

    def test_unpaid_orders_stay_pending_and_queries_are_throttled(self):
        """還沒付：維持等待付款、頁面會自動重新整理；30 秒內再打開不會再查一次。"""
        order = self.order()
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(order, "0"))) as post:
            first = self.page(order)
            self.page(order)
        self.assertEqual(post.call_count, 1)
        self.assertContains(first, 'data-status="pending"')
        self.assertContains(first, 'http-equiv="refresh"')
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)

    def test_an_unsigned_query_response_is_not_trusted(self):
        """查詢回應簽章不對：不入帳，頁面照常顯示並提示稍後再試。"""
        order = self.order()
        body = query_body(order).replace("TradeAmt=120", "TradeAmt=121")
        with patch("payments.ecpay.requests.post", return_value=http_response(body)):
            response = self.page(order)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.credits(), 0)
        self.assertContains(response, 'data-status="pending"')

    def test_being_rate_limited_pauses_all_queries(self):
        """綠界回 403（查太快）：整站暫停查詢 30 分鐘，連強制查詢（後台、排程）也不再去撞它。"""
        order = self.order()
        other = self.order(self.pack())
        with patch("payments.ecpay.requests.post", return_value=http_response("", status=403)) as post:
            self.page(order)
            # 排除掉單筆間隔與全站 2 秒間隔，剩下能擋住的只有限流暫停
            PaymentOrder.objects.filter(pk=order.pk).update(last_queried_at=None)
            caches["payments"].delete(QUERY_GLOBAL_KEY)
            self.page(order)
            caches["payments"].delete(QUERY_GLOBAL_KEY)
            self.assertIsNone(reconcile_order(other, config=CONFIG, force=True))
        self.assertEqual(post.call_count, 1)
        self.assertIsNotNone(caches["payments"].get(QUERY_BLOCKED_KEY))

    def test_forced_queries_still_respect_the_site_wide_interval(self):
        """強制查詢只略過單筆 30 秒間隔；全站 2 秒間隔照樣遵守，不會連珠炮打綠界。"""
        first = self.order()
        second = self.order(self.pack())
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(first, "0"))) as post:
            reconcile_order(first, config=CONFIG, force=True)
            self.assertIsNone(reconcile_order(second, config=CONFIG, force=True))
        self.assertEqual(post.call_count, 1)

    def test_query_level_rejections_do_not_touch_the_order(self):
        """查詢本身被拒（TimeStamp 過期 10200084）不是訂單狀態：訂單不動，頁面提示稍後再試。"""
        order = self.order()
        body = query_body(order, "10200084")
        with patch("payments.ecpay.requests.post", return_value=http_response(body)):
            response = self.page(order)
        self.assertEqual(response.context["query_error"], "query_rejected")
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)

    def test_a_failed_trade_is_shown_as_not_completed(self):
        """綠界說交易沒成立（10200095）：顯示付款未完成，不入帳。"""
        order = self.order()
        with patch(
            "payments.ecpay.requests.post", return_value=http_response(query_body(order, "10200095"))
        ):
            response = self.page(order)
        self.assertContains(response, 'data-status="failed"')
        self.assertEqual(self.credits(), 0)

    def test_other_failure_statuses_from_a_query_are_not_left_pending(self):
        """查詢回來的失敗代碼不只 10200095（例如 3D 驗證失敗 10100058）：一樣顯示付款未完成。"""
        order = self.order()
        with patch(
            "payments.ecpay.requests.post", return_value=http_response(query_body(order, "10100058"))
        ):
            response = self.page(order)
        self.assertContains(response, 'data-status="failed"')
        self.assertEqual(self.credits(), 0)

    def test_settled_orders_do_not_query_ecpay(self):
        """已經定案的單不再查詢。"""
        order = self.order()
        apply_payment_result(order, notice(order), config=CONFIG)
        with patch("payments.ecpay.requests.post") as post:
            response = self.page(order)
        post.assert_not_called()
        self.assertContains(response, "付款成功，已入帳")

    def test_an_outdated_order_is_checked_again_before_claiming_a_slot(self):
        order = self.order()
        recent = self.order(self.pack())
        apply_payment_result(order, notice(order), config=CONFIG)
        PaymentOrder.objects.filter(pk=recent.pk).update(last_queried_at=timezone.now())
        with patch("payments.ecpay.requests.post") as post:
            self.assertIsNone(reconcile_order(order, config=CONFIG, force=True))
            self.assertIsNone(reconcile_order(recent, config=CONFIG))
        post.assert_not_called()
        self.assertIsNone(caches["payments"].get(QUERY_GLOBAL_KEY))

    def test_network_errors_are_reported_softly(self):
        """連不上綠界：頁面照常顯示，提示稍後再試。"""
        import requests

        order = self.order()
        with patch("payments.ecpay.requests.post", side_effect=requests.ConnectionError()):
            response = self.page(order)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["query_error"], "network_error")

    def test_the_account_page_lists_recent_orders(self):
        """會員中心列出最近的付款訂單，點得進訂單頁。"""
        order = self.order(last_queried_at=timezone.now())
        self.client.force_login(self.user)
        response = self.client.get(reverse("accounts:account"))
        self.assertContains(response, reverse("payments:order", args=[order.merchant_trade_no]))


@override_settings(**ECPAY_SETTINGS)
class PaymentInfoTests(PaymentTestCase):
    """ATM／超商代碼的取號結果：記下繳費資訊，付款還沒發生、也不入帳。"""

    def test_atm_account_numbers_are_saved_and_shown(self):
        """ATM 取號成功（RtnCode 2）：保存銀行代碼、虛擬帳號與期限，訂單頁顯示出來。"""
        order = self.order(last_queried_at=timezone.now())
        fields = signed({
            "MerchantID": MERCHANT,
            "MerchantTradeNo": order.merchant_trade_no,
            "StoreID": "",
            "RtnCode": "2",
            "RtnMsg": "Get VirtualAccount Succeeded",
            "TradeNo": "2609261619401234",
            "TradeAmt": "120",
            "PaymentType": "ATM_TAISHIN",
            "TradeDate": "2026/09/26 16:19:40",
            "BankCode": "812",
            "vAccount": "9103522850",
            "ExpireDate": "2026/09/29",
            "CustomField1": "", "CustomField2": "", "CustomField3": "", "CustomField4": "",
        })

        response = Client(enforce_csrf_checks=True).post(reverse("payments:ecpay_payment_info"), fields)

        self.assertEqual(response.content, b"1|OK")
        order.refresh_from_db()
        self.assertEqual(order.payment_info["vAccount"], "9103522850")
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 0)
        self.client.force_login(self.user)
        page = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
        self.assertContains(page, "9103522850")

    def test_forged_payment_info_is_rejected(self):
        """取號通知一樣要驗章。"""
        order = self.order()
        fields = {"MerchantID": MERCHANT, "MerchantTradeNo": order.merchant_trade_no, "RtnCode": "2", "CheckMacValue": "0" * 64}
        response = self.client.post(reverse("payments:ecpay_payment_info"), fields)
        self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.payment_info, {})


@override_settings(**ECPAY_SETTINGS)
class ReconcileCommandTests(PaymentTestCase):
    """排程對帳指令：補查通知沒送到的單。"""

    def test_pending_orders_are_queried_and_paid_ones_credited(self):
        """兩張等待付款的單：付了的入帳、沒付的不動；逐筆之間會間隔。"""
        from django.core.management import call_command

        paid = self.order()
        unpaid = self.order(self.pack())
        bodies = {
            paid.merchant_trade_no: query_body(paid, "1"),
            unpaid.merchant_trade_no: query_body(unpaid, "0"),
        }

        def respond(url, data, timeout, *, allow_redirects):
            self.assertIs(allow_redirects, False)
            """依查詢的訂單回對應的結果。"""
            return http_response(bodies[data["MerchantTradeNo"]])

        with patch("payments.ecpay.requests.post", side_effect=respond), patch(
            "payments.management.commands.reconcile_payment_orders.time.sleep"
        ) as sleep, patch("payments.services.QUERY_GLOBAL_INTERVAL_SECONDS", 0):
            output = Mock()
            call_command("reconcile_payment_orders", stdout=output, stderr=Mock())

        paid.refresh_from_db()
        unpaid.refresh_from_db()
        self.assertEqual(paid.status, PaymentOrder.Status.PAID)
        self.assertEqual(unpaid.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 500)
        self.assertEqual(sleep.call_count, 1)
        self.assertIn(
            f"{paid.merchant_trade_no}：已付款，入帳 500 credits。",
            [call.args[0].strip() for call in output.write.call_args_list],
        )

    def test_a_provider_pause_does_not_make_the_command_wait_between_orders(self):
        """綠界限流的暫停期內一張都不會查，就不必逐筆空等。"""
        from django.core.management import call_command

        self.order()
        self.order(self.pack())
        caches["payments"].set(QUERY_BLOCKED_KEY, timezone.now().timestamp() + 600, 600)
        with patch("payments.ecpay.requests.post") as post, patch(
            "payments.management.commands.reconcile_payment_orders.time.sleep"
        ) as sleep:
            call_command("reconcile_payment_orders", stdout=Mock(), stderr=Mock())
        post.assert_not_called()
        sleep.assert_not_called()

    def test_a_paid_legacy_topup_found_by_the_command_is_held_for_review_not_reported_as_credited(self):
        """補查到舊制儲值單已付款：轉待人工處理，指令不會宣稱入帳，會員餘額不變。"""
        from django.core.management import call_command

        legacy = self.legacy_topup()
        output = StringIO()
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(legacy, "1"))), patch(
            "payments.management.commands.reconcile_payment_orders.time.sleep"
        ), self.assertLogs("payments.services", "WARNING"):
            call_command("reconcile_payment_orders", stdout=output, stderr=StringIO())

        legacy.refresh_from_db()
        self.assertEqual(
            (legacy.status, legacy.failure_code), (PaymentOrder.Status.NEEDS_REVIEW, "coin_topup_retired"),
        )
        self.assertNotIn("已付款，入帳", output.getvalue())
        self.assertIn("入帳 0、未變 1、失敗 0", output.getvalue())
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())


@override_settings(**ECPAY_SETTINGS)
class ReconcileSelectionTests(PaymentTestCase):
    """排程對帳挑單：最久沒查的優先，10 分鐘內查過的跳過，舊單不會永遠佔住名額。"""

    def test_recently_queried_orders_are_skipped_and_never_queried_come_first(self):
        """剛查過的舊單這一輪跳過；沒查過的新單照查。"""
        from django.core.management import call_command

        now = timezone.now()
        stale = self.order(created_at=now - timedelta(hours=5), last_queried_at=now - timedelta(minutes=3))
        fresh = self.order(self.pack())
        queried = []

        def respond(url, data, timeout, *, allow_redirects):
            self.assertIs(allow_redirects, False)
            """記下查了哪一張，一律回未付款。"""
            queried.append(data["MerchantTradeNo"])
            order = PaymentOrder.objects.get(merchant_trade_no=data["MerchantTradeNo"])
            return http_response(query_body(order, "0"))

        with patch("payments.ecpay.requests.post", side_effect=respond), patch(
            "payments.management.commands.reconcile_payment_orders.time.sleep"
        ):
            call_command("reconcile_payment_orders", "--limit", "5", stdout=Mock(), stderr=Mock())
        self.assertEqual(queried, [fresh.merchant_trade_no])
        self.assertNotIn(stale.merchant_trade_no, queried)


@override_settings(**ECPAY_SETTINGS)
class PaymentAdminTests(PaymentTestCase):
    """後台：訂單唯讀；查詢動作要有修改權限；有訂單的禮包不能刪。"""

    def setUp(self):
        """一位超級管理員與一位只有檢視權限的 staff。"""
        super().setUp()
        self.admin = User.objects.create_superuser(birth_date="1990-01-01", username="boss", password="x")
        self.viewer = User.objects.create_user(birth_date="1990-01-01", username="viewer", is_staff=True)
        self.viewer.user_permissions.add(Permission.objects.get(codename="view_paymentorder"))

    def request_as(self, user):
        """模擬一個後台請求。"""
        request = RequestFactory().get("/admin/")
        request.user = user
        return request

    def test_orders_are_read_only(self):
        """不能新增、修改或刪除訂單；清單頁照常顯示。"""
        model_admin = django_admin.site._registry[PaymentOrder]
        request = self.request_as(self.admin)
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        order = self.order(last_queried_at=timezone.now())
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:payments_paymentorder_changelist"))
        self.assertContains(response, order.merchant_trade_no)
        with self.assertRaises(TypeError):
            order.delete()

    def test_only_staff_who_may_change_orders_can_query_ecpay(self):
        """查詢可能觸發入帳：只有檢視權限的 staff 看不到這個動作。"""
        model_admin = django_admin.site._registry[PaymentOrder]
        self.assertIn("query_ecpay", model_admin.get_actions(self.request_as(self.admin)))
        self.assertNotIn("query_ecpay", model_admin.get_actions(self.request_as(self.viewer)))

    def test_the_query_action_reconciles_selected_orders(self):
        """勾選訂單執行「向綠界查詢付款狀態」：已付款的入帳。"""
        order = self.order()
        self.client.force_login(self.admin)
        with patch("payments.ecpay.requests.post", return_value=http_response(query_body(order))):
            self.client.post(
                reverse("admin:payments_paymentorder_changelist"),
                {"action": "query_ecpay", "_selected_action": [order.pk]},
            )
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(self.credits(), 500)

    def test_the_query_action_paces_itself_and_caps_the_batch(self):
        """一次勾很多張：逐筆之間等滿全站間隔，最多查 10 筆，其餘提示改用指令。"""
        orders = [self.order(self.pack()) for _ in range(12)]
        bodies = {order.merchant_trade_no: query_body(order, "0") for order in orders}
        self.client.force_login(self.admin)
        with patch(
            "payments.ecpay.requests.post",
            side_effect=lambda url, data, timeout, *, allow_redirects: http_response(bodies[data["MerchantTradeNo"]]),
        ) as post, patch(
            "payments.admin.time.sleep", side_effect=lambda _: caches["payments"].delete(QUERY_GLOBAL_KEY)
        ) as sleep:
            response = self.client.post(
                reverse("admin:payments_paymentorder_changelist"),
                {"action": "query_ecpay", "_selected_action": [o.pk for o in orders]},
                follow=True,
            )
        self.assertEqual(post.call_count, 10)
        self.assertEqual(sleep.call_count, 9)
        self.assertContains(response, "reconcile_payment_orders")

    def test_the_query_action_does_not_wait_while_the_provider_pause_lasts(self):
        """限流暫停期內全部略過：後台請求立刻回覆，不為了不會送出的查詢等待。"""
        orders = [self.order(self.pack()) for _ in range(3)]
        caches["payments"].set(QUERY_BLOCKED_KEY, timezone.now().timestamp() + 600, 600)
        self.client.force_login(self.admin)
        with patch("payments.ecpay.requests.post") as post, patch("payments.admin.time.sleep") as sleep:
            response = self.client.post(
                reverse("admin:payments_paymentorder_changelist"),
                {"action": "query_ecpay", "_selected_action": [order.pk for order in orders]},
                follow=True,
            )
        post.assert_not_called()
        sleep.assert_not_called()
        self.assertContains(response, "略過 3 筆")

    def test_packs_with_orders_cannot_be_deleted(self):
        """有人下過單的禮包不能刪：那張單可能還在等付款通知。"""
        pack = self.pack()
        self.order(pack)
        pack_admin = django_admin.site._registry[SupportPack]
        self.assertFalse(pack_admin.has_delete_permission(self.request_as(self.admin), pack))


class ServiceRuleTests(PaymentTestCase):
    """服務層的邊界：不經過 HTTP 也要守住。"""

    def test_results_for_a_different_order_are_refused(self):
        """付款結果要跟訂單對得上，拿別張單的結果來套用直接拒絕。"""
        order = self.order()
        other = self.order(self.pack())
        with self.assertRaises(ValueError):
            apply_payment_result(order, notice(other), config=CONFIG)

    def test_create_order_snapshots_the_pack_and_changes_no_balance(self):
        """開單只記下禮包當下的名稱、credits 與售價；不動餘額、不佔購買資格、不留流水。"""
        pack = self.pack(name="快照禮包", credits=800, price_twd=350)
        moment = timezone.now() - timedelta(minutes=5)

        order = create_order(user=self.user, support_pack=pack, config=CONFIG, at=moment)

        self.assertEqual(
            (order.kind, order.status, order.support_pack_id, order.support_pack_name, order.credits, order.amount_twd),
            (PaymentOrder.Kind.SUPPORT_PACK, PaymentOrder.Status.PENDING, pack.pk, "快照禮包", 800, 350),
        )
        self.assertEqual(
            (order.environment, order.merchant_id, order.created_at, order.return_task),
            ("stage", MERCHANT, moment, ""),
        )
        self.assertIsNone(order.purchase_id)
        self.assertRegex(order.merchant_trade_no, r"^TX\d{12}[A-Z2-9]{6}$")
        again = create_order(user=self.user, support_pack=str(pack.pk), config=CONFIG)
        self.assertNotEqual(again.merchant_trade_no, order.merchant_trade_no)
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())

    def test_create_order_rechecks_eligibility_before_opening_an_order(self):
        """沒登入、找不到、停用、尚未開賣、已結束、限購已買、冷卻中：一律不開單。"""
        now = timezone.now()
        once = self.pack(purchase_interval_days=0)
        cooling = self.pack(purchase_interval_days=30)
        settled = []
        for pack in (once, cooling):
            paid = self.order(pack)
            apply_payment_result(paid, notice(paid), config=CONFIG)
            settled.append(paid.pk)
        cases = (
            ("authentication_required", AnonymousUser(), self.pack()),
            ("not_found", self.user, 987654),
            ("not_found", self.user, "abc"),
            ("inactive", self.user, self.pack(is_active=False)),
            ("not_started", self.user, self.pack(available_from=now + timedelta(days=1))),
            ("ended", self.user, self.pack(available_until=now - timedelta(minutes=1))),
            ("already_purchased", self.user, once),
            ("purchase_cooldown", self.user, cooling),
        )
        for code, user, pack in cases:
            with self.subTest(code=code, pack=str(pack)):
                with self.assertRaises(SupportPackPurchaseError) as caught:
                    create_order(user=user, support_pack=pack, config=CONFIG)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(str(caught.exception), site_text(f"plans.error_{code}"))
                if code == "purchase_cooldown":
                    self.assertGreater(caught.exception.next_eligible_at, now)
        self.assertEqual(sorted(PaymentOrder.objects.values_list("pk", flat=True)), sorted(settled))

    def test_free_packs_cannot_become_ecpay_orders(self):
        """0 元送不進綠界：服務層直接拒絕開單，免費禮包只能直接領取。"""
        pack = self.pack(price_twd=0)
        with self.assertRaises(SupportPackPurchaseError) as caught:
            create_order(user=self.user, support_pack=pack, config=CONFIG)
        self.assertEqual(caught.exception.code, "free_pack")
        self.assertFalse(PaymentOrder.objects.exists())
        self.assertFalse(SupportPackPurchaseState.objects.exists())

    def test_database_ties_each_order_kind_to_its_payload(self):
        """資料庫守住訂單類型：禮包單一定帶禮包、付款入帳要連到購買紀錄；
        舊制儲值單不能帶禮包、credits 或購買紀錄，但可以只留已付款的事實。"""
        order = self.order()
        legacy = self.legacy_topup()
        claimed = purchase_support_pack(
            user=self.user, support_pack=self.pack(price_twd=0, credits=10, purchase_interval_days=0),
        )
        for target, changes in (
            (order, {"support_pack": None}),
            (order, {"kind": PaymentOrder.Kind.COIN_TOPUP}),
            (order, {"status": PaymentOrder.Status.PAID}),
            (order, {"amount_twd": 0}),
            (legacy, {"kind": PaymentOrder.Kind.SUPPORT_PACK}),
            (legacy, {"support_pack": order.support_pack}),
            (legacy, {"credits": 1}),
            (legacy, {"purchase": claimed}),
        ):
            with self.subTest(kind=target.kind, changes=changes):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    PaymentOrder.objects.filter(pk=target.pk).update(**changes)

        PaymentOrder.objects.filter(pk=legacy.pk).update(status=PaymentOrder.Status.PAID)
        apply_payment_result(order, notice(order), config=CONFIG)
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertIsNotNone(order.purchase_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentOrder.objects.filter(pk=order.pk).update(purchase=None)

    def test_orders_from_another_merchant_are_not_queried_with_the_wrong_keys(self):
        """換過特店之後，舊特店的單不拿新金鑰去查。"""
        order = self.order(merchant_id="2000132")
        with patch("payments.ecpay.requests.post") as post:
            self.assertIsNone(reconcile_order(order, config=CONFIG, force=True))
        post.assert_not_called()


class SettingsGuardTests(TestCase):
    """正式環境的設定防呆：沒講清楚就拒絕啟動，不會默默接到測試環境。"""

    def load_settings(self, **env):
        """在乾淨的子行程裡載入設定，回傳 (exit code, stderr)。"""
        import os

        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("TEXERE_", "DJANGO_"))
        }
        environment.update({"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "x" * 60, **env})
        result = subprocess.run(
            # 本機 .env 不得改變測試指定的金流環境與金鑰。
            [sys.executable, "-c", (
                "from unittest.mock import patch\n"
                "with patch('core.env.load_env_file'):\n"
                "    import config.settings as s\n"
                "print(s.ECPAY_ENABLED, s.ECPAY_ENVIRONMENT)"
            )],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result.returncode, result.stdout.strip(), result.stderr

    def test_production_defaults_to_ecpay_disabled(self):
        """正式環境什麼都沒設：綠界關閉，照樣啟動。"""
        code, out, _ = self.load_settings()
        self.assertEqual((code, out), (0, "False"))

    def test_enabling_ecpay_in_production_requires_an_explicit_environment(self):
        """正式環境打開綠界卻沒指定 stage／production：拒絕啟動。"""
        code, _, err = self.load_settings(TEXERE_ECPAY_ENABLED="1")
        self.assertNotEqual(code, 0)
        self.assertIn("TEXERE_ECPAY_ENV", err)

    def test_production_mode_requires_real_credentials(self):
        """production 沒有預設金鑰，也不接受綠界公開的測試金鑰。"""
        code, _, err = self.load_settings(TEXERE_ECPAY_ENABLED="1", TEXERE_ECPAY_ENV="production")
        self.assertNotEqual(code, 0)
        self.assertIn("TEXERE_ECPAY_MERCHANT_ID", err)
        code, _, err = self.load_settings(
            TEXERE_ECPAY_ENABLED="1",
            TEXERE_ECPAY_ENV="production",
            TEXERE_ECPAY_MERCHANT_ID=MERCHANT,
            TEXERE_ECPAY_HASH_KEY=KEY,
            TEXERE_ECPAY_HASH_IV=IV,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("測試", err)
        code, _, err = self.load_settings(
            TEXERE_ECPAY_ENABLED="1",
            TEXERE_ECPAY_ENV="production",
            TEXERE_ECPAY_MERCHANT_ID="2000132",
            TEXERE_ECPAY_HASH_KEY="5294y06JbISpM5x9",
            TEXERE_ECPAY_HASH_IV="v77hoKGq4kWxNNIS",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("測試", err)

    def test_stage_can_be_chosen_explicitly_in_production(self):
        """部署到測試站（DEBUG=0）時可以明確選 stage，用官方測試特店。"""
        code, out, _ = self.load_settings(TEXERE_ECPAY_ENABLED="1", TEXERE_ECPAY_ENV="stage")
        self.assertEqual((code, out), (0, "True stage"))
