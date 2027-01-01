"""作品、章節、角色、物件，以及分類與 LLM 模型。

一條貫穿全部的設計：**送給模型的提示是「細項 + 補充內容」組成的**。
四個編輯區（全局、角色、物件、本章）共用同一套 PromptDetail 抽象與
compose_prompt()，所以四邊的行為完全一致，改一處就是改全部。

另一條是「所有權」：Book 綁擁有者，章節、角色、物件都掛在 Book 底下，
權限判斷因此永遠只有一個問題——這本書是不是你的。
"""
import math

from django.conf import settings
from django.db import models, router, transaction
from django.db.models.functions import Coalesce, Greatest

from core.texts import site_text

from .assignments import assigned_chapter_ids
from .covers import COVER_ARTS, COVER_BY_KEY, COVER_CHOICES, random_cover_key

CN_NUMERALS = "零一二三四五六七八九"


def compose_prompt(details, free_text: str) -> str:
    """把細項與補充內容合成一段提示。

    細項轉成 markdown 列表（`- 欄位: 內容`），補充內容原樣接在後面；
    兩邊都空白時回空字串，呼叫端就知道這段可以整段略過。
    """
    lines = [line for line in (detail.as_line() for detail in details) if line]
    blocks = ["\n".join(lines)] if lines else []
    if free_text.strip():
        blocks.append(free_text.strip())
    return "\n\n".join(blocks)


class PromptPresetField(models.Model):
    """提示詞編輯區的起手欄位；營運端在後台決定空白的編輯區要先問哪些事。

    只是初始值：會員可以自行改名、刪除或新增，編過之後就以他存的為準。
    """

    class Scope(models.TextChoices):
        """這組欄位要擺進哪一個編輯區。"""

        # 宣告順序即後台清單的分組順序
        GLOBAL = "global", "全局提示"
        CHARACTER = "character", "角色設定"
        PROP = "prop", "物件設定"
        CHAPTER = "chapter", "本章提示"

    scope = models.CharField("套用位置", max_length=12, choices=Scope.choices)
    label = models.CharField("欄位名稱", max_length=40, help_text="例如「世界觀」「說話方式」。")
    is_active = models.BooleanField(
        "啟用",
        default=True,
        help_text="停用後不再擺進空白的編輯區；會員已經編好的內容不受影響。",
    )
    sort_order = models.PositiveIntegerField("排序", default=0)

    class Meta:
        verbose_name = "提示詞預設欄位"
        verbose_name_plural = "提示詞預設欄位"
        ordering = ["scope", "sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "label"], name="uniq_prompt_preset_scope_label",
            ),
        ]

    def __str__(self):
        """後台清單上要分得出「這個欄位名是哪一區的」。"""
        return f"{self.get_scope_display()}・{self.label}"

    @classmethod
    def active_for(cls, scope) -> list["PromptPresetField"]:
        """某一區目前啟用中的起手欄位，依後台排好的順序。"""
        return list(cls.objects.filter(scope=scope, is_active=True))


class PromptDetail(models.Model):
    """提示詞的一列細項（欄位名 → 內容）。三個編輯區共用同一套欄位與行為。"""

    label = models.CharField("欄位", max_length=40, blank=True)
    value = models.TextField("內容", blank=True)
    sort_order = models.PositiveIntegerField("排序", default=0)

    class Meta:
        abstract = True
        ordering = ["sort_order", "pk"]

    def __str__(self):
        """後台 inline 上一眼看出這一列填了什麼。"""
        return f"{self.label}：{self.value[:20]}"

    def as_line(self) -> str:
        """轉成提示裡的一列；沒有內容的列不出現，欄位名留白就只寫內容。"""
        label, value = self.label.strip(), self.value.strip()
        if not value:
            return ""
        # 值裡有換行時後續行縮排兩格，才不會把列表項斷開
        value = value.replace("\n", "\n  ")
        return f"- {label}: {value}" if label else f"- {value}"


def _write_alias(instance, args, kwargs):
    """這次 save() 要寫進哪個資料庫：呼叫端指定的優先，否則問 router。

    using 可以用位置或關鍵字傳，兩種都要認。
    """
    using = kwargs.get("using") or (args[2] if len(args) > 2 else None)
    return using or router.db_for_write(type(instance), instance=instance)


