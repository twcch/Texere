"""全站設定、網站文案與系統提示詞的後台。

系統提示詞的 key 由程式碼決定，後台只改內容，不可新增或刪除。
網站文案可新增與刪除，但既有 key 不可改名；全站設定則只能有一筆。

另一條線是機密：OpenRouter 金鑰只有具修改權限的人看得到欄位本身，
其餘人一律只看得到末四碼的遮罩。
"""
from django import forms
from django.contrib import admin, messages
from django.contrib.admin.widgets import AdminTextareaWidget
from django.core.cache import cache
from django.db import router, transaction
from django.db.models import TextField
from django.utils.html import format_html

from .defaults import DEFAULT_SITE_TEXTS, LEGACY_SITE_TEXT_KEYS
from .models import (
    SITE_TEXT_CACHE_KEY,
    SYSTEM_PROMPT_CACHE_KEY,
    SiteConfiguration,
    SiteText,
    SystemPrompt,
)


class SiteConfigurationForm(forms.ModelForm):
    """全站設定的表單，唯一的特別之處是 OpenRouter 金鑰的處理。

    金鑰不回填到 HTML，畫面上只看得到末四碼；欄位留空代表「保留現有金鑰」而不是
    「把金鑰清掉」——否則每次改站名都會不小心把金鑰洗掉。
    """

    class Meta:
        model = SiteConfiguration
        fields = "__all__"
        widgets = {
            # render_value 預設為 False：已存的金鑰不回填到 HTML，避免從原始碼讀出
            "openrouter_api_key": forms.PasswordInput(
                attrs={"autocomplete": "new-password"}
            ),
        }

    def __init__(self, *args, **kwargs):
        """把金鑰欄位改成選填，並在說明文字裡露出末四碼。"""
        super().__init__(*args, **kwargs)
        # 唯讀檢視模式下 admin 只把可編輯欄位放進表單，此欄位可能不存在
        field = self.fields.get("openrouter_api_key")
        if field is None:
            return
        field.required = False
        if self.instance.pk and self.instance.openrouter_api_key:
            field.help_text = (
                "已設定（…" + self.instance.openrouter_api_key[-4:] + "）。"
                "留空表示保留現有金鑰；填入新值則覆蓋。"
            )

    def clean_openrouter_api_key(self):
        """留空＝保留現有金鑰。真的要換金鑰就填新的值進去。"""
        value = self.cleaned_data.get("openrouter_api_key", "")
        if not value and self.instance.pk:
            return self.instance.openrouter_api_key  # 留空＝保留現有金鑰
        return value


