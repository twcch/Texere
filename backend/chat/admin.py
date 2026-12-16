"""AI 對話的後台。

對話內容是會員與 AI 的私下往來，性質接近「AI 呼叫記錄鏈」而不是設定資料：
後台只讀不改（客訴與濫用追查用），內容全文比照 AiCallLog 只有 superuser 看得到。
"""
from django.contrib import admin
from django.db.models import Count, IntegerField, Q, Sum
from django.db.models.functions import Coalesce

from books.models import Book

from .models import Conversation, Message


class MessageInline(admin.TabularInline):
    """對話裡的往來全文，整段唯讀。

    只有 superuser 看得到（見 ConversationAdmin.get_inlines）——
    這是會員與 AI 的私下往來，性質接近 AI 呼叫記錄鏈而不是設定資料。
    """

    model = Message
    extra = 0
    can_delete = False
    fields = ("created_at", "role", "model_name", "charged_credits", "content")
    readonly_fields = fields
    ordering = ("created_at", "pk")

    def has_add_permission(self, request, obj=None):
        """後台不該替會員「補一句話」進他的對話裡。"""
        return False


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    """AI 對話：只讀不改，供客訴與濫用追查。

    要清資料就整則刪掉，不提供逐欄編輯——改一半的對話既不是原始紀錄，
    也不是有效的資料，兩頭落空。
    """

    list_display = (
        "display_title", "owner", "book", "message_count", "spent_credits", "model", "updated_at",
    )
    list_filter = ("model", "created_at")
    search_fields = ("title", "owner__username", "owner__email", "book__title")
    search_help_text = "搜尋對話標題、會員帳號、電子郵件或附帶書名；不搜尋訊息全文。"
    date_hierarchy = "created_at"
    readonly_fields = (
        "owner", "title", "book", "model", "created_at", "updated_at", "responding_at",
        "message_count", "spent_credits",
    )
    inlines = (MessageInline,)
    list_per_page = 30
    fieldsets = (
        ("對話識別", {"fields": ("title", "owner", "book", "model")}),
        ("使用概況", {"fields": ("message_count", "spent_credits", "updated_at")}),
        ("連線與建立時間", {"fields": ("responding_at", "created_at"), "classes": ("collapse",)}),
    )

    def get_queryset(self, request):
        """關聯與使用統計一次取回，清單每多一列不再增加兩次訊息查詢。"""
        return super().get_queryset(request).filter(
            Q(book__isnull=True) | Q(book__in=Book.objects.for_age(request.user)),
        ).select_related("owner", "model", "book").annotate(
            _message_count=Count("messages"),
            _spent_credits=Coalesce(Sum("messages__charged_credits"), 0, output_field=IntegerField()),
        )

    # 對話內容不是營運端該編輯的東西；要清資料就整則刪掉
    def has_add_permission(self, request):
        """對話只能由會員自己開，後台不生產對話。"""
        return False

    def has_change_permission(self, request, obj=None):
        """整頁唯讀。"""
        return False

    def get_inlines(self, request, obj):
        """往來全文比照 AI 記錄鏈：只有 superuser 看得到。"""
        return self.inlines if request.user.is_superuser else ()

    @admin.display(description="標題")
    def display_title(self, obj):
        """還沒說過話的對話沒有標題，顯示成「新對話」。"""
        return obj.display_title

    @admin.display(description="訊息則數", ordering="_message_count")
    def message_count(self, obj):
        """一則對話有多長，是判斷濫用的第一個指標。"""
        return obj._message_count

    @admin.display(description="累計扣點", ordering="_spent_credits")
    def spent_credits(self, obj):
        """這則對話總共花了多少 credits，對帳時比逐則加總快。"""
        return obj._spent_credits
