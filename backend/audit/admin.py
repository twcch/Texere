"""活動與稽核的後台：三張唯讀的紀錄表。

* **活動紀錄**（ActivityLog）——前台、API 與系統事件。
* **後台操作紀錄**（Django 內建的 LogEntry）——管理員在後台的增修刪。
* **AI 呼叫記錄鏈**（AiCallLog）——完整的提示與模型輸出，只給 superuser。

三者的共同原則：**一律唯讀**。稽核紀錄一旦可以在後台改，就失去稽核的意義；
所以新增、修改、刪除全部關掉，只留檢視與搜尋。
"""
import json
import uuid

from django.apps import apps
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.db.models import Exists, OuterRef
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html

from core.admin_mixins import ReadOnlyAdmin

from .models import ActivityLog, AiCallLog


def _llm_model_class():
    """稽核不直接依賴 books；只為了判斷「後台模型還在不在」，從 app 註冊表取模型類別。"""
    return apps.get_model("books", "LlmModel")


class RequestIdSearchMixin:
    """兩張表互相跳轉的連結帶的是完整 request_id：直接走索引，不必對十個欄位各做一次全表模糊搜尋。"""

    def get_search_results(self, request, queryset, search_term):
        """不是 request_id、或查無相符時退回原本的逐欄搜尋，其他用法的結果不變。"""
        term = search_term.strip().lower()
        try:
            is_request_id = str(uuid.UUID(term)) == term
        except ValueError:
            is_request_id = False
        if is_request_id:
            matched = queryset.filter(request_id=term)
            if matched.exists():
                return matched, False
        return super().get_search_results(request, queryset, search_term)


@admin.register(ActivityLog)
class ActivityLogAdmin(RequestIdSearchMixin, ReadOnlyAdmin):
    """活動紀錄：誰、對什麼、做了什麼、成功與否。整頁唯讀。"""

    list_display = (
        "created_at",
        "actor_display",
        "category",
        "description",
        "target_display",
        "succeeded",
        "source",
        "status_code",
        "duration_display",
    )
    list_filter = (
        "category",
        "succeeded",
        "source",
        "method",
        "status_code",
        "action",
        "created_at",
    )
    search_fields = (
        "actor__username",
        "actor__pen_name",
        "actor_label",
        "action",
        "description",
        "target_id",
        "target_repr",
        "route_name",
        "path",
        "request_id",
    )
    date_hierarchy = "created_at"
    ordering = ("-created_at", "-pk")
    list_select_related = ("actor",)
    list_per_page = 50
    show_full_result_count = False
    readonly_fields = (
        "created_at",
        "request_id",
        "actor",
        "actor_label",
        "category",
        "action",
        "description",
        "succeeded",
        "source",
        "target_type",
        "target_id",
        "target_repr",
        "route_name",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "session_fingerprint",
        "ip_address",
        "user_agent",
        "details_pretty",
        "ai_calls_link",
    )
    fieldsets = (
        (
            "事件",
            {
                "fields": (
                    "created_at",
                    "request_id",
                    "actor",
                    "actor_label",
                    "category",
                    "action",
                    "description",
                    "succeeded",
                    "source",
                )
            },
        ),
        ("操作對象", {"fields": ("target_type", "target_id", "target_repr")}),
        (
            "請求資訊",
            {
                "fields": (
                    "route_name",
                    "method",
                    "path",
                    "status_code",
                    "duration_ms",
                    "session_fingerprint",
                    "ip_address",
                    "user_agent",
                )
            },
        ),
        ("安全明細", {"fields": ("details_pretty",)}),
        ("記錄鏈", {"fields": ("ai_calls_link",)}),
    )

    @admin.display(description="操作者", ordering="actor_label")
    def actor_display(self, obj):
        """帳號還在就給連結，刪了就顯示當時保存的名稱快照。"""
        if obj.actor_id:
            url = reverse("admin:accounts_user_change", args=[obj.actor_id])
            return format_html('<a href="{}">{}</a>', url, obj.actor_label or obj.actor)
        return obj.actor_label or "匿名訪客"

    @admin.display(description="操作對象")
    def target_display(self, obj):
        """優先顯示當時的人話描述，退而求其次才是「型別 #編號」。"""
        return obj.target_repr or (
            f"{obj.target_type} #{obj.target_id}" if obj.target_id else "—"
        )

    @admin.display(description="耗時", ordering="duration_ms")
    def duration_display(self, obj):
        """毫秒加千分位；沒量到就顯示破折號，不要顯示成 0。"""
        return "—" if obj.duration_ms is None else f"{obj.duration_ms:,} ms"

    @admin.display(description="同一次請求的 AI 呼叫")
    def ai_calls_link(self, obj):
        """同一個 request_id 的 AI 呼叫記錄；沒有就直說，不要留一個空連結。"""
        count = AiCallLog.objects.filter(request_id=obj.request_id).count()
        if not count:
            return "這次請求沒有呼叫 AI。"
        url = reverse("admin:audit_aicalllog_changelist") + f"?q={obj.request_id}"
        return format_html('<a href="{}">查看這次請求的 {} 筆 AI 呼叫記錄 →</a>', url, count)

    @admin.display(description="安全明細")
    def details_pretty(self, obj):
        """把 details 排版成好讀的 JSON。內容已在寫入前遮罩過敏感鍵。"""
        rendered = json.dumps(obj.details or {}, ensure_ascii=False, indent=2, sort_keys=True)
        return format_html(
            '<pre style="margin:0;white-space:pre-wrap;word-break:break-word">{}</pre>',
            rendered,
        )