@admin.register(SiteConfiguration)
class SiteConfigurationAdmin(admin.ModelAdmin):
    """全站設定：整站唯一的一筆，所以不給新增也不給刪除。

    欄位依主題分成幾個 fieldset，每一組都附上「改了會發生什麼事」的說明——
    這些旋鈕多半一存檔就全站生效，說明寫清楚，營運端才敢按。
    """

    form = SiteConfigurationForm
    list_display = (
        "site_name",
        "site_name_latin",
        "maintenance_mode",
        "registration_mode",
        "registration_credits",
        "masked_api_key",
    )
    save_on_top = True
    list_per_page = 30

    @admin.display(description="OpenRouter API Key")
    def masked_api_key(self, obj):
        """給沒有修改權限的人看的遮罩：只露末四碼，足以確認「有沒有設對那一把」。"""
        if obj and obj.openrouter_api_key:
            return f"已設定（…{obj.openrouter_api_key[-4:]}）"
        return "未設定"

    def get_fieldsets(self, request, obj=None):
        """依權限決定金鑰那一格放真欄位還是遮罩，其餘分組固定。"""
        # 僅具檢視權限者只看得到遮罩，不暴露金鑰全文
        key_field = (
            "openrouter_api_key"
            if self.has_change_permission(request, obj)
            else "masked_api_key"
        )
        return (
            ("網站識別", {"fields": ("site_name", "site_name_latin")}),
            ("頁尾連結", {
                "fields": ("terms_url", "privacy_url", "support_url"),
                "description": "只顯示已填妥的連結，避免訪客點到沒有目的地的按鈕。",
                "classes": ("collapse",),
            }),
            (
                "關站維護",
                {
                    "fields": ("maintenance_mode",),
                    "description": (
                        "勾選後立即生效：一般訪客與會員打開任何前台頁面都只會看到「網站維護中」"
                        "與登入入口；只有具後台權限的帳號登入後可以照常使用全站。"
                        "維護頁的文案在「網站文案 → maintenance」區段調整。"
                    ),
                },
            ),
            (
                "註冊設定",
                {
                    "fields": ("registration_mode",),
                    "description": (
                        "選「僅限邀請註冊」時，註冊頁會多一個必填的邀請碼欄位；"
                        "邀請碼在「會員與計費 → 邀請碼」建立，可設定有效期間與可使用次數。"
                        "選「禁止註冊」則連註冊入口都不顯示，直接送出表單也會被擋下。"
                    ),
                },
            ),
            (
                "OpenRouter（雲端 LLM）",
                {
                    "fields": (key_field,),
                    "description": "章節生成與 AI 擬提示統一透過 OpenRouter 呼叫雲端模型。",
                },
            ),
            (
                "模型連線與輸出上限",
                {
                    "fields": ("openrouter_base_url", "llm_max_tokens"),
                    "classes": ("collapse",),
                    "description": "供應商 API 位址與單次輸出上限；不需要變更時可保留目前設定。",
                },
            ),
            (
                "credit 計費參數",
                {
                    "fields": (
                        "registration_credits",
                        "default_chapter_chars",
                    ),
                    "description": (
                        "會員以現金購買 credit 禮包，付款確認後入帳；AI 用量扣 credit。"
                        "新帳號基礎 credit 只在註冊完成時發放一次；之後修改數值不會補發給既有會員。"
                        "所有已入帳 credit 永久有效。"
                        "AI 補完提示沒有固定費用——用的是作品自己選的模型，"
                        "依實際產出的字數照該模型的費率計費。"
                    ),
                },
            ),
            (
                "AI 對話（右下角視窗）",
                {
                    "fields": ("chat_enabled", "chat_estimate_chars"),
                    "description": (
                        "會員在任何頁面的右下角都能叫出對話視窗，用的是「LLM 模型」裡啟用的那幾顆，"
                        "計費方式與章節生成相同（先預扣、再依實際回覆字數多退少補）。"
                        "每一則對話各自獨立——同一則裡 AI 記得前面聊過什麼，開新對話就從零開始。"
                        "助手的語氣與邊界在「系統提示詞 → AI 對話助手」調整，"
                        "視窗文案在「網站文案 → chat」區段。"
                    ),
                },
            ),
            (
                "AI 呼叫記錄鏈",
                {
                    "fields": (
                        "ai_log_enabled",
                        "ai_log_max_chars",
                        "ai_log_retention_days",
                    ),
                    "description": (
                        "開啟後，每一次呼叫模型的完整提示詞與模型輸出都會保存到"
                        "「活動與稽核 → AI 呼叫記錄鏈」，可依請求 ID 與活動紀錄互相跳轉。"
                        "這張表含會員的創作內容與提示詞，只有 superuser 看得到；"
                        "保留天數請搭配排程執行 <code>manage.py purge_ai_logs</code> 定期清除。"
                    ),
                },
            ),
            (
                "活動紀錄保留",
                {
                    "fields": ("activity_log_retention_days",),
                    "description": (
                        "「活動與稽核 → 活動紀錄」每個請求都寫一筆，會持續長大。"
                        "超過保留天數的紀錄由排程執行 <code>manage.py purge_activity_logs</code> 清除；"
                        "credit 與購買的帳本是另外的資料表，不受此設定影響。0 表示永久保留。"
                    ),
                },
            ),
        )

    def get_readonly_fields(self, request, obj=None):
        """遮罩是計算出來的欄位，放進 fieldset 就必須同時宣告為唯讀。"""
        readonly = list(super().get_readonly_fields(request, obj))
        if not self.has_change_permission(request, obj):
            readonly.append("masked_api_key")
        return readonly

    def has_add_permission(self, request):
        """全站設定是單例：一筆都沒有時才給新增，避免出現第二份設定。"""
        return super().has_add_permission(request) and not SiteConfiguration.objects.exists()

    def has_delete_permission(self, request, obj=None):
        """刪掉這一筆等於整站失去設定，一律不給刪。"""
        return False


class SiteTextSectionFilter(admin.SimpleListFilter):
    """依 key 的前綴（`chat.`、`studio.`…）分區篩選。

    選項是從現有資料撈出來的，不是寫死的清單：程式碼加了新區段，
    後台的篩選器就自己多一個選項。
    """

    title = "文案區段"
    parameter_name = "section"

    def lookups(self, request, model_admin):
        """選項就是資料裡實際出現過的前綴，不必跟著程式碼手動維護一份清單。"""
        sections = sorted({key.split(".", 1)[0] for key in SiteText.objects.values_list("key", flat=True)})
        return [(section, section) for section in sections]

    def queryset(self, request, queryset):
        """沒選區段就不篩，選了就只留該前綴。"""
        return queryset.filter(key__startswith=f"{self.value()}.") if self.value() else queryset


