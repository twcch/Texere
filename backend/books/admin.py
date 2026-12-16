"""內容營運的後台：分類、LLM 模型、作品、角色、物件與章節。

這裡的定位是**巡檢與客訴追查**，不是第二個工作台——所以：

* 一律不給硬刪（NoDeleteAdminMixin）：營運上請用停用或狀態管理，
  硬刪會繞過業務規則，也會連鎖帶走章節與設定。唯一的例外是 LLM 模型：
  它是營運端自己維護的清單，所有指向它的外鍵都是 SET_NULL，刪除只清空那個欄位。
* 作品／角色／物件／章節的父關聯建立後轉唯讀：搬動 book 會讓權限與章次全部錯亂。
* 生成中的章節鎖住編輯欄位：那一刻串流正要整段覆寫內文，這時手改等於白改。
* 真的從後台改了內文，字數與狀態要跟著維護（見 ChapterAdmin.save_model），
  免得繞過工作台造成資料不一致。
"""
from django import forms
from django.contrib import admin
from django.contrib.admin.widgets import AdminTextareaWidget
from django.core.exceptions import ValidationError
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Sum, TextField
from django.db.models.functions import Coalesce, Length

from . import catalog_admin, follow_admin  # noqa: F401
from .age_access import meets_age_requirement
from .models import (
    Book,
    Chapter,
    Character,
    Genre,
    LlmModel,
    PromptPresetField,
    Prop,
)
from .recap_models import ChapterRecap
from .sample_models import GenreStyleSample, StyleSample
from .samples import MAX_SAMPLE_CHARS, MAX_SAMPLES_PER_BOOK, SAMPLE_CONTEXT_LIMIT
from .utils import count_chars


class NoDeleteAdminMixin:
    """營運資料以停用／狀態管理取代後台硬刪，避免繞過業務規則。"""

    def has_delete_permission(self, request, obj=None):
        """一律不給刪。要下架請用「啟用」開關或狀態欄位。"""
        return False


