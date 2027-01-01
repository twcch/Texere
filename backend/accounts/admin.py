"""會員與計費的後台。

分兩類：**可編輯的商品目錄**（贊助禮包、邀請碼）與**唯讀的帳務事實**
（購買紀錄、點數流水、邀請碼使用紀錄）。後者一律繼承 ReadOnlyLedgerAdmin——
能改的帳不叫帳。

會員本身介於兩者之間：資料可以改，但 credits 與基礎 credit 發放欄位唯讀
（要調整請走服務層留下流水），刪除也整個關掉（刪會員會連鎖帶走作品與帳務，
營運上請改用「停用」）。
"""
from django.contrib import admin
from django.contrib.admin.widgets import AdminTextareaWidget
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Max, OuterRef, Subquery, TextField
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import urlencode
from django.utils.timezone import localtime

from audit.models import ActivityLog
from books.models import Book
from core.admin_mixins import ReadOnlyAdmin, SaveChangedFieldsMixin

from . import support_admin  # noqa: F401
from .forms import InkAdminPasswordChangeForm
from .lifecycle import anonymize_user
from .models import (
    CreditReservation,
    CreditTransaction,
    InviteCode,
    InviteRedemption,
    SupportPack,
    SupportPackPurchase,
    User,
)


class ReadOnlyLedgerAdmin(ReadOnlyAdmin):
    """帳務事實只能查閱，不能從 Admin 新增、竄改或刪除。"""

    list_per_page = 50


# 只有 superuser 才能授予或收回的欄位：一般 staff 就算有「會員」的修改權限也不能碰，
# 否則任何一個有權編輯會員的人都能把自己升成 superuser。
PRIVILEGE_FIELDS = ("is_staff", "is_superuser", "groups", "user_permissions")


def _count_of(model, member_field):
    """會員在某張表裡有幾筆，用子查詢各自計數。

    COUNT(*) 只讀索引就能算；改成數 pk 要逐列回表，活動紀錄一多就慢好幾倍。
    """
    rows = model.objects.filter(**{member_field: OuterRef("pk")}).order_by().values(member_field)
    return Coalesce(Subquery(rows.annotate(total=Count("*")).values("total")), 0)