class SiteTextRegistryFilter(admin.SimpleListFilter):
    title = "文案登錄"
    parameter_name = "registered"

    def lookups(self, request, model_admin):
        return [("yes", "目前使用"), ("legacy", "歷史相容鍵"), ("no", "未登錄或自訂鍵")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(key__in=set(DEFAULT_SITE_TEXTS) - LEGACY_SITE_TEXT_KEYS)
        if self.value() == "legacy":
            return queryset.filter(key__in=LEGACY_SITE_TEXT_KEYS)
        if self.value() == "no":
            return queryset.exclude(key__in=DEFAULT_SITE_TEXTS)
        return queryset


@admin.register(SiteText)
class SiteTextAdmin(admin.ModelAdmin):
    """網站文案：前台看得到的每一段字，key 對內容。

    刪除時要順手清快取，否則刪掉的那一列還會在前台留著直到快取過期。
    """

    class Media:
        # 原文區塊（.admin-code-block）的樣式；顏色取自 Django 後台自己的變數。
        css = {"all": ("css/admin-extras.css",)}

    list_display = ("key", "description", "registration_status", "short_text")
    list_filter = (SiteTextSectionFilter, SiteTextRegistryFilter)
    search_fields = ("key", "description", "text")
    search_help_text = "搜尋文案識別鍵、位置說明或文字內容；可依右側區段篩選。"
    ordering = ("key",)
    list_per_page = 50
    save_on_top = True
    formfield_overrides = {TextField: {"widget": AdminTextareaWidget(attrs={"rows": 6})}}
    fieldsets = (
        ("文案位置", {"fields": ("key", "description")}),
        ("文字內容", {
            "fields": ("text",),
            "description": "填寫純文字；{n}、{title} 等佔位符依位置說明填寫，儲存後重新載入前台即可套用。",
        }),
        ("程式登錄與預設值", {
            "fields": ("registration_status", "registered_usage", "default_text_preview"),
            "classes": ("collapse",),
            "description": "用來比對目前用途與原始文字；不會覆寫上方已儲存的內容。歷史相容鍵保留舊值，目前前台已不使用。",
        }),
    )

    def get_readonly_fields(self, request, obj=None):
        """既有文案的 key 鎖住，新增時才可以填。

        key 是模板與程式碼的 contract；既有 key 改名會讓前台悄悄退回預設文案，
        而且不會有任何錯誤訊息，事後極難查。
        """
        readonly = ("registration_status", "registered_usage", "default_text_preview")
        return ("key", *readonly) if obj is not None else readonly

    @admin.display(description="文案登錄")
    def registration_status(self, obj):
        if obj and obj.key in LEGACY_SITE_TEXT_KEYS:
            return "歷史相容鍵（目前未使用）"
        return "目前使用" if obj and obj.key in DEFAULT_SITE_TEXTS else "未登錄或自訂鍵"

    @admin.display(description="程式登錄的用途")
    def registered_usage(self, obj):
        return DEFAULT_SITE_TEXTS.get(obj.key, ("未登錄", ""))[0] if obj else "未登錄"

    @admin.display(description="內建預設文字")
    def default_text_preview(self, obj):
        entry = DEFAULT_SITE_TEXTS.get(obj.key) if obj else None
        if entry is None:
            return "此鍵未列在程式預設清單；新增一個鍵不會自動在前台建立顯示位置。"
        return format_html('<pre class="admin-code-block">{}</pre>', entry[1])

    def delete_queryset(self, request, queryset):
        """批次刪除不會經過 Model.delete()，快取要在這裡自己失效。"""
        using = queryset._db or router.db_for_write(self.model)
        super().delete_queryset(request, queryset.using(using))
        cache.delete(SITE_TEXT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SITE_TEXT_CACHE_KEY), using=using)

    @admin.display(description="文字內容")
    def short_text(self, obj):
        """清單頁只放得下一行，長文案截到 60 字。"""
        return obj.text if len(obj.text) <= 60 else obj.text[:60] + "…"