class AdminLogEntryAdmin(ReadOnlyAdmin):
    """把 Django 原本就有的後台增修刪紀錄做成可搜尋的唯讀頁。"""

    list_display = (
        "action_time",
        "user",
        "action_flag_display",
        "content_type",
        "object_link",
        "change_summary",
    )
    list_filter = ("action_flag", "content_type", "action_time")
    search_fields = ("user__username", "object_repr", "object_id", "change_message")
    date_hierarchy = "action_time"
    ordering = ("-action_time", "-pk")
    list_select_related = ("user", "content_type")
    list_per_page = 50
    readonly_fields = (
        "action_time",
        "user",
        "content_type",
        "object_id",
        "object_repr",
        "action_flag",
        "change_message",
    )

    @admin.display(description="動作", ordering="action_flag")
    def action_flag_display(self, obj):
        """新增／修改／刪除，Django 存的是數字，這裡換成看得懂的字。"""
        return obj.get_action_flag_display()

    @admin.display(description="資料")
    def object_link(self, obj):
        """連到被改的那一筆資料。資料已刪或該 model 沒註冊時就只留文字。"""
        try:
            url = obj.get_admin_url()
        except (NoReverseMatch, AttributeError):
            url = None
        return format_html('<a href="{}">{}</a>', url, obj.object_repr) if url else obj.object_repr

    @admin.display(description="異動摘要")
    def change_summary(self, obj):
        """清單頁一行放得下的長度，詳細內容進去看。"""
        message = obj.get_change_message()
        return message if len(message) <= 100 else message[:100] + "…"


# Django 預設不把 LogEntry 掛到 Admin，這裡提供完整唯讀查詢入口。
if not admin.site.is_registered(LogEntry):
    admin.site.register(LogEntry, AdminLogEntryAdmin)


