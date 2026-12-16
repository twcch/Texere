"""前台文案可在執行期修改；修改文字不能改變驗證、計費或模型輸入。"""

from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from books import services as writing
from books.application.character_notes import _append_character_ai_note
from books.application.fill_targets import ChapterPromptFill
from books.duplication import duplicate_book
from books.models import Book, Chapter
from chat.models import Conversation
from chat.serializers import conversation_json
from core.models import SiteConfiguration, SiteText
from payments import ecpay
from payments.models import PaymentOrder
from payments.services import _grant, checkout_form, create_order

from .forms import InkAuthenticationForm, InkPasswordChangeForm, ProfileForm, RegisterForm
from .models import SupportPack, User
from .services import SupportPackPurchaseError, purchase_error, purchase_support_pack


class PublicCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="copy-reader", email="reader@example.com", birth_date="1990-01-01")

    def text(self, key, value):
        SiteText.objects.update_or_create(key=key, defaults={"text": value})

    def test_required_and_length_errors_keep_codes_and_parameters(self):
        self.text("account.pen_name", "署名")
        self.text("form.required", "請填 {field}")
        self.text("form.max_length", "{field} 最多 {limit_value} 字，目前 {show_value} 字；100% 保留")
        form = ProfileForm({"email": "", "pen_name": "名" * 51}, instance=self.user)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["email"], ["請填 Email"])
        self.assertEqual(form.errors["pen_name"], ["署名 最多 50 字，目前 51 字；100% 保留"])
        error = form.errors.as_data()["pen_name"][0]
        self.assertEqual(error.code, "max_length")
        self.assertEqual(error.params["limit_value"], 50)
        self.assertEqual(error.params["show_value"], 51)

    def test_registration_duplicate_and_invalid_username_are_still_rejected(self):
        self.text("auth.username_taken", "這個帳號已使用")
        self.text("auth.username_invalid", "帳號格式需要調整")
        self.text("auth.email_taken", "這個信箱已使用")
        base = {
            "password1": "Far-Away-Password-483!", "password2": "Far-Away-Password-483!",
            "birth_date": "1990-01-01",
        }
        form = RegisterForm({**base, "username": self.user.username, "email": self.user.email})
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["username"], ["這個帳號已使用"])
        self.assertEqual(form.errors.as_data()["username"][0].code, "unique")
        self.assertEqual(form.errors["email"], ["這個信箱已使用"])
        invalid = RegisterForm({**base, "username": "invalid space", "email": "new@example.com"})
        self.assertFalse(invalid.is_valid())
        self.assertEqual(invalid.errors["username"], ["帳號格式需要調整"])

    def test_login_error_reads_latest_copy_without_changing_authentication(self):
        self.text("auth.login_error", "請檢查登入資料")
        form = InkAuthenticationForm(data={"username": self.user.username, "password": "wrong"})
        self.assertFalse(form.is_valid())
        self.assertEqual(form.non_field_errors(), ["請檢查登入資料"])
        self.assertEqual(form.non_field_errors().as_data()[0].code, "invalid_login")
        self.text("auth.login_error", "登入失敗，請重試")
        second = InkAuthenticationForm(data={"username": self.user.username, "password": "wrong"})
        self.assertEqual(second.non_field_errors(), ["登入失敗，請重試"])

    @override_settings(AUTH_PASSWORD_VALIDATORS=[{
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    }])
    def test_password_rules_use_configured_minimum_and_escape_editable_help(self):
        self.user.set_password("old-password")
        self.user.save()
        self.text("auth.password_help_length", "至少 {min_length} 字 <script>unsafe</script>")
        self.text("auth.password_too_short", "請提供 {min_length} 個字")
        form = InkPasswordChangeForm(self.user, {
            "old_password": "old-password", "new_password1": "tiny", "new_password2": "tiny",
        })
        self.assertIn("至少 12 字 &lt;script&gt;unsafe&lt;/script&gt;", form.fields["new_password1"].help_text)
        self.assertNotIn("<script>", form.fields["new_password1"].help_text)
        self.assertFalse(form.is_valid())
        error = form.errors.as_data()["new_password2"][0]
        self.assertEqual(list(error), ["請提供 12 個字"])
        self.assertEqual(error.code, "password_too_short")
        self.assertEqual(error.params, {"min_length": 12})

    def test_unknown_validator_errors_keep_their_original_message(self):
        form = ProfileForm({"email": "new@example.com", "pen_name": ""}, instance=self.user)
        self.assertTrue(form.is_valid())
        form.add_error("email", ValidationError("Custom %(value)s", code="custom_rule", params={"value": "rule"}))
        self.assertEqual(form.errors["email"], ["Custom rule"])
        self.assertEqual(form.errors.as_data()["email"][0].code, "custom_rule")

    def test_invitation_placeholder_is_runtime_copy(self):
        config = SiteConfiguration.get()
        config.registration_mode = SiteConfiguration.RegistrationMode.INVITE
        config.save()
        self.text("auth.invite_placeholder", "填入邀請序號")
        form = RegisterForm()
        self.assertTrue(form.fields["invite_code"].required)
        self.assertEqual(form.fields["invite_code"].widget.attrs["placeholder"], "填入邀請序號")

    def test_pack_copy_changes_display_without_changing_availability(self):
        now = timezone.now()
        pack = SupportPack(price_twd=1200, purchase_interval_days=7, available_from=now + timedelta(days=1))
        self.text("common.amount_twd", "新台幣 {n} 元")
        self.text("plans.price_free", "不收費")
        self.text("plans.period_days", "每隔 {n} 天可購買")
        self.text("plans.sale_not_started", "將於 {at} 上架")
        self.assertEqual(pack.price_display, "新台幣 1,200 元")
        self.assertEqual(SupportPack(price_twd=0).price_display, "不收費")
        self.assertEqual(pack.period_label, "每隔 7 天可購買")
        self.assertTrue(pack.availability_label(now).startswith("將於 "))
        self.assertEqual(pack.availability_code(now), "not_started")
        self.assertFalse(pack.is_available_at(now))

    def test_purchase_errors_keep_codes_and_transaction_copy_is_a_snapshot(self):
        self.text("plans.error_inactive", "禮包已關閉")
        error = purchase_error({"code": "inactive"})
        self.assertEqual(str(error), "禮包已關閉")
        self.assertEqual(error.code, "inactive")
        pack = SupportPack.objects.create(name="旅行禮包", credits=100, price_twd=0, purchase_interval_days=0)
        self.text("tx.plan_change", "領取 {plan}")
        purchase = purchase_support_pack(user=self.user, support_pack=pack)
        self.assertEqual(purchase.transaction.action, "領取 旅行禮包")
        self.text("tx.plan_change", "全新說明 {plan}")
        purchase.transaction.refresh_from_db()
        self.assertEqual(purchase.transaction.action, "領取 旅行禮包")
        with self.assertRaises(SupportPackPurchaseError) as caught:
            purchase_support_pack(user=self.user, support_pack=pack)
        self.assertEqual(caught.exception.code, "already_purchased")
        self.text("plans.error_payment_required", "請先完成付款")
        paid = SupportPack.objects.create(name="付費禮包", credits=100, price_twd=50)
        with self.assertRaises(SupportPackPurchaseError) as caught:
            purchase_support_pack(user=self.user, support_pack=paid)
        self.assertEqual((caught.exception.code, str(caught.exception)), ("payment_required", "請先完成付款"))

    def test_payment_copy_preserves_signed_fields_and_a_single_credit_grant(self):
        config = ecpay.EcpayConfig(
            environment="stage", merchant_id="3002607", hash_key="test-key", hash_iv="test-iv",
            choose_payment="Credit", accept_simulated_payments=True,
        )
        pack = SupportPack.objects.create(name="旅費禮包", credits=300, price_twd=120)
        order = create_order(user=self.user, support_pack=pack, config=config)
        self.text("payment.status_pending", "待結帳")
        self.text("payment.item_name", "{site_name} 商品 {pack}")
        self.text("payment.trade_desc", "{site_name} 商店")
        self.text("tx.payment_purchase", "{pack} 入帳，單號 {order}")
        self.assertEqual(order.get_status_display(), "待結帳")
        self.assertEqual(order.status, PaymentOrder.Status.PENDING)
        form = checkout_form(order, config, site_name="綴章", urls={
            "return_url": "https://example.test/return", "order_result_url": "https://example.test/result",
        })
        fields = form["fields"]
        self.assertEqual(fields["ItemName"], "綴章 商品 旅費禮包")
        self.assertEqual(fields["TradeDesc"], "綴章 商店")
        self.assertEqual(fields["TotalAmount"], "120")
        self.assertEqual(fields["CheckMacValue"], ecpay.check_mac_value(fields, config.hash_key, config.hash_iv))
        _grant(order, {}, timezone.now())
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(order.purchase.transaction.action, f"旅費禮包 入帳，單號 {order.merchant_trade_no}")
        self.text("tx.payment_purchase", "改過的說明 {pack} {order}")
        order.purchase.transaction.refresh_from_db()
        self.assertEqual(order.purchase.transaction.action, f"旅費禮包 入帳，單號 {order.merchant_trade_no}")
        self.assertEqual(self.user.transactions.count(), 1)
        self.assertEqual(self.user.support_pack_purchases.count(), 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 300)

    def test_visible_chapter_number_does_not_change_llm_or_note_identifiers(self):
        book = Book.objects.create(owner=self.user, title="旅程")
        chapter = Chapter.objects.create(book=book, order=1, title="啟程")
        original = writing.generation_messages(book, chapter, 1000)
        self.text("book.chapter_number", "Chapter {number}")
        self.assertEqual(chapter.display_no, "Chapter 1")
        self.assertEqual(chapter.prompt_no, "第一章")
        self.assertEqual(writing.generation_messages(book, chapter, 1000), original)
        fill = ChapterPromptFill(chapter).messages({"labels": [], "values": [], "supplement": "", "instruction": ""})
        self.assertIn("第一章", fill[1]["content"])
        self.assertNotIn("Chapter 1", fill[1]["content"])
        notes, added = _append_character_ai_note("", chapter, "已出發")
        self.assertEqual(notes, "【第一章〈啟程〉】\n已出發")
        self.assertEqual(_append_character_ai_note(notes, chapter, "已出發"), (notes, ""))

    def test_duplicate_title_handles_missing_ordinal_and_overlong_editable_suffix(self):
        book = Book.objects.create(owner=self.user, title="原書")
        self.text("book.copy_suffix", "副本" * 100)
        self.text("book.copy_numbered_suffix", "副本" * 100)
        copies = [duplicate_book(book) for _ in range(3)]
        self.assertEqual(len({copy.title for copy in copies}), 3)
        limit = Book._meta.get_field("title").max_length
        self.assertTrue(all(len(copy.title) <= limit for copy in copies))

    def test_conversation_default_title_changes_without_overwriting_user_title(self):
        self.text("chat.untitled", "尚未命名的對話")
        conversation = Conversation.objects.create(owner=self.user)
        self.assertEqual(conversation_json(conversation)["title"], "尚未命名的對話")
        conversation.title = "作者命名"
        conversation.save()
        self.text("chat.untitled", "新討論")
        self.assertEqual(conversation_json(conversation)["title"], "作者命名")