@admin.register(User)
class InkUserAdmin(SaveChangedFieldsMixin, UserAdmin):
    """會員：可查可改，但 credits 與帳號刪除鎖住。

    清單保留餘額、作品數與最近活動；購買次數與註冊贈額在詳情頁查閱。
    權限相關欄位只有 superuser 能改；一般 staff 也不能編輯 superuser 或其他 staff
    （含重設密碼），避免用「改別人密碼」的方式接管更高權限的帳號。
    """

    change_password_form = InkAdminPasswordChangeForm
    linked_fields = {"email": ("email_verified_at",)}

    list_display = (
        "username",
        "pen_name",
        "email",
        "credits",
        "book_count",
        "activity_link",
        "last_activity_at",
        "is_active",
    )
    list_filter = ("is_staff", "is_superuser", "is_active", "date_joined", "last_login")
    search_fields = ("username", "pen_name", "email")
    search_help_text = "搜尋會員帳號、筆名或電子郵件；可用右側篩選停用與管理員帳號。"
    list_per_page = 30
    ordering = ("-date_joined",)
    date_hierarchy = "date_joined"
    save_on_top = True
    actions = ("anonymize_and_deactivate",)
    readonly_fields = UserAdmin.readonly_fields + (
        "credits",
        "registration_credits_granted_at",
        "registration_credits_granted_amount",
        "book_count",
        "support_pack_purchase_count",
        "activity_link",
        "last_activity_at",
    )
    fieldsets = (
        ("帳號識別", {"fields": ("username", "password", "pen_name", "email", "birth_date", "first_name", "last_name")}),
        ("帳號狀態", {"fields": ("is_active", "is_staff", "is_superuser")}),
        ("點數與註冊贈額", {
            "fields": (
                "credits",
                "registration_credits_granted_at",
                "registration_credits_granted_amount",
            ),
            "description": (
                "點數與一次性註冊贈額由帳務流程維護，後台僅供查閱，避免直接修改造成流水不一致。"
                "既有 credits 不會自動到期或歸零。"
            ),
        }),
        ("使用概況", {"fields": ("book_count", "support_pack_purchase_count", "activity_link", "last_activity_at")}),
        ("權限設定", {"fields": ("groups", "user_permissions"), "classes": ("collapse",)}),
        ("登入與註冊時間", {"fields": ("last_login", "date_joined"), "classes": ("collapse",)}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("綴章資料", {"fields": ("pen_name", "email", "birth_date")}),
    )

    @admin.action(description="匿名化並停用所選會員（個資刪除請求；帳本保留）", permissions=["change"])
    def anonymize_and_deactivate(self, request, queryset):
        """只有 superuser 能做；staff／superuser 目標一律略過，帳本與內容列保留，身分欄位抹掉。"""
        if not request.user.is_superuser:
            raise PermissionDenied
        done = skipped = 0
        with transaction.atomic():
            for user in queryset:
                if anonymize_user(request, request.user, user):
                    user.refresh_from_db()
                    self.log_change(request, user, "匿名化並停用會員；credit 與購買紀錄保留。")
                    done += 1
                else:
                    skipped += 1
        self.message_user(request, f"已匿名化並停用 {done} 位會員；略過 {skipped} 位 staff／superuser。")

    def get_readonly_fields(self, request, obj=None):
        """非 superuser 看得到權限欄位，但改不了。"""
        fields = tuple(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            fields += PRIVILEGE_FIELDS
        return fields

    def has_view_permission(self, request, obj=None):
        """一般 staff 連 superuser 的帳號頁都不用看：那裡沒有他們需要處理的東西。"""
        allowed = super().has_view_permission(request, obj)
        if allowed and obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False
        return allowed

    def has_change_permission(self, request, obj=None):
        """一般 staff 不能改 superuser，也不能改自己以外的 staff（含密碼重設頁）。"""
        allowed = super().has_change_permission(request, obj)
        if not allowed or obj is None or request.user.is_superuser:
            return allowed
        if obj.is_superuser or (obj.is_staff and obj.pk != request.user.pk):
            return False
        return True

    def get_queryset(self, request):
        """清單頁要的四個統計一次 annotate 完，避免每一列各查一次。

        各用一個子查詢，不能把三張表一起 JOIN：列數會相乘（作品 × 購買 × 活動紀錄），
        活躍的作者一多，光是開清單就要好幾秒。
        """
        latest = ActivityLog.objects.filter(actor=OuterRef("pk")).order_by().values("actor")
        return super().get_queryset(request).annotate(
            _book_count=_count_of(Book, "owner"),
            _support_pack_purchase_count=_count_of(SupportPackPurchase, "user"),
            _activity_count=_count_of(ActivityLog, "actor"),
            _last_activity_at=Subquery(latest.annotate(latest=Max("created_at")).values("latest")),
        )

    @admin.display(description="作品數", ordering="_book_count")
    def book_count(self, obj):
        """這個會員有幾本作品。"""
        return obj._book_count

    @admin.display(description="禮包購買次數", ordering="_support_pack_purchase_count")
    def support_pack_purchase_count(self, obj):
        """買過幾次贊助禮包。"""
        return obj._support_pack_purchase_count

    @admin.display(description="活動紀錄", ordering="_activity_count")
    def activity_link(self, obj):
        """筆數本身就是連結，一點就跳到已經篩好這個帳號的活動紀錄。"""
        url = reverse("admin:audit_activitylog_changelist")
        query = urlencode({"q": obj.username})
        return format_html('<a href="{}?{}">{} 筆</a>', url, query, obj._activity_count)

    @admin.display(description="最近活動", ordering="_last_activity_at")
    def last_activity_at(self, obj):
        """最後一次留下紀錄的時間，用來判斷帳號還活不活躍。"""
        return obj._last_activity_at

    def save_model(self, request, obj, form, change):
        """新增會員走同一套冪等的一次性基礎 credit 流程；改了信箱就要重新驗證，和會員自己改一樣。"""
        if change and "email" in form.changed_data:
            obj.email_verified_at = None
        super().save_model(request, obj, form, change)
        if not change:
            obj.grant_registration_credits()

    def has_delete_permission(self, request, obj=None):
        """刪會員會連鎖帶走作品與帳務流水；營運上請改用 is_active 停用帳號。"""
        return False


class InviteRedemptionInline(admin.TabularInline):
    """在邀請碼底下列出「這組碼被誰用掉了」，唯讀。"""

    model = InviteRedemption
    extra = 0
    fields = ("redeemed_at", "user", "code_snapshot")
    readonly_fields = fields
    can_delete = False
    show_change_link = False

    def has_add_permission(self, request, obj=None):
        """使用紀錄由註冊流程寫入，後台不補登。"""
        return False


@admin.register(InviteCode)
class InviteCodeAdmin(SaveChangedFieldsMixin, admin.ModelAdmin):
    """邀請碼：全站設定切到「僅限邀請註冊」時，註冊必須填一組有效的碼。

    代碼在建立時隨機配發（猜不到才有意義），之後不會變動。
    """

    list_display = (
        "code",
        "note",
        "usage_display",
        "window_display",
        "status_display",
        "is_active",
        "created_at",
    )
    list_editable = ("is_active",)
    list_filter = ("is_active", "created_at")
    search_fields = ("code", "note", "redemptions__user__username")
    search_help_text = "搜尋邀請碼、備註或曾使用此碼的會員帳號。"
    list_per_page = 30
    ordering = ("-created_at", "-pk")
    readonly_fields = ("code", "used_count", "created_at", "updated_at")
    inlines = (InviteRedemptionInline,)
    save_on_top = True
    fieldsets = (
        (
            None,
            {
                "fields": ("code", "note"),
                "description": (
                    "代碼在建立時隨機配發，存檔後即可複製給對方；建立後不會變動。"
                    "需要多組就多建幾筆。"
                ),
            },
        ),
        (
            "可使用次數",
            {
                "fields": ("max_uses", "used_count"),
                "description": "可使用次數填 0 表示不限次數。已使用次數由註冊流程維護，不可手改。",
            },
        ),
        (
            "有效期間",
            {
                "fields": ("valid_from", "valid_until", "is_active"),
                "description": (
                    "兩個時間都可留空；填寫時，失效時間點起即不可使用。"
                    "停用後即使還在期間內、次數也沒用完，一樣不能用。"
                ),
            },
        ),
        ("建立與更新", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="使用次數", ordering="used_count")
    def usage_display(self, obj):
        """「已用 / 上限」；沒設上限就寫「不限」，不要顯示成 0。"""
        if not obj.max_uses:
            return f"{obj.used_count} / 不限"
        return f"{obj.used_count} / {obj.max_uses}"

    @admin.display(description="有效期間")
    def window_display(self, obj):
        """起迄各自可留白，所以四種組合都要講得清楚。"""
        if not obj.valid_from and not obj.valid_until:
            return "不限"
        start = localtime(obj.valid_from).strftime("%Y/%m/%d %H:%M") if obj.valid_from else "即刻"
        end = localtime(obj.valid_until).strftime("%Y/%m/%d %H:%M") if obj.valid_until else "無期限"
        return f"{start} — {end}"

    @admin.display(description="狀態")
    def status_display(self, obj):
        """啟用、期間、次數三件事合起來的結論，不必自己一欄一欄對。"""
        return obj.status_label()


@admin.register(InviteRedemption)
class InviteRedemptionAdmin(ReadOnlyLedgerAdmin):
    """邀請碼使用紀錄：誰用哪一組碼進來的。唯讀。"""

    list_display = ("redeemed_at", "code_snapshot", "user", "invite_code")
    list_filter = ("redeemed_at",)
    search_fields = ("code_snapshot", "user__username", "user__pen_name", "invite_code__note")
    search_help_text = "搜尋邀請碼快照、會員帳號、筆名或邀請碼備註。"
    date_hierarchy = "redeemed_at"
    list_select_related = ("user", "invite_code")
    ordering = ("-redeemed_at", "-pk")
    readonly_fields = ("invite_code", "user", "code_snapshot", "redeemed_at")
    fieldsets = (
        ("使用紀錄", {"fields": ("user", "code_snapshot", "redeemed_at")}),
        ("來源邀請碼", {"fields": ("invite_code",)}),
    )


@admin.register(SupportPack)
class SupportPackAdmin(admin.ModelAdmin):
    """贊助禮包：營運端自己維護的商品目錄。

    賣出之後，交易欄位（credits、價格、購買間隔）會自動轉唯讀，禮包本身也不能刪——
    那些都是已成立交易的一部分。要調整就開一個新的禮包。
    """

    list_display = (
        "code",
        "name",
        "credits",
        "price_twd",
        "sale_status",
        "purchase_count",
        "is_popular",
        "is_active",
        "sort_order",
    )
    list_editable = ("is_popular", "is_active", "sort_order")
    list_filter = ("is_active", "is_popular")
    search_fields = ("code", "name", "brief", "features")
    search_help_text = "搜尋永久禮包編號、名稱、簡介或內容說明。"
    list_per_page = 30
    formfield_overrides = {TextField: {"widget": AdminTextareaWidget(attrs={"rows": 5})}}
    ordering = ("sort_order", "price_twd", "pk")
    readonly_fields = ("code", "purchase_count", "created_at", "updated_at")
    save_on_top = True
    fieldsets = (
        (
            None,
            {
                "fields": ("code",),
                "description": (
                    "系統在建立時自動配發的永久編號，用來辨識禮包本身。"
                    "名稱可以重複、也可以改，編號不會變動，購買紀錄一律以它為準。"
                ),
            },
        ),
        (
            "前台顯示",
            {
                "fields": (
                    "name",
                    "brief",
                    "features",
                )
            },
        ),
        ("上架與顯示", {"fields": ("is_active", "is_popular", "sort_order")}),
        (
            "點數與購買規則",
            {
                "fields": (
                    "credits",
                    "price_twd",
                    "purchase_interval_days",
                ),
                "description": (
                    "購買間隔 0 表示每個帳號終身限購一次；大於 0 時從上次成功購買日起算。"
                    "調整間隔不追溯改寫既有會員已算好的下次可購時間，會從其下一次成功購買起採用。"
                    "售價 0 表示免費，會員直接領取；大於 0 時經綠界付款，付款確認後才入帳。"
                    "禮包一旦有購買紀錄，credits 與售價即鎖定。"
                ),
            },
        ),
        (
            "販售期間",
            {
                "fields": ("available_from", "available_until"),
                "description": "可隨時調整目前商品的販售起訖；結束時間點起即不可購買。",
            },
        ),
        (
            "購買與時間",
            {
                "fields": ("purchase_count", "created_at", "updated_at"),
                "classes": ("collapse",),
                "description": (
                    "購買次數為 0、也沒有人下過付款訂單的禮包可以直接刪除；"
                    "一旦有購買紀錄或付款訂單就不能刪，請改成取消「啟用」或填寫結束販售時間下架。"
                    "已下單但還沒付款的人，付款後仍照下單當時的 credits 與金額入帳。"
                ),
            },
        ),
    )

    def get_queryset(self, request):
        """清單頁要顯示購買次數，一次 annotate 完。"""
        return super().get_queryset(request).annotate(
            _purchase_count=Count("purchases", distinct=True),
        )

    def get_readonly_fields(self, request, obj=None):
        """已經賣出的禮包，交易欄位自動轉唯讀。

        model 的 clean() 也擋一次；這裡是把「不能改」直接畫在畫面上，
        營運端不必送出表單才知道。dict.fromkeys 用來去重並保住順序。
        """
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and SupportPackPurchase.objects.filter(
            support_pack_id=obj.pk
        ).exists():
            fields.extend(SupportPack.LOCKED_AFTER_PURCHASE_FIELDS)
        return tuple(dict.fromkeys(fields))

    def has_delete_permission(self, request, obj=None):
        """賣出過、或有人下過付款訂單的不能刪，其餘可以。

        打錯字、重複建立、試賣沒開賣的禮包留著只會礙眼；但只要有一筆購買紀錄，
        它就是帳務事實的一部分，只能停用或設定結束販售時間下架。
        付款訂單也算：那張單可能還在等綠界的付款通知，訂單是對帳依據，
        不能因為商品被刪而跟著斷線。
        """
        if obj is not None and (
            SupportPackPurchase.objects.filter(support_pack_id=obj.pk).exists()
            or obj.payment_orders.exists()
        ):
            return False
        return super().has_delete_permission(request, obj)

    @admin.display(description="販售狀態")
    def sale_status(self, obj):
        """啟用狀態與販售期間合起來的結論。"""
        return obj.availability_label()

    @admin.display(description="購買次數", ordering="_purchase_count")
    def purchase_count(self, obj):
        """賣出幾份。清單頁走 annotate 好的值，編輯頁沒有就現查。"""
        if obj is None:
            return 0
        if hasattr(obj, "_purchase_count"):
            return obj._purchase_count
        return obj.purchases.count()


@admin.register(SupportPackPurchase)
class SupportPackPurchaseAdmin(ReadOnlyLedgerAdmin):
    """贊助禮包購買紀錄：不可竄改的帳務事實。唯讀。

    每一列都保存了當時的商品名稱、價格與入帳點數快照，商品日後改名改價
    都不影響已成立的交易。
    """

    list_display = (
        "purchased_at",
        "user",
        "support_pack_code",
        "support_pack_name",
        "credits_granted",
        "price_twd_snapshot",
        "balance_after",
    )
    list_filter = ("support_pack", "purchased_at")
    search_fields = (
        "user__username",
        "user__pen_name",
        "support_pack__code",
        "support_pack__name",
        "support_pack_name",
        "period_key",
    )
    search_help_text = "搜尋會員帳號、筆名、禮包編號、目前或購買當時名稱、購買期間鍵。"
    date_hierarchy = "purchased_at"
    list_select_related = ("user", "support_pack", "transaction")
    ordering = ("-purchased_at", "-pk")
    list_per_page = 50
    readonly_fields = (
        "user",
        "support_pack",
        "purchase_sequence",
        "period_key",
        "period_started_at",
        "period_ends_at",
        "purchased_at",
        "support_pack_name",
        "credits_granted",
        "price_twd_snapshot",
        "balance_after",
        "transaction",
        "request_key",
    )
    fieldsets = (
        ("購買識別", {"fields": ("user", "support_pack", "support_pack_name", "purchased_at")}),
        ("付款與 credit 入帳", {"fields": ("price_twd_snapshot", "credits_granted", "balance_after", "transaction", "request_key")}),
        ("購買次序與期間", {
            "fields": ("purchase_sequence", "period_key", "period_started_at", "period_ends_at"),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="禮包編號", ordering="support_pack__code")
    def support_pack_code(self, obj):
        """名稱可能重複也可能改過，編號才是禮包的身分。"""
        return obj.support_pack.code


@admin.register(CreditReservation)
class CreditReservationAdmin(ReadOnlyLedgerAdmin):
    """同一次生成可依作業識別碼核對正文、註記與摘要的結算狀態。"""

    list_display = ("created_at", "user", "purpose", "amount", "charged_credits", "status", "expires_at")
    list_filter = ("status", "purpose", "created_at")
    list_select_related = ("user",)
    search_fields = ("user__username", "user__pen_name", "operation_id")
    search_help_text = "搜尋會員帳號、筆名或作業識別碼。"
    ordering = ("-pk",)
    readonly_fields = (
        "operation_id", "user", "target_id", "purpose", "amount", "charged_credits",
        "status", "created_at", "expires_at", "completed_at",
    )


@admin.register(CreditTransaction)
class CreditTransactionAdmin(ReadOnlyLedgerAdmin):
    """點數流水：每一次 credits 的增減。唯讀。

    核帳時也要計入暫時從可用餘額扣除、尚未結算的預扣。
    """

    list_display = ("created_at", "user", "action", "model_name", "delta")
    list_filter = ("model_name", "created_at")
    search_fields = ("user__username", "user__pen_name", "action", "model_name")
    search_help_text = "搜尋會員帳號、筆名、帳務項目或模型名稱。"
    date_hierarchy = "created_at"
    list_select_related = ("user",)
    ordering = ("-created_at", "-pk")
    list_per_page = 50
    readonly_fields = ("created_at", "user", "action", "model_name", "delta")
    fieldsets = (
        ("點數異動", {"fields": ("user", "delta", "action")}),
        ("來源與時間", {"fields": ("model_name", "created_at")}),
    )


admin.site.unregister(Group)


@admin.register(Group)
class TexereGroupAdmin(GroupAdmin):
    """群組：只有 superuser 能新增、修改或刪除。

    群組就是權限的容器；能改群組的人等於能給自己（所屬群組）任何權限。
    一般 staff 仍可查閱，知道自己屬於哪些群組。
    """

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