def cn_number(n: int) -> str:
    """1 -> 一, 12 -> 十二, 110 -> 一百一十, 1005 -> 一千零五（章節序號用，支援至 9999）"""
    if n <= 0 or n >= 10000:
        return str(n)
    thousands, rest = divmod(n, 1000)
    hundreds, rest = divmod(rest, 100)
    tens, ones = divmod(rest, 10)
    text = ""
    if thousands:
        text += CN_NUMERALS[thousands] + "千"
    if hundreds:
        text += CN_NUMERALS[hundreds] + "百"
    # 中間跳過的位數補一個「零」：一千零五、一百零五；整百、整千後面不補。
    if rest and ((thousands and not hundreds) or (hundreds and not tens)):
        text += "零"
    if tens:
        # 十幾不念「一十幾」；前面有千或百時才把「一」念出來：110 -> 一百一十、1010 -> 一千零一十。
        text += ("" if tens == 1 and not (thousands or hundreds) else CN_NUMERALS[tens]) + "十"
    if ones:
        text += CN_NUMERALS[ones]
    return text


class GenreQuerySet(models.QuerySet):
    def age_restricted(self):
        from .age_access import RESTRICTED_GENRE_NAME_PATTERN

        return self.filter(
            models.Q(is_age_restricted=True) | models.Q(name__regex=RESTRICTED_GENRE_NAME_PATTERN),
        )

    def for_age(self, user):
        from .age_access import meets_age_requirement

        if meets_age_requirement(user):
            return self
        return self.exclude(pk__in=self.age_restricted().values("pk"))


class Genre(models.Model):
    """作品分類（奇幻、科幻…），可於後台增修。"""

    name = models.CharField("名稱", max_length=20, unique=True)
    is_age_restricted = models.BooleanField(
        "限年滿 20 歲", default=False,
        help_text="勾選後僅限已填生日且年滿 20 歲的會員瀏覽；18 禁分類一律套用此限制。",
    )
    is_active = models.BooleanField("啟用", default=True)
    sort_order = models.PositiveIntegerField("排序", default=0)
    objects = GenreQuerySet.as_manager()

    class Meta:
        verbose_name = "分類"
        verbose_name_plural = "分類"
        ordering = ["sort_order", "name"]

    def __str__(self):
        """分類就是它的名字。"""
        return self.name

    def save(self, *args, **kwargs):
        if "".join(self.name.split()) == "18禁":
            self.is_age_restricted = True
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"is_age_restricted"}
        super().save(*args, **kwargs)


class LlmModel(models.Model):
    """可供選用的雲端模型與費率，統一透過 OpenRouter 呼叫。"""

    name = models.CharField("顯示名稱", max_length=60)
    vendor = models.CharField("供應商", max_length=40)
    description = models.CharField("一句話描述", max_length=100, blank=True)
    openrouter_id = models.CharField(
        "OpenRouter 模型 ID", max_length=100,
        help_text="例如 anthropic/claude-sonnet-4.5、openai/gpt-5。",
    )
    rate_per_kchars = models.PositiveIntegerField(
        "費率（credits / 千字）", default=10,
        help_text="依實際生成字數計費：ceil(字數 ÷ 1000 × 費率)。",
    )
    is_active = models.BooleanField("啟用", default=True)
    sort_order = models.PositiveIntegerField("排序", default=0)

    class Meta:
        verbose_name = "LLM 模型"
        verbose_name_plural = "LLM 模型"
        ordering = ["sort_order", "name"]

    def __str__(self):
        """顯示名稱給人看；真正送出的是 openrouter_id。"""
        return self.name

    def cost_for_chars(self, chars: int) -> int:
        """實際字數換算成 credits：無條件進位，至少 1 點。

        至少 1 點是刻意的：呼叫一次模型就有成本，不該出現「寫了字但免費」。
        """
        return max(1, math.ceil(chars * self.rate_per_kchars / 1000))

    def estimate_cost(self, chars: int) -> int:
        """預估費用。與實收共用同一條公式，畫面上的預估才會等於預扣的金額。

        前端也用同一套 Math.ceil，避免 .5 這種邊界算出兩個數字。
        """
        return self.cost_for_chars(chars)