class SystemPromptForm(forms.ModelForm):
    """系統提示詞的表單：只是把編輯框加高到寫得下數百字。"""

    class Meta:
        model = SystemPrompt
        fields = "__all__"
        # 提示詞動輒數百字且換行有意義，給一塊真正寫得下的編輯區
        widgets = {"text": AdminTextareaWidget(attrs={"rows": 18})}


@admin.register(SystemPrompt)
class SystemPromptAdmin(admin.ModelAdmin):
    """全站共用的 system 提示，一則一列，只改內容。

    key 是程式碼與資料庫之間的 contract，新增與刪除都由 core.prompt_defaults 決定
    （migration 與 bootstrap 會自動補齊），後台這裡刻意只留「編輯內容」一件事。
    """

    class Media:
        # 原文區塊（.admin-code-block）的樣式；顏色取自 Django 後台自己的變數。
        css = {"all": ("css/admin-extras.css",)}

    form = SystemPromptForm
    list_display = ("name", "key", "customised", "short_text", "updated_at")
    ordering = ("sort_order", "key")
    search_fields = ("key", "name", "description", "text")
    search_help_text = "搜尋提示詞識別鍵、名稱、用途說明或已儲存的提示內容。"
    list_per_page = 30
    readonly_fields = ("key", "name", "usage", "default_text_block", "updated_at")
    actions = ("restore_defaults",)
    save_on_top = True

    def get_fieldsets(self, request, obj=None):
        """分成「這一則是什麼」「提示內容」「內建預設」三段。

        內建預設收在可摺疊的區塊裡：平常不佔版面，要比對或還原時再展開。
        """
        return (
            (
                None,
                {
                    "fields": ("name", "key", "usage"),
                    "description": (
                        "這裡改的是送給模型的 <strong>system 訊息</strong>，全站所有會員、"
                        "所有作品共用，儲存後下一次生成立即生效（不影響已生成的內容）。"
                        "作者自己寫的全局設定、角色設定與本章提示走的是 user 訊息，不在這裡。"
                    ),
                },
            ),
            (
                "提示內容",
                {
                    "fields": ("text", "updated_at"),
                    "description": (
                        "留空表示沿用下方的預設內容，不會送出空的 system 訊息。"
                        "改壞了可以清空存檔，或在清單頁勾選後執行「還原成預設內容」。"
                    ),
                },
            ),
            (
                "程式內建的預設內容（唯讀，供比對與還原）",
                {"fields": ("default_text_block",), "classes": ("collapse",)},
            ),
        )

    # key 由程式碼決定；後台自行新增的列沒有任何程式讀得到，刪掉則會讓該功能悄悄退回預設
    def has_add_permission(self, request):
        """新增沒有意義：程式不會去讀後台自己開的 key。"""
        return False

    def has_delete_permission(self, request, obj=None):
        """刪掉會讓該處無聲退回預設值；要復原內容請用「還原成預設內容」。"""
        return False

    @admin.display(description="狀態", boolean=False)
    def customised(self, obj):
        """一眼看出這一則是營運端改過的，還是仍然沿用程式內建的預設。"""
        return "已改寫" if obj.is_customised else "預設內容"

    @admin.display(description="內容節錄")
    def short_text(self, obj):
        """節錄實際會送出的內容——留空的那幾則要顯示預設值，不是空白。"""
        text = " ".join((obj.text or obj.default_text).split())
        return text if len(text) <= 60 else text[:60] + "…"

    @admin.display(description="用途")
    def usage(self, obj):
        """「這一則用在哪裡」由程式碼描述，後台不可編輯，只能看。"""
        return obj.description or "—"

    @admin.display(description="預設內容")
    def default_text_block(self, obj):
        """把程式內建的預設整段攤開，方便和自己改過的版本逐字比對。"""
        return format_html(
            '<pre class="admin-code-block">{}</pre>',
            obj.default_text or "（這個 key 已不在程式碼裡）",
        )

    @admin.action(description="還原成預設內容")
    def restore_defaults(self, request, queryset):
        """把選取的提示詞寫回程式內建的預設；改壞了的救命按鈕。

        逐筆比對後才寫入，本來就是預設值的不會平白多一次 updated_at。
        """
        restored = 0
        for prompt in queryset:
            if prompt.text != prompt.default_text:
                prompt.text = prompt.default_text
                prompt.save(update_fields=["text", "updated_at"])
                restored += 1
        cache.delete(SYSTEM_PROMPT_CACHE_KEY)
        self.message_user(
            request,
            f"已還原 {restored} 則提示詞。" if restored else "選取的提示詞本來就是預設內容。",
            messages.SUCCESS if restored else messages.INFO,
        )