@admin.register(AiCallLog)
class AiCallLogAdmin(RequestIdSearchMixin, ReadOnlyAdmin):
    """AI 呼叫記錄鏈：送了什麼提示、收回什麼輸出，一筆一筆看得到原文。

    這裡保存的是會員的創作內容與提示詞，因此整頁唯讀，且只有 superuser
    進得來（見 has_view_permission）。
    """

    class Media:
        # 狀態標記（.tx-status）與原文區塊（.admin-code-block）的樣式；顏色取自 Django 後台自己的變數。
        css = {"all": ("css/admin-extras.css",)}

    list_display = (
        "created_at",
        "actor_display",
        "purpose",
        "status_display",
        "model_display",
        "target_display",
        "prompt_chars",
        "response_chars",
        "duration_display",
        "charged_display",
    )
    list_filter = (
        "purpose",
        "status",
        "streaming",
        "truncated",
        "model_ref",
        "provider",
        "created_at",
    )
    search_fields = (
        "actor__username",
        "actor__pen_name",
        "actor_label",
        "request_id",
        "model_ref",
        "model_name",
        "target_id",
        "target_repr",
        "error_message",
        "response_text",
    )
    date_hierarchy = "created_at"
    ordering = ("-created_at", "-pk")
    list_select_related = ("actor",)
    list_per_page = 30
    show_full_result_count = False
    readonly_fields = (
        "created_at",
        "finished_at",
        "duration_display",
        "request_id",
        "chain_link",
        "actor",
        "actor_label",
        "purpose",
        "status",
        "target_display",
        "provider",
        "endpoint",
        "model_display",
        "streaming",
        "request_params_pretty",
        "prompt_chars",
        "message_count",
        "system_prompt_pretty",
        "user_prompt_pretty",
        "messages_pretty",
        "http_status",
        "response_pretty",
        "response_chars",
        "stream_chunks",
        "response_meta_pretty",
        "error_type",
        "error_message",
        "estimated_credits",
        "charged_credits",
        "truncated",
    )
    fieldsets = (
        (
            "這一次呼叫",
            {
                "fields": (
                    "created_at",
                    "finished_at",
                    "duration_display",
                    "purpose",
                    "status",
                    "actor",
                    "actor_label",
                    "target_display",
                    "request_id",
                    "chain_link",
                )
            },
        ),
        (
            "送出什麼",
            {
                "fields": (
                    "provider",
                    "endpoint",
                    "model_display",
                    "streaming",
                    "request_params_pretty",
                    "message_count",
                    "prompt_chars",
                    "system_prompt_pretty",
                    "user_prompt_pretty",
                )
            },
        ),
        (
            "完整 messages 原文",
            {"classes": ("collapse",), "fields": ("messages_pretty",)},
        ),
        (
            "收回什麼",
            {
                "fields": (
                    "http_status",
                    "response_chars",
                    "stream_chunks",
                    "truncated",
                    "response_pretty",
                    "response_meta_pretty",
                )
            },
        ),
        ("錯誤", {"fields": ("error_type", "error_message")}),
        ("計費", {"fields": ("estimated_credits", "charged_credits")}),
    )

    STATUS_STYLES = {
        AiCallLog.Status.SUCCEEDED: "succeeded",
        AiCallLog.Status.FAILED: "failed",
        AiCallLog.Status.DISCONNECTED: "disconnected",
        AiCallLog.Status.PENDING: "pending",
    }

    def get_queryset(self, request):
        """每列順便帶回「後台模型還在不在」，清單與詳情都用同一個子查詢。"""
        exists = Exists(_llm_model_class().objects.filter(pk=OuterRef("model_pk")))
        queryset = super().get_queryset(request).annotate(model_exists=exists)
        match = request.resolver_match
        if match and (match.url_name or "").endswith("_changelist"):
            # 清單只顯示字數，不必把三十列各數萬字的提示與輸出傳回來解析。
            queryset = queryset.defer(
                "request_messages", "request_params", "response_text", "response_meta", "error_message",
            )
        return queryset

    @admin.display(description="使用者", ordering="actor_label")
    def actor_display(self, obj):
        """帳號還在就給連結，刪了就顯示當時保存的名稱快照。"""
        if obj.actor_id:
            url = reverse("admin:accounts_user_change", args=[obj.actor_id])
            return format_html('<a href="{}">{}</a>', url, obj.actor_label or obj.actor)
        return obj.actor_label or "—"

    @admin.display(description="狀態", ordering="status")
    def status_display(self, obj):
        """成功、失敗、斷線、進行中各給一個顏色，掃清單時一眼看得出異常。"""
        return format_html(
            '<span class="tx-status tx-status--{}">{}</span>',
            self.STATUS_STYLES.get(obj.status, "pending"),
            obj.get_status_display(),
        )

    @admin.display(description="模型", ordering="model_ref")
    def model_display(self, obj):
        """顯示當時的模型名稱，滑鼠停留看得到真正送出的 OpenRouter id。

        模型可能已經在後台被刪掉，所以名稱是當時存下來的快照，只有 model_pk 指的模型
        還在時才給連結。model_pk 是純整數，刪除模型時不會被清掉，光看它有沒有值不夠；
        「還在不在」由 get_queryset 一次帶回，清單不必逐筆查詢。
        """
        label = obj.model_name or obj.model_ref or "—"
        exists = getattr(obj, "model_exists", None)
        if exists is None and obj.model_pk:   # 沒經過 get_queryset 的物件，退回單筆查詢
            exists = _llm_model_class().objects.filter(pk=obj.model_pk).exists()
        if obj.model_pk and exists:
            url = reverse("admin:books_llmmodel_change", args=[obj.model_pk])
            return format_html('<a href="{}" title="{}">{}</a>', url, obj.model_ref, label)
        return format_html('<span title="{}">{}</span>', obj.model_ref, label)

    @admin.display(description="對象")
    def target_display(self, obj):
        """這次呼叫是為了哪一章、哪一個角色或哪一則對話。"""
        return obj.target_repr or (
            f"{obj.target_type} #{obj.target_id}" if obj.target_id else "—"
        )

    @admin.display(description="耗時", ordering="duration_ms")
    def duration_display(self, obj):
        """毫秒加千分位；沒量到就顯示破折號，不要顯示成 0。"""
        return "—" if obj.duration_ms is None else f"{obj.duration_ms:,} ms"

    @admin.display(description="實扣", ordering="charged_credits")
    def charged_display(self, obj):
        """還沒結算的顯示成「(預扣 N)」，和真的收了 N 點區分開來。"""
        if obj.charged_credits is None:
            return "—" if obj.estimated_credits is None else f"(預扣 {obj.estimated_credits})"
        return f"{obj.charged_credits}"

    @admin.display(description="同一次請求的活動紀錄")
    def chain_link(self, obj):
        """跳回同一個 request_id 的活動紀錄；沒有就直說，不要留一個空連結。"""
        count = ActivityLog.objects.filter(request_id=obj.request_id).count()
        if not count:
            return "沒有對應的活動紀錄。"
        url = reverse("admin:audit_activitylog_changelist") + f"?q={obj.request_id}"
        return format_html('<a href="{}">查看這條記錄鏈的 {} 筆活動紀錄 →</a>', url, count)

    # ── 原文顯示 ──────────────────────────────────────────────────────

    @staticmethod
    def _block(text, *, empty="（無）", height="24em"):
        """把一段原文包成可捲動的 <pre>。

        提示詞與模型輸出的換行有意義，不能讓瀏覽器自己重排；高度上限則避免
        一則八千字的內文把整頁撐到捲不完。
        """
        if not str(text or "").strip():
            return empty
        return format_html(
            '<pre class="admin-code-block" style="max-height:{}">{}</pre>',
            height,
            text,
        )

    @admin.display(description="System 提示")
    def system_prompt_pretty(self, obj):
        """單獨拉出 system 訊息：追查「品質怎麼走樣的」多半從這裡看起。"""
        return self._block(obj.system_prompt, height="18em")

    @admin.display(description="User 提示")
    def user_prompt_pretty(self, obj):
        """所有 user 訊息串起來，就是作者這次實際交代給模型的內容。"""
        return self._block(obj.user_prompt)

    @admin.display(description="messages（JSON 原文）")
    def messages_pretty(self, obj):
        """一字不差的原始 messages。上面兩塊是節錄視角，這塊才是送出的真相。"""
        return self._block(
            json.dumps(obj.request_messages or [], ensure_ascii=False, indent=2),
            height="40em",
        )

    @admin.display(description="送出的參數")
    def request_params_pretty(self, obj):
        """model、max_tokens 這類參數；金鑰與 Authorization 一律不在其中。"""
        return self._block(
            json.dumps(obj.request_params or {}, ensure_ascii=False, indent=2, sort_keys=True),
            height="10em",
        )

    @admin.display(description="模型輸出原文")
    def response_pretty(self, obj):
        """模型實際吐回來的字。串流被截斷時，這裡就是收到的那一半。"""
        return self._block(obj.response_text, empty="（沒有收到任何內容）", height="40em")

    @admin.display(description="回應中繼資料")
    def response_meta_pretty(self, obj):
        """供應商回報的 id、實際路由到的模型與 finish_reason，追查截斷時最有用。"""
        return self._block(
            json.dumps(obj.response_meta or {}, ensure_ascii=False, indent=2, sort_keys=True),
            height="14em",
        )

    # ── 權限：唯讀，且只給 superuser ──────────────────────────────────

    def has_view_permission(self, request, obj=None):
        """內容含會員創作與提示詞，不隨一般 staff 權限開放。"""
        return bool(request.user.is_superuser)

    def has_module_permission(self, request):
        """連選單都不給一般 staff 看到，免得知道有這張表存在。"""
        return bool(request.user.is_superuser)