class AgeRestrictedContentAdminMixin:
    """後台的內容查詢與關聯選單也遵守年齡限制，不以 staff 身分略過。"""

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if meets_age_requirement(request.user):
            return queryset
        if self.model is Book:
            return queryset.for_age(request.user)
        return queryset.exclude(book__genre__in=Genre.objects.age_restricted())

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.remote_field.model is Genre:
            kwargs["queryset"] = Genre.objects.for_age(request.user)
        elif db_field.remote_field.model is Book:
            kwargs["queryset"] = Book.objects.for_age(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.remote_field.model is Chapter:
            kwargs["queryset"] = Chapter.objects.filter(book__in=Book.objects.for_age(request.user))
        return super().formfield_for_manytomany(db_field, request, **kwargs)


@admin.register(Genre)
class GenreAdmin(NoDeleteAdminMixin, admin.ModelAdmin):
    """作品分類：營運端自己維護的清單，順序即前台選單的順序。"""

    list_display = ("name", "is_age_restricted", "is_active", "sort_order")
    list_editable = ("is_age_restricted", "is_active", "sort_order")
    list_filter = ("is_age_restricted", "is_active")
    search_fields = ("name",)
    search_help_text = "搜尋分類名稱。"
    list_per_page = 30
    ordering = ("sort_order", "name")
    fieldsets = (
        ("分類名稱", {"fields": ("name",)}),
        ("顯示設定", {"fields": ("is_age_restricted", "is_active", "sort_order")}),
    )


@admin.register(PromptPresetField)
class PromptPresetFieldAdmin(admin.ModelAdmin):
    """工作台三個提示詞編輯區的**起手欄位**。

    只在該區還一列都沒有時套用；會員一旦編過（改名、刪列、加列），就完全以他存的為準，
    這裡之後再怎麼調整都不會回頭改寫已經編過的內容。
    """

    list_display = ("scope", "label", "is_active", "sort_order")
    list_editable = ("label", "is_active", "sort_order")
    list_filter = ("scope", "is_active")
    search_fields = ("label",)
    search_help_text = "搜尋欄位名稱；可用右側篩選切換全局、角色、物件與章節提示。"
    ordering = ("scope", "sort_order", "pk")
    list_per_page = 50
    fieldsets = (
        (
            None,
            {
                "fields": ("scope", "label", "is_active", "sort_order"),
                "description": (
                    "「套用位置」決定這一列出現在工作台的哪個編輯區："
                    "全局提示、角色設定、物件設定、本章提示——即工作台上同名的分頁各一區。"
                    "這裡設的是空白編輯區的起手欄位；會員可以自行改名、刪除或新增，"
                    "編過之後就以他存的為準，這裡的調整不會回頭覆寫。"
                ),
            },
        ),
    )


@admin.register(LlmModel)
class LlmModelAdmin(admin.ModelAdmin):
    """可選用的雲端模型與費率。

    不用的模型可以停用，也可以直接刪除（權限照 Django 的 delete_llmmodel）。
    作品的預設模型、章節與章節版本的生成模型、對話的最後使用模型都是 SET_NULL：
    刪除只清空那個欄位，作品、章節與對話本身不動；AI 呼叫記錄、對話訊息與 credit 流水
    另存名稱快照，舊帳照樣讀得到。停用與刪除對選單的效果相同——都不會再被選用。
    """

    list_display = (
        "name",
        "vendor",
        "openrouter_id",
        "rate_per_kchars",
        "is_active",
        "sort_order",
    )
    list_editable = ("is_active", "sort_order")
    list_filter = ("vendor", "is_active")
    search_fields = ("name", "vendor", "openrouter_id", "description")
    search_help_text = "搜尋模型名稱、供應商、OpenRouter 模型 ID 或描述。"
    list_per_page = 30
    ordering = ("sort_order", "name")
    save_on_top = True
    fieldsets = (
        ("模型識別", {"fields": ("name", "vendor", "openrouter_id", "description")}),
        ("費率與顯示", {"fields": ("rate_per_kchars", "is_active", "sort_order")}),
    )


class ChapterInline(admin.TabularInline):
    """作品底下的章節一覽，唯讀。要編輯請點進去或回工作台。"""

    model = Chapter
    extra = 0
    fields = ("order", "title", "status", "word_count", "model_used", "updated_at")
    readonly_fields = fields
    can_delete = False
    show_change_link = True

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("model_used")

    def has_add_permission(self, request, obj=None):
        """只列出來看，內容一律回工作台編輯。"""
        return False


class CharacterInline(admin.TabularInline):
    """作品底下的角色一覽，唯讀。"""

    model = Character
    extra = 0
    fields = ("role", "name", "summary", "sort_order", "updated_at")
    readonly_fields = fields
    can_delete = False
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        """只列出來看，內容一律回工作台編輯。"""
        return False


class PropInline(admin.TabularInline):
    """作品底下的物件一覽，唯讀。"""

    model = Prop
    extra = 0
    fields = ("name", "summary", "sort_order", "updated_at")
    readonly_fields = fields
    can_delete = False
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        """只列出來看，內容一律回工作台編輯。"""
        return False


class BookAdminForm(forms.ModelForm):
    class Meta:
        model = Book
        fields = "__all__"
        widgets = {
            "blurb": AdminTextareaWidget(attrs={"rows": 4}),
            "global_prompt": AdminTextareaWidget(attrs={"rows": 10}),
        }


@admin.register(Book)
class BookAdmin(AgeRestrictedContentAdminMixin, NoDeleteAdminMixin, admin.ModelAdmin):
    """作品：巡檢用。章節、角色、物件以唯讀 inline 一併列出。"""

    form = BookAdminForm
    list_display = (
        "title",
        "owner",
        "genre",
        "is_public",
        "is_finished",
        "chapter_progress",
        "total_words_display",
        "updated_at",
    )
    list_filter = ("is_public", "is_finished", "genre", "default_model", "created_at", "updated_at")
    search_fields = (
        "title",
        "owner__username",
        "owner__pen_name",
        "owner__email",
        "blurb",
    )
    search_help_text = "搜尋書名、簡介、會員帳號、筆名或電子郵件。"
    list_per_page = 30
    inlines = (CharacterInline, PropInline, ChapterInline)
    autocomplete_fields = ("owner", "genre", "default_model")
    list_select_related = ("owner", "genre", "default_model")
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "updated_at"
    ordering = ("-updated_at",)
    save_on_top = True
    fieldsets = (
        (
            "作品識別",
            {
                "fields": (
                    "owner",
                    "title",
                    "genre",
                    "blurb",
                )
            },
        ),
        ("狀態與模型", {"fields": ("is_public", "is_finished", "default_model")}),
        (
            "生成內容設定",
            {
                "fields": ("global_prompt",),
                "description": "全局提示屬會員創作內容，會影響後續章節生成。",
            },
        ),
        ("建立與更新", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    def get_queryset(self, request):
        """清單頁要的章節進度與總字數，一次查完。

        總字數走子查詢而不是 Sum + filter：和另外兩個 Count 併在同一次 join 時，
        彼此會互相灌大列數，加總出來的字數會是錯的。
        """
        total_words = (
            Chapter.objects.filter(book_id=OuterRef("pk"), status=Chapter.Status.DONE)
            .values("book_id")
            .annotate(total=Sum("word_count"))
            .values("total")
        )
        return super().get_queryset(request).annotate(
            _chapter_count=Count("chapters", distinct=True),
            _done_count=Count(
                "chapters", filter=Q(chapters__status=Chapter.Status.DONE), distinct=True
            ),
            _total_words=Coalesce(Subquery(total_words, output_field=IntegerField()), 0),
        )

    def get_readonly_fields(self, request, obj=None):
        """作品建立後不能換擁有者：一改，所有權限判斷的前提就變了。"""
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("owner")
        return fields

    @admin.display(description="章節進度", ordering="_done_count")
    def chapter_progress(self, obj):
        """已生成／總章數。"""
        return f"{obj._done_count}/{obj._chapter_count}"

    @admin.display(description="總字數", ordering="_total_words")
    def total_words_display(self, obj):
        """已生成章節的總字數，加千分位。"""
        return f"{obj._total_words:,}"


@admin.register(Character)
class CharacterAdmin(AgeRestrictedContentAdminMixin, NoDeleteAdminMixin, admin.ModelAdmin):
    """角色：巡檢用，清單直接提示是否已有 AI 註記。"""

    list_display = (
        "name",
        "role",
        "book",
        "book_owner",
        "has_ai_notes",
        "sort_order",
        "updated_at",
    )
    list_filter = ("role", "book__owner", "updated_at")
    search_fields = (
        "name",
        "summary",
        "profile",
        "ai_notes",
        "book__title",
        "book__owner__username",
        "book__owner__pen_name",
    )
    search_help_text = "搜尋角色名、簡介、設定、AI 註記、書名、會員帳號或筆名。"
    list_per_page = 30
    formfield_overrides = {TextField: {"widget": AdminTextareaWidget(attrs={"rows": 10})}}
    autocomplete_fields = ("book",)
    list_select_related = ("book", "book__owner")
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "updated_at"
    ordering = ("-updated_at",)
    save_on_top = True
    fieldsets = (
        (
            "角色",
            {
                "fields": (
                    "book",
                    "role",
                    "name",
                    "summary",
                ),
            },
        ),
        ("出場與排序", {"fields": ("chapters", "sort_order")}),
        (
            "創作內容",
            {
                "fields": ("profile", "ai_notes"),
                "description": (
                    "此處屬會員創作內容；AI 註記會在章節生成成功後依角色進程"
                    "必要增補，會員也可直接編輯。"
                ),
            },
        ),
        ("建立與更新", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    def get_readonly_fields(self, request, obj=None):
        """建立之後就不能搬到別本書：父關聯一改，權限與章次全部錯亂。"""
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("book")
        return fields

    @admin.display(description="擁有者", ordering="book__owner__username")
    def book_owner(self, obj):
        """作品的擁有者。處理客訴時最先要知道「這是誰的東西」。"""
        return obj.book.owner

    @admin.display(boolean=True, description="有 AI 註記")
    def has_ai_notes(self, obj):
        """AI 是否已經替這個角色累積了故事進程。"""
        return bool(obj.ai_notes.strip())


@admin.register(Prop)
class PropAdmin(AgeRestrictedContentAdminMixin, NoDeleteAdminMixin, admin.ModelAdmin):
    """物件：巡檢用。"""

    list_display = ("name", "book", "book_owner", "sort_order", "updated_at")
    list_filter = ("book__owner", "updated_at")
    search_fields = (
        "name",
        "summary",
        "book__title",
        "book__owner__username",
        "book__owner__pen_name",
    )
    search_help_text = "搜尋物件名、簡介、書名、會員帳號或筆名。"
    list_per_page = 30
    formfield_overrides = {TextField: {"widget": AdminTextareaWidget(attrs={"rows": 10})}}
    autocomplete_fields = ("book",)
    list_select_related = ("book", "book__owner")
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "updated_at"
    ordering = ("-updated_at",)
    save_on_top = True
    fieldsets = (
        ("物件識別", {"fields": ("book", "name", "summary")}),
        ("物件設定", {"fields": ("profile",)}),
        ("出場與排序", {"fields": ("chapters", "sort_order")}),
        ("建立與更新", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    def get_readonly_fields(self, request, obj=None):
        """建立之後就不能搬到別本書：父關聯一改，權限與章次全部錯亂。"""
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("book")
        return fields

    @admin.display(description="擁有者", ordering="book__owner__username")
    def book_owner(self, obj):
        """作品的擁有者。處理客訴時最先要知道「這是誰的東西」。"""
        return obj.book.owner


class ChapterAdminForm(forms.ModelForm):
    class Meta:
        model = Chapter
        fields = "__all__"
        widgets = {
            "prompt": AdminTextareaWidget(attrs={"rows": 8}),
            "content": AdminTextareaWidget(attrs={"rows": 18}),
        }


@admin.register(Chapter)
class ChapterAdmin(AgeRestrictedContentAdminMixin, NoDeleteAdminMixin, admin.ModelAdmin):
    """章節：巡檢與必要時的人工修文。

    生成中的章節整組欄位鎖住——那一刻串流正要整段覆寫內文，這時手改等於白改。
    """

    form = ChapterAdminForm
    list_display = (
        "book",
        "book_owner",
        "order",
        "title",
        "status",
        "word_count",
        "model_used",
        "updated_at",
    )
    list_filter = ("status", "model_used", "book__is_public", "book__owner", "updated_at")
    search_fields = (
        "=pk",
        "title",
        "book__title",
        "book__owner__username",
        "book__owner__pen_name",
    )
    search_help_text = "搜尋章節 ID、章名、書名、會員帳號或筆名；不搜尋正文。"
    list_per_page = 30
    autocomplete_fields = ("book",)
    list_select_related = ("book", "book__owner", "model_used")
    readonly_fields = ("status", "prior_status", "word_count", "model_used", "updated_at")
    date_hierarchy = "updated_at"
    ordering = ("-updated_at", "book", "order")
    save_on_top = True
    fieldsets = (
        (
            "章節",
            {
                "fields": (
                    "book",
                    "order",
                    "title",
                )
            },
        ),
        ("生成狀態", {"fields": ("status", "word_count", "model_used")}),
        (
            "會員創作內容",
            {
                "fields": ("prompt", "content"),
                "description": "生成中的章節會鎖住內容；修改正文後，字數與草稿／完成狀態會同步更新。",
            },
        ),
        ("生成歷程", {"fields": ("prior_status", "updated_at"), "classes": ("collapse",)}),
    )

    def get_readonly_fields(self, request, obj=None):
        """父關聯建立後鎖住；生成中時連內容欄位也一起鎖。"""
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("book")
        if obj is not None and obj.status == Chapter.Status.GENERATING:
            fields.extend(["title", "prompt", "content", "order"])
        return fields

    def save_model(self, request, obj, form, change):
        """從後台改了內文時，字數與狀態要跟著維護。

        工作台的 API 本來就會做這件事；後台是另一條路，不補上的話會出現
        「有內文卻還是草稿」或「字數對不上」這種讀者看得到的錯。
        """
        # 後台若修正文，仍同步維護狀態與字數，避免繞過工作台造成資料不一致。
        if "content" in form.changed_data:
            obj.word_count = count_chars(obj.content)
            obj.status = Chapter.Status.DONE if obj.content.strip() else Chapter.Status.DRAFT
        super().save_model(request, obj, form, change)

    @admin.display(description="擁有者", ordering="book__owner__username")
    def book_owner(self, obj):
        """作品的擁有者。處理客訴時最先要知道「這是誰的東西」。"""
        return obj.book.owner


@admin.register(ChapterRecap)
class ChapterRecapAdmin(NoDeleteAdminMixin, admin.ModelAdmin):
    """前情摘要只供巡檢：內容由作者頁與生成流程產生，後台不新增也不改寫。"""

    list_display = ("chapter", "model_name", "charged_credits", "source_word_count", "updated_at")
    list_select_related = ("chapter", "chapter__book", "model_used")
    search_fields = ("chapter__title", "chapter__book__title", "chapter__book__owner__username")
    readonly_fields = (
        "chapter", "summary", "state", "source_fingerprint", "source_word_count",
        "model_used", "model_name", "charged_credits", "created_at", "updated_at",
    )
    ordering = ("-updated_at",)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if meets_age_requirement(request.user):
            return queryset
        return queryset.exclude(chapter__book__genre__in=Genre.objects.age_restricted())

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(StyleSample)
class StyleSampleAdmin(NoDeleteAdminMixin, admin.ModelAdmin):
    """參考範文只供巡檢：內容由作者頁維護，後台不新增、不改寫。"""

    list_display = ("book", "title", "excerpt", "is_active", "updated_at")
    list_select_related = ("book", "book__owner")
    list_filter = ("is_active",)
    search_fields = ("title", "book__title", "book__owner__username")
    readonly_fields = ("book", "title", "focus", "content", "is_active", "fingerprint", "created_at", "updated_at")
    ordering = ("-updated_at",)

    @admin.display(description="內容節錄")
    def excerpt(self, obj):
        """沒有標題的範文靠開頭幾十字分辨；完整內容在明細頁唯讀。"""
        text = obj.content.strip()
        return text[:40] + ("…" if len(text) > 40 else "")

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if meets_age_requirement(request.user):
            return queryset
        return queryset.exclude(book__genre__in=Genre.objects.age_restricted())

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class GenreStyleSampleForm(forms.ModelForm):
    """分類預設範文的上限與作品範文相同：單篇、啟用篇數與啟用合計字數，儲存時就擋下。"""

    class Meta:
        model = GenreStyleSample
        fields = ("genre", "title", "focus", "content", "is_active")
        widgets = {"content": AdminTextareaWidget(attrs={"rows": 18})}

    def clean(self):
        cleaned = super().clean()
        genre, content = cleaned.get("genre"), cleaned.get("content") or ""
        if len(content) > MAX_SAMPLE_CHARS:
            self.add_error("content", f"單篇範文最多 {MAX_SAMPLE_CHARS:,} 字（目前 {len(content):,} 字）。")
            return cleaned
        if genre is None or not cleaned.get("is_active"):
            return cleaned
        # 後台的新增／修改頁整段在交易裡：先鎖住分類列，兩個分頁同時儲存也不會一起越過上限。
        Genre.objects.select_for_update().filter(pk=genre.pk).first()
        others = GenreStyleSample.objects.filter(genre=genre, is_active=True)
        if self.instance.pk is not None:
            others = others.exclude(pk=self.instance.pk)
        row = others.aggregate(count=Count("pk"), chars=Coalesce(Sum(Length("content")), 0))
        if row["count"] >= MAX_SAMPLES_PER_BOOK:
            raise ValidationError(
                f"「{genre.name}」已有 {MAX_SAMPLES_PER_BOOK} 篇啟用中的分類範文；請先停用其中一篇，或把這篇存成停用。"
            )
        if row["chars"] + len(content) > SAMPLE_CONTEXT_LIMIT:
            raise ValidationError(
                f"「{genre.name}」啟用中的分類範文合計最多 {SAMPLE_CONTEXT_LIMIT:,} 字"
                f"（其他啟用篇已用 {row['chars']:,} 字，這篇 {len(content):,} 字）。"
            )
        return cleaned


@admin.register(GenreStyleSample)
class GenreStyleSampleAdmin(admin.ModelAdmin):
    """分類預設範文：營運端替分類準備的文風範例。

    作品本身沒有任何啟用中的範文時，章節生成與擴寫改帶作品分類啟用中的這些範文；
    作者一旦有自己的範文，就只用作者的。這是營運端自己維護的清單，沒有任何資料指向它，
    所以和 LLM 模型一樣可以直接刪除（權限照 Django 的 delete_genrestylesample）。
    18 禁等限年分類的範文，未滿 20 歲的管理員看不到也選不到。
    """

    form = GenreStyleSampleForm
    list_display = ("genre", "title", "excerpt", "char_count", "is_active", "updated_at")
    list_select_related = ("genre",)
    list_filter = ("is_active", "genre")
    search_fields = ("title", "focus", "content", "genre__name")
    search_help_text = "搜尋標題、想學的重點、範文內容或分類名稱。"
    list_per_page = 30
    readonly_fields = ("created_at", "updated_at")
    ordering = ("genre__sort_order", "genre__name", "pk")
    save_on_top = True
    fieldsets = (
        (
            "範文",
            {
                "fields": ("genre", "title", "focus", "content", "is_active"),
                "description": (
                    "作品本身沒有任何啟用中的參考範文時，生成與擴寫章節會改帶該分類啟用中的範文，"
                    "並向模型註明是「本分類的預設文風範例」；作者有自己的範文時一律只用作者的。"
                    f"每個分類啟用中最多 {MAX_SAMPLES_PER_BOOK} 篇、合計 {SAMPLE_CONTEXT_LIMIT:,} 字，"
                    f"單篇最多 {MAX_SAMPLE_CHARS:,} 字（含空白與換行）。"
                ),
            },
        ),
        ("建立與更新", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="內容節錄")
    def excerpt(self, obj):
        text = obj.content.strip()
        return text[:40] + ("…" if len(text) > 40 else "")

    @admin.display(description="字數")
    def char_count(self, obj):
        return f"{len(obj.content):,}"

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if meets_age_requirement(request.user):
            return queryset
        return queryset.exclude(genre__in=Genre.objects.age_restricted())

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "genre":
            kwargs["queryset"] = Genre.objects.for_age(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