def cover_upload_to(instance, filename):
    """封面檔案依作品分目錄；檔名由 core.media 產生的亂數決定。"""
    return f"covers/{instance.pk or 'pending'}/{filename}"


class BookQuerySet(models.QuerySet):
    def for_age(self, user):
        from .age_access import meets_age_requirement

        if meets_age_requirement(user):
            return self
        return self.exclude(genre__in=Genre.objects.age_restricted())

    def with_published_chapter(self):
        """至少有一章已發布；用 EXISTS 判斷，不為了篩選替每部作品數章節。"""
        return self.filter(models.Exists(Chapter.objects.published().filter(book_id=models.OuterRef("pk"))))

    def listed_for(self, user):
        """公開書列的共同條件：年齡資格、公開、作者帳號啟用，且至少有一章已發布。"""
        return self.for_age(user).filter(is_public=True, owner__is_active=True).with_published_chapter()

    def readable_by(self, user):
        """公開作品或本人作品，且作者帳號啟用；年齡由呼叫端以 for_age 或 enforce_book_access 判斷。"""
        return self.filter(models.Q(is_public=True) | models.Q(owner_id=user.pk), owner__is_active=True)

    def with_discovery_date(self):
        """作品資料與最新發布章節取較晚者；尚未發布時只能用作品本身的時間。"""
        latest = Chapter.objects.published().filter(book_id=models.OuterRef("pk")).order_by("-published_at")
        return self.annotate(
            discovery_updated_at=Greatest(
                "updated_at", Coalesce(models.Subquery(latest.values("published_at")[:1]), "updated_at"),
            ),
        )

    def with_chapter_stats(self):
        """書櫃一次取回完成章數與字數，不載入正文。

        統計隔離在子查詢內，之後加入角色等多值關聯篩選也不會重複計算章節。
        """
        done = (
            Chapter.objects.filter(book_id=models.OuterRef("pk"), status=Chapter.Status.DONE)
            .order_by()
            .values("book_id")
        )
        return self.annotate(
            _done_count=Coalesce(
                models.Subquery(done.annotate(value=models.Count("pk")).values("value")), 0,
            ),
            _total_words=Coalesce(
                models.Subquery(done.annotate(value=models.Sum("word_count")).values("value")), 0,
            ),
        )

    def with_published_stats(self):
        """讀者書列只統計已發布快照；作者的完成稿統計仍用 with_chapter_stats。"""
        published = Chapter.objects.published().filter(book_id=models.OuterRef("pk")).order_by().values("book_id")
        return self.annotate(
            _publication_stats=models.Value(True, output_field=models.BooleanField()),
            _done_count=Coalesce(
                models.Subquery(published.annotate(value=models.Count("pk")).values("value")), 0,
            ),
            _total_words=Coalesce(
                models.Subquery(published.annotate(value=models.Sum("published_word_count")).values("value")), 0,
            ),
        )


