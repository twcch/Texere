"""金流停用時的回呼：沒有金鑰就沒有可信的簽章，任何通知都不能入帳。"""
from django.test import override_settings
from django.urls import reverse

from accounts.models import CreditTransaction, SupportPackPurchase

from . import ecpay
from .models import PaymentOrder
from .services import create_order
from .tests import CONFIG, ECPAY_SETTINGS, PaymentTestCase, notice, signed


@override_settings(**ECPAY_SETTINGS)
class DisabledEcpayCallbackTests(PaymentTestCase):
    def setUp(self):
        super().setUp()
        self.order = create_order(user=self.user, support_pack=self.pack(), config=CONFIG)

    def forged(self):
        """用空金鑰簽出來的通知：金流停用時 settings 裡的金鑰就是空字串。"""
        fields = notice(self.order)
        fields.pop("CheckMacValue")
        fields["MerchantID"] = ""
        return signed(fields, key="", iv="")

    def assert_untouched(self):
        """訂單還在等待付款，會員沒有拿到 credits，也沒有購買紀錄或流水。"""
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, PaymentOrder.Status.PENDING)
        self.assertEqual(self.credits(), 0)
        self.assertFalse(SupportPackPurchase.objects.exists())
        self.assertFalse(CreditTransaction.objects.exists())

    @override_settings(ECPAY_ENABLED=False, ECPAY_MERCHANT_ID="", ECPAY_HASH_KEY="", ECPAY_HASH_IV="")
    def test_callbacks_are_rejected_when_the_gateway_is_disabled(self):
        fields = self.forged()
        response = self.client.post(reverse("payments:ecpay_notification"), fields)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.content, b"0|ecpay_disabled")
        response = self.client.post(reverse("payments:ecpay_payment_info"), fields)
        self.assertEqual(response.status_code, 400)
        response = self.client.post(reverse("payments:ecpay_result"), fields)
        self.assertEqual(response.status_code, 303)
        self.assert_untouched()

    def test_empty_keys_never_verify_even_if_the_gateway_flag_is_on(self):
        fields = self.forged()
        self.assertFalse(ecpay.verify_check_mac_value(fields, "", ""))
        self.assertFalse(ecpay.verify_check_mac_value(fields, "", CONFIG.hash_iv))
        response = self.client.post(reverse("payments:ecpay_notification"), fields)
        self.assertEqual(response.status_code, 400)
        self.assert_untouched()