class Book(models.Model):
    """一部作品。作者即擁有者，僅擁有者可進工作台編修。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="擁有者",
        on_delete=models.CASCADE, related_name="books",
    )
    title = models.CharField("書名", max_length=100)
    daily_goal = models.PositiveIntegerField("每日寫作目標", default=1000, db_default=1000)
    smart_context = models.BooleanField("智慧選取長篇脈絡", default=False, db_default=False)
    default_cover_key = models.CharField("隨機封面", max_length=40, default=random_cover_key, editable=False)
    cover_key = models.CharField("指定封面", max_length=40, blank=True, default="", choices=COVER_CHOICES)
    cover_image = models.ImageField(
        "上傳封面", upload_to=cover_upload_to, blank=True, db_default="",
        help_text="作者上傳並經系統裁成 600×900 WebP 的封面；有值時優先於圖庫封面。",
    )
    genre = models.ForeignKey(Genre, verbose_name="分類", null=True, blank=True, on_delete=models.SET_NULL)
    blurb = models.TextField("簡介", blank=True, help_text="顯示於書櫃卡片。")
    global_prompt = models.TextField(
        "全局提示・補充內容", blank=True, help_text="細項之外要交代的話，影響全書每一章的生成。",
    )
    default_model = models.ForeignKey(
        LlmModel, verbose_name="目前選用模型", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    is_public = models.BooleanField("公開", default=False, help_text="新作品預設私人，寫到想見人再公開。")
    is_finished = models.BooleanField("已完結", default=False)
    auto_recap = models.BooleanField(
        "生成後自動更新前情摘要", default=False, db_default=False,
        help_text="章節生成、重寫或擴寫成功後再呼叫一次模型整理摘要與故事狀態；費用計入該次預扣上限。",
    )
    sort_order = models.PositiveIntegerField(
        "書櫃排序", default=0,
        help_text="作者在「我的書櫃」拖動排出來的順序，數字小的排前面；0 表示還沒排過，排在最前。",
    )
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    objects = BookQuerySet.as_manager()

    class Meta:
        verbose_name = "作品"
        verbose_name_plural = "作品"
        ordering = ["-updated_at"]

    def __str__(self):
        """書名。"""
        return self.title

    def prompt_text(self) -> str:
        """送進模型的全局提示：細項在前，補充內容在後。"""
        return compose_prompt(self.prompt_details.all(), self.global_prompt)

    def save(self, *args, **kwargs):
        """作品與同步來源更新一起提交，即使呼叫端使用 autocommit。"""
        with transaction.atomic(using=_write_alias(self, args, kwargs), savepoint=False):
            return super().save(*args, **kwargs)

    @property
    def cover_art(self):
        """作者指定優先，其次是已保存的隨機圖；舊代碼失效也不產生壞圖或額外查詢。"""
        return COVER_BY_KEY.get(self.cover_key) or COVER_BY_KEY.get(self.default_cover_key) or COVER_ARTS[0]

    @property
    def author_name(self) -> str:
        """對外顯示的作者署名（筆名優先）。"""
        return self.owner.author_name

    @property
    def kicker(self) -> str:
        """書櫃卡片上「分類 — 作者」那一行。分類被停用或刪掉時寫「未分類」。"""
        genre = self.genre.name if self.genre else site_text("book.uncategorized")
        return site_text("book.kicker", genre=genre, author=self.author_name)

    def done_chapters(self):
        """已生成的章節，依章次排序。

        作者完成稿使用此入口；公開書櫃與閱讀頁必須使用 published_chapters。
        """
        return self.chapters.filter(status=Chapter.Status.DONE).order_by("order")

    def published_chapters(self):
        """目前對讀者發布的章節，生成或修改草稿不會讓既有發布版消失。"""
        return self.chapters.published().order_by("order")

    @property
    def done_count(self) -> int:
        """已生成幾章。"""
        if "_done_count" in self.__dict__:
            return self._done_count
        return self.done_chapters().count()

    @property
    def total_words(self) -> int:
        """全書已生成的總字數。草稿不計——那些字還不存在。"""
        if "_total_words" in self.__dict__:
            return self._total_words
        return self.done_chapters().aggregate(total=models.Sum("word_count", default=0))["total"]


class Character(models.Model):
    """一部作品的登場人物。設定會接在全局提示之後一起送給模型。"""

    class Role(models.TextChoices):
        """定位。主角一本書只能有一位，由資料庫的部分唯一索引守門。"""

        LEAD = "lead", "主角"
        MAIN = "main", "主要角色"

    book = models.ForeignKey(Book, verbose_name="作品", on_delete=models.CASCADE, related_name="characters")
    role = models.CharField("定位", max_length=8, choices=Role.choices, default=Role.MAIN)
    name = models.CharField("角色名", max_length=60)
    summary = models.CharField("一句話簡介", max_length=200, blank=True)
    profile = models.TextField(
        "詳細設定・補充內容", blank=True, help_text="細項之外要交代的話，原樣接在全局提示之後送給模型。",
    )
    ai_notes = models.TextField(
        "AI 註記",
        blank=True,
        help_text=(
            "每次章節生成、重寫或擴寫成功後，AI 都會檢查角色是否有新的進程，"
            "必要時增補；作者也可隨時編輯。內容會帶入後續章節生成，"
            "「AI 補完提示」不會改動此欄位。"
        ),
    )
    chapters = models.ManyToManyField(
        "Chapter",
        verbose_name="出現的章節",
        blank=True,
        related_name="characters",
        help_text="只有勾選的章節會帶上這個角色。留白表示全書都在。主角不適用，每一章都會帶。",
    )
    sort_order = models.PositiveIntegerField("排序", default=0)
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "角色"
        verbose_name_plural = "角色"
        ordering = ["sort_order", "pk"]
        constraints = [
            # 主角一本書只能有一個
            models.UniqueConstraint(
                fields=["book"], condition=models.Q(role="lead"), name="one_lead_per_book",
            ),
        ]

    def __str__(self):
        """角色名在不同作品裡可能重複，所以帶上書名與定位。"""
        return f"{self.book.title}・{self.get_role_display()}{self.name}"

    @property
    def is_lead(self) -> bool:
        """是不是主角。主角每一章都出場，不受「出現的章節」勾選影響。"""
        return self.role == self.Role.LEAD

    def appears_in(self, chapter) -> bool:
        """主角每一章都在；其他角色沒勾選出場章節時同樣視為全書都在，
        既有作品不必回頭一一補勾。"""
        if self.is_lead:
            return True
        assigned = assigned_chapter_ids(self)
        return not assigned or chapter.pk in assigned

    def as_prompt(self, ai_notes: str | None = None) -> str:
        """組成送進提示的一段角色設定。

        順序是「定位＋名字＋一句話簡介」、細項與補充內容、最後才是 AI 註記——
        註記寫的是故事裡已經發生的進程，接在初始設定之後才讀得順。
        ``ai_notes`` 有傳入時取代資料庫裡的整段註記（章節生成只帶本章以前的條目）；
        過濾後是空的就不印註記標題。
        """
        notes = (self.ai_notes if ai_notes is None else ai_notes).strip()
        head = f"【{self.get_role_display()}】{self.name.strip()}"
        if self.summary.strip():
            head += f"——{self.summary.strip()}"
        body = compose_prompt(self.prompt_details.all(), self.profile)
        blocks = [body] if body else []
        if notes:
            blocks.append(f"【AI 註記・角色進程】\n{notes}")
        return f"{head}\n" + "\n\n".join(blocks) if blocks else head


class Prop(models.Model):
    """一部作品裡的物件——房子、法器、信物、一座城…。設定接在角色設定之後一起送給模型。

    物件與角色的差別在於它不牽涉人物關係與劇情走向，自己就講得完；
    AI 補完時因此不必附上全局設定、角色與各章劇情（見 services.props_context）。
    """

    book = models.ForeignKey(Book, verbose_name="作品", on_delete=models.CASCADE, related_name="props")
    name = models.CharField("物件名", max_length=60)
    summary = models.CharField("一句話簡介", max_length=200, blank=True)
    profile = models.TextField(
        "詳細設定・補充內容", blank=True, help_text="細項之外要交代的話，原樣接在角色設定之後送給模型。",
    )
    chapters = models.ManyToManyField(
        "Chapter",
        verbose_name="出現的章節",
        blank=True,
        related_name="props",
        help_text="只有勾選的章節會帶上這個物件。留白表示全書都在。",
    )
    sort_order = models.PositiveIntegerField("排序", default=0)
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "物件"
        verbose_name_plural = "物件"
        ordering = ["sort_order", "pk"]

    def __str__(self):
        """物件名在不同作品裡可能重複，所以帶上書名。"""
        return f"{self.book.title}・{self.name}"

    def appears_in(self, chapter) -> bool:
        """沒勾選出場章節時視為全書都在，既有作品不必回頭一一補勾。"""
        assigned = assigned_chapter_ids(self)
        return not assigned or chapter.pk in assigned

    def as_prompt(self) -> str:
        """組成送進提示的一段物件設定。物件沒有 AI 註記，比角色單純。"""
        head = f"【物件】{self.name.strip()}"
        if self.summary.strip():
            head += f"——{self.summary.strip()}"
        body = compose_prompt(self.prompt_details.all(), self.profile)
        return f"{head}\n{body}" if body else head


class ChapterQuerySet(models.QuerySet):
    def published(self):
        """發布資格由快照決定，與編輯中或生成中的草稿狀態分開。"""
        return self.filter(published_at__isnull=False)


class Chapter(models.Model):
    """作品中的一章。內容由選定模型生成，依實際字數計費。"""

    class Status(models.TextChoices):
        """章節狀態。

        「生成中」同時是一把鎖：條件式 UPDATE 搶到這個狀態的人才有生成權，
        搶不到就代表已經有人在跑（見 books.api.generations）。
        """

        DRAFT = "draft", "草稿"
        GENERATING = "generating", "生成中"
        DONE = "done", "已生成"

    book = models.ForeignKey(Book, verbose_name="作品", on_delete=models.CASCADE, related_name="chapters")
    order = models.PositiveIntegerField("章次", default=1)
    volume = models.CharField("分卷", max_length=60, blank=True, default="", db_default="")
    title = models.CharField("章名", max_length=100, default="未命名")
    prompt = models.TextField("本章提示・補充內容", blank=True)
    content = models.TextField("內文", blank=True)
    status = models.CharField("狀態", max_length=12, choices=Status.choices, default=Status.DRAFT)
    prior_status = models.CharField(
        "生成前狀態", max_length=12, blank=True, default="", editable=False,
        help_text="開始生成時的原狀態；伺服器中斷造成的殭屍「生成中」據此還原。",
    )
    generation_token = models.CharField(
        "生成識別", max_length=36, blank=True, default="", editable=False,
        help_text="每次生成的獨立識別；逾時後的舊串流不得覆寫新生成。",
    )
    word_count = models.PositiveIntegerField("字數", default=0)
    model_used = models.ForeignKey(
        LlmModel, verbose_name="生成模型", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    published_at = models.DateTimeField("發布時間", null=True, blank=True, editable=False, db_index=True)
    published_title = models.CharField("發布章名", max_length=100, blank=True, default="", editable=False)
    published_content = models.TextField("發布內文", blank=True, default="", editable=False)
    published_word_count = models.PositiveIntegerField("發布字數", default=0, editable=False)
    published_model_used = models.ForeignKey(
        LlmModel, verbose_name="發布生成模型", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+", editable=False,
    )
    # 排程發布：到期由 publish_scheduled_chapters 以同一套 CAS 發布 scheduled_token 對應的那份草稿。
    scheduled_publish_at = models.DateTimeField("排程發布時間", null=True, blank=True, db_index=True, editable=False)
    scheduled_token = models.CharField(
        "排程綁定的草稿指紋", max_length=64, blank=True, default="", db_default="", editable=False,
    )
    schedule_note = models.CharField(
        "排程未執行原因", max_length=20, blank=True, default="", db_default="", editable=False,
        help_text="conflict：草稿已變更；busy：到期時生成中；empty：沒有正文。重新排程或發布時清空。",
    )
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    objects = ChapterQuerySet.as_manager()

    PUBLICATION_FIELDS = frozenset({
        "published_at", "published_title", "published_content", "published_word_count",
        "published_model_used", "published_model_used_id",
    })

    class Meta:
        verbose_name = "章節"
        verbose_name_plural = "章節"
        ordering = ["order"]
        constraints = [
            models.UniqueConstraint(fields=["book", "order"], name="unique_chapter_order"),
        ]
        # 公開書列依作品取得最新發布章節，另統計章數與字數。
        # 同一份索引涵蓋排序與統計欄位，草稿不佔空間。
        indexes = [
            models.Index(
                fields=["book", "-published_at", "-id", "published_word_count"],
                condition=models.Q(published_at__isnull=False),
                name="chapter_published_card_idx",
            ),
        ]

    def __str__(self):
        """書名＋章次＋章名，後台清單上一眼定位得到。"""
        return f"{self.book.title}・{self.display_no}〈{self.title}〉"

    def prompt_text(self) -> str:
        """送進模型的本章提示：細項在前，補充內容在後。"""
        return compose_prompt(self.prompt_details.all(), self.prompt)

    def _loaded_draft_fields(self) -> list[str]:
        """整筆存檔時實際寫回的欄位：已載入的草稿欄位，發布快照不在其中。"""
        deferred = self.get_deferred_fields()
        return [
            field.name for field in self._meta.concrete_fields
            if not field.primary_key and field.name not in self.PUBLICATION_FIELDS
            and field.attname not in deferred
        ]

    def save(self, *args, **kwargs):
        """章節寫入維持原子範圍；生成 CAS 仍由專用寫入服務處理。"""
        if getattr(self, "_publication_snapshot", False):
            raise ValueError("讀者發布快照僅供顯示，不能寫回作者草稿。")
        if not self._state.adding:
            update_fields = kwargs.get("update_fields", args[3] if len(args) > 3 else None)
            if update_fields is None:
                update_fields = self._loaded_draft_fields()
                if len(args) > 3:
                    args = (*args[:3], update_fields, *args[4:])
                else:
                    kwargs["update_fields"] = update_fields
            elif self.PUBLICATION_FIELDS.intersection(update_fields):
                raise ValueError("發布快照只能由發布服務更新。")
        with transaction.atomic(using=_write_alias(self, args, kwargs), savepoint=False):
            return super().save(*args, **kwargs)

    @property
    def display_no(self) -> str:
        """「第三章」這種寫法。章次是作品內的序號，刪章後會自動遞補。"""
        return self.format_number(site_text)

    def format_number(self, site_text) -> str:
        """批次排版可傳入綁定同一份文案的格式化函式。"""
        return site_text("book.chapter_number", n=cn_number(self.order), number=self.order)

    @property
    def prompt_no(self) -> str:
        """模型上下文與已存 AI 註記沿用穩定章號，不受前台文案設定影響。"""
        return f"第{cn_number(self.order)}章"

    @property
    def paragraphs(self) -> list[str]:
        """把內文切成段落給模板逐段渲染。

        內文一律當純文字處理，不進 HTML；空行只是分段的標記，不保留成空段落。
        """
        return [p.strip() for p in self.content.split("\n") if p.strip()]


class BookPromptDetail(PromptDetail):
    """全局提示的細項。"""

    book = models.ForeignKey(
        Book, verbose_name="作品", on_delete=models.CASCADE, related_name="prompt_details",
    )

    class Meta(PromptDetail.Meta):
        verbose_name = "全局提示細項"
        verbose_name_plural = "全局提示細項"


class CharacterPromptDetail(PromptDetail):
    """角色詳細設定的細項。"""

    character = models.ForeignKey(
        Character, verbose_name="角色", on_delete=models.CASCADE, related_name="prompt_details",
    )

    class Meta(PromptDetail.Meta):
        verbose_name = "角色設定細項"
        verbose_name_plural = "角色設定細項"


class PropPromptDetail(PromptDetail):
    """物件詳細設定的細項。"""

    prop = models.ForeignKey(
        Prop, verbose_name="物件", on_delete=models.CASCADE, related_name="prompt_details",
    )

    class Meta(PromptDetail.Meta):
        verbose_name = "物件設定細項"
        verbose_name_plural = "物件設定細項"


class ChapterPromptDetail(PromptDetail):
    """本章提示的細項。"""

    chapter = models.ForeignKey(
        Chapter, verbose_name="章節", on_delete=models.CASCADE, related_name="prompt_details",
    )

    class Meta(PromptDetail.Meta):
        verbose_name = "本章提示細項"
        verbose_name_plural = "本章提示細項"


# Django 從 models 載入同一 app 的模型；依讀者／作者責任分檔。
from .catalog_models import BookTag, BookTagLink, DiscoveryPreference  # noqa: E402, F401
from .experience_models import (  # noqa: E402, F401
    InboxPreference,
    SettingChange,
    WorkspaceVisit,
)
from .follow_models import AuthorFollow, BookUpdateSeen  # noqa: E402, F401
from .idea_models import PromptIdeaAttempt, PromptIdeaBatch  # noqa: E402, F401
from .list_models import ReadingList, ReadingListItem  # noqa: E402, F401
from .reader_models import BookBookmark, ReadingActivity, ReadingProgress  # noqa: E402, F401
from .revision_models import ChapterRevision  # noqa: E402, F401
from .sample_models import StyleSample  # noqa: E402, F401
from .story_models import CharacterLink, StoryThread, WritingDay  # noqa: E402, F401
