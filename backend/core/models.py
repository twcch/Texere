"""全站設定、網站文案與系統提示詞三張表。

共同點是「營運端在後台改、全站立刻生效」，而且都讀得非常頻繁——
每一頁都要問一次站名、每一段文字都要查一次文案。所以三者一律走快取，
寫入端（save／delete／migration／bootstrap）負責主動失效，讀取端只管拿。

快取鍵集中定義在這裡：任何會改動這三張表的地方都必須 delete 對應的鍵，
否則後台改了字，前台要等到快取自然過期才看得到。
"""
from uuid import uuid4

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models, router, transaction

from .hosts import openrouter_url_problem

SITE_CONFIG_CACHE_KEY = "core.site_configuration"
SITE_TEXT_CACHE_KEY = "core.site_texts"
SYSTEM_PROMPT_CACHE_KEY = "core.system_prompts"
TEXT_CACHE_SECONDS = 300

# 快取鍵 → （版本代號, 已經解好的 {key: text}）；每個行程各留一份，見 _text_snapshot。
_text_snapshots: dict[str, tuple[str, dict]] = {}


def _text_snapshot(key: str, load) -> dict:
    """整張表的 {key: text}；內容沒變就沿用行程裡已經解好的那一份。

    快取後端每取一次值都會把整份資料重新反序列化。文案有一千多則，一次約 0.1 毫秒，
    而工作台一頁會讀上萬次，光是解開資料就要一秒。所以快取裡只放一個短代號：
    代號和手上這一份相同就直接用，不同或不見了才查資料庫。

    寫入端照舊 delete 同一個快取鍵，下次讀取就會換代號並重新載入。
    回傳的是全行程共用的那一份，呼叫端只能讀，不能改。
    """
    token = cache.get(key)
    held = _text_snapshots.get(key)
    if token is not None and held is not None and held[0] == token:
        return held[1]
    if token is None:
        # 先立代號再查資料庫：查詢途中若有人改了內容並刪掉代號，這一份就對不上，不會被當成最新的。
        token = uuid4().hex
        if not cache.add(key, token, TEXT_CACHE_SECONDS):
            token = cache.get(key) or token
    values = load()
    _text_snapshots[key] = (token, values)
    return values


class SiteConfiguration(models.Model):
    """全站唯一的設定（Singleton）。含 OpenRouter API 金鑰等機密設定。"""

    class RegistrationMode(models.TextChoices):
        """註冊入口的三種狀態：開放、限邀請碼、完全關閉。"""

        OPEN = "open", "開放註冊"
        INVITE = "invite", "僅限邀請註冊"
        CLOSED = "closed", "禁止註冊"

    site_name = models.CharField("網站名稱", max_length=50, default="綴章")
    site_name_latin = models.CharField("網站英文名", max_length=50, default="TEXERE")
    terms_url = models.URLField(
        "服務條款網址", blank=True, validators=[URLValidator(schemes=["http", "https"])],
        help_text="填寫完整 HTTP／HTTPS 網址；留空時不顯示頁尾連結。",
    )
    privacy_url = models.URLField(
        "隱私權網址", blank=True, validators=[URLValidator(schemes=["http", "https"])],
        help_text="填寫完整 HTTP／HTTPS 網址；留空時不顯示頁尾連結。",
    )
    support_url = models.URLField(
        "支援網址", blank=True, validators=[URLValidator(schemes=["http", "https"])],
        help_text="填寫聯絡或支援頁面的完整 HTTP／HTTPS 網址；留空時不顯示頁尾連結。",
    )

    maintenance_mode = models.BooleanField(
        "關站維護中",
        default=False,
        help_text=(
            "開啟後，前台所有頁面與 API 都改顯示「網站維護中」，並提示訪客登入；"
            "只有具後台權限（staff）的帳號登入後才能正常使用。後台本身不受影響。"
        ),
    )

    openrouter_api_key = models.CharField(
        "OpenRouter API Key",
        max_length=200,
        blank=True,
        help_text="於 https://openrouter.ai/keys 取得。未設定時無法生成章節。",
    )
    openrouter_base_url = models.URLField(
        "OpenRouter API 位址",
        default="https://openrouter.ai/api/v1",
        help_text="一般不需修改。只接受 https 且主機在允許清單內的位址（預設 openrouter.ai），金鑰不會被送到其他主機。",
    )
    llm_max_tokens = models.PositiveIntegerField(
        "單章生成 token 上限", default=16384,
        help_text="傳給模型的 max_tokens，避免單次生成失控。單章目標 8,000 字時需要高於舊預設 8,192。",
    )
    default_chapter_chars = models.PositiveIntegerField(
        "預估單章字數", default=8000,
        help_text="用於畫面上的費用預估（實際仍依生成字數計費）。",
    )
    registration_mode = models.CharField(
        "註冊設定",
        max_length=10,
        choices=RegistrationMode.choices,
        default=RegistrationMode.OPEN,
        help_text=(
            "開放註冊：任何人都能註冊。"
            "僅限邀請註冊：註冊時必須填寫有效的邀請碼（在「邀請碼」建立）。"
            "禁止註冊：關閉註冊入口，沒有人可以註冊。"
        ),
    )
    registration_credits = models.PositiveIntegerField(
        "新會員一次性基礎 credits",
        default=300,
        help_text="建立一般會員帳號時只發放一次；日後修改只影響新帳號，不會刷新既有會員餘額。",
    )

    chat_enabled = models.BooleanField(
        "開放 AI 對話",
        default=True,
        help_text="關閉後，右下角的對話按鈕不再出現，已送出的對話也不能再取得回覆（歷史仍保留）。",
    )
    chat_estimate_chars = models.PositiveIntegerField(
        "單次回覆預扣字數",
        default=1200,
        help_text=(
            "每次回覆先照這個字數預扣 credits，跑完再依實際回覆字數多退少補。"
            "預扣同時是單次上限——模型回得再長也不加收。"
        ),
    )

    ai_log_enabled = models.BooleanField(
        "記錄 AI 呼叫記錄鏈",
        default=True,
        help_text=(
            "開啟後，每一次呼叫模型的完整提示詞與模型輸出都會保存到後台"
            "「AI 呼叫記錄鏈」。這些內容包含會員的創作與提示，僅 superuser 可查看。"
        ),
    )
    ai_log_max_chars = models.PositiveIntegerField(
        "單筆記錄保存字數上限",
        default=200_000,
        help_text="提示或輸出超過此長度時只留前段並標記已截斷。0 表示不額外限制。",
    )
    ai_log_retention_days = models.PositiveIntegerField(
        "AI 記錄鏈保留天數",
        default=90,
        help_text="超過天數的記錄由 purge_ai_logs 指令清除。0 表示永久保留。",
    )
    activity_log_retention_days = models.PositiveIntegerField(
        "活動紀錄保留天數",
        default=180,
        db_default=180,
        help_text=(
            "超過天數的活動紀錄由 purge_activity_logs 指令清除；credit 與購買的帳本不受影響。"
            "0 表示永久保留。"
        ),
    )

    class Meta:
        verbose_name = "全站設定"
        verbose_name_plural = "全站設定"

    def __str__(self):
        """整站只有一筆，不必也無從編號。"""
        return "全站設定"

    @property
    def registration_allowed(self) -> bool:
        """還收不收新會員；禁止註冊時連註冊入口都不顯示。"""
        return self.registration_mode != self.RegistrationMode.CLOSED

    @property
    def registration_needs_invite(self) -> bool:
        """註冊時要不要驗邀請碼；註冊表單據此決定要不要多一個必填欄位。"""
        return self.registration_mode == self.RegistrationMode.INVITE

    def clean(self):
        """後台存檔前的把關：OpenRouter 位址必須在允許的主機清單內。"""
        super().clean()
        problem = openrouter_url_problem(self.openrouter_base_url)
        if problem:
            raise ValidationError({"openrouter_base_url": problem})

    def save(self, *args, **kwargs):
        """存檔時順手做兩件事：釘死主鍵維持單例，並讓快取失效。"""
        self.pk = 1  # 強制單例
        super().save(*args, **kwargs)
        cache.delete(SITE_CONFIG_CACHE_KEY)
        # 交易提交前，另一請求可能把舊資料重新快取；提交後再清除一次。
        transaction.on_commit(lambda: cache.delete(SITE_CONFIG_CACHE_KEY), using=self._state.db)

    @classmethod
    def get(cls) -> "SiteConfiguration":
        """全站設定的唯一取用入口，一律走快取。

        整站幾乎每一個請求都要問一次設定，所以不直接查資料庫；
        還沒有任何一筆時就地建一筆預設值，讓全新的資料庫也跑得起來。
        """
        config = cache.get(SITE_CONFIG_CACHE_KEY)
        if config is None:
            config, _ = cls.objects.get_or_create(pk=1)
            cache.set(SITE_CONFIG_CACHE_KEY, config, 300)
        return config


class SiteText(models.Model):
    """網頁上的文案，全部可於後台編輯。以 key 對應模板中的位置。"""

    key = models.CharField("識別鍵", max_length=100, unique=True)
    description = models.CharField("位置說明", max_length=200, blank=True)
    text = models.TextField("文字內容")

    class Meta:
        verbose_name = "網站文案"
        verbose_name_plural = "網站文案"
        ordering = ["key"]

    def __str__(self):
        """後台清單上要看得出「這個 key 是頁面上的哪一段字」。"""
        return f"{self.key}（{self.description}）" if self.description else self.key

    def save(self, *args, **kwargs):
        """改了文案就讓整份快取失效，前台立刻換字。"""
        super().save(*args, **kwargs)
        cache.delete(SITE_TEXT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SITE_TEXT_CACHE_KEY), using=self._state.db)

    def delete(self, using=None, keep_parents=False):
        """刪除同樣要失效，否則刪掉的文案還會在前台留著。"""
        using = using or router.db_for_write(type(self), instance=self)
        result = super().delete(using=using, keep_parents=keep_parents)
        cache.delete(SITE_TEXT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SITE_TEXT_CACHE_KEY), using=using)
        return result

    @classmethod
    def all_texts(cls) -> dict:
        """整張表一次撈成 dict 並快取。

        一頁動輒讀幾十則文案，逐則查資料庫等於逐則往返；整份撈起來反而最省。
        """
        return _text_snapshot(SITE_TEXT_CACHE_KEY, lambda: dict(cls.objects.values_list("key", "text")))

    @classmethod
    @transaction.atomic
    def sync_defaults(cls) -> int:
        """補上缺少的文案位置，保留既有內容、位置說明與自訂鍵。"""
        from .defaults import DEFAULT_SITE_TEXTS

        existing = set(cls.objects.values_list("key", flat=True))
        created = 0
        for key, (description, text) in DEFAULT_SITE_TEXTS.items():
            if key in existing:
                continue
            _, was_created = cls.objects.get_or_create(
                key=key, defaults={"description": description, "text": text}
            )
            created += was_created
        cache.delete(SITE_TEXT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SITE_TEXT_CACHE_KEY), using=router.db_for_write(cls))
        return created


class SystemPrompt(models.Model):
    """送給模型的 system 提示，全站共用一份，可於後台逐則編輯。

    key 由程式碼指定（見 core.prompt_defaults），後台只改內容不新增刪除；
    讀取一律走 core.prompts.system_prompt()，留空或缺鍵時退回程式內建的預設值。
    """

    key = models.CharField("識別鍵", max_length=100, unique=True)
    name = models.CharField("名稱", max_length=100)
    description = models.TextField("用途說明", blank=True)
    text = models.TextField(
        "提示內容",
        blank=True,
        help_text="留空表示改用程式內建的預設提示，不會送出空的 system 訊息。",
    )
    sort_order = models.PositiveIntegerField("排序", default=0)
    updated_at = models.DateTimeField("最後更新", auto_now=True)

    class Meta:
        verbose_name = "系統提示詞"
        verbose_name_plural = "系統提示詞"
        ordering = ["sort_order", "key"]

    def __str__(self):
        """名稱是給人看的，key 是給程式用的；名稱空著才退回 key。"""
        return self.name or self.key

    def save(self, *args, **kwargs):
        """提示詞一改，下一次生成就要用新的，所以存檔即失效快取。"""
        super().save(*args, **kwargs)
        cache.delete(SYSTEM_PROMPT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SYSTEM_PROMPT_CACHE_KEY), using=self._state.db)

    def delete(self, using=None, keep_parents=False):
        """理論上刪不到（後台已關閉刪除），仍留一手以免快取殘留。"""
        using = using or router.db_for_write(type(self), instance=self)
        result = super().delete(using=using, keep_parents=keep_parents)
        cache.delete(SYSTEM_PROMPT_CACHE_KEY)
        transaction.on_commit(lambda: cache.delete(SYSTEM_PROMPT_CACHE_KEY), using=using)
        return result

    @property
    def default_text(self) -> str:
        """程式內建的預設內容；key 已不在程式碼裡時回空字串。

        在函式裡才 import：prompt_defaults 只有比對與還原時才用得到，
        沒必要讓每一次載入模型都把它一起拉進來。
        """
        from .prompt_defaults import DEFAULT_SYSTEM_PROMPTS

        return DEFAULT_SYSTEM_PROMPTS.get(self.key, ("", "", ""))[2]

    @property
    def is_customised(self) -> bool:
        """後台改過內容（不等於預設值）；留空視為沿用預設。"""
        return bool(self.text.strip()) and self.text.strip() != self.default_text.strip()

    @classmethod
    def all_prompts(cls) -> dict:
        """整張表一次撈成 {key: text} 並快取，理由同 SiteText.all_texts()。"""
        return _text_snapshot(SYSTEM_PROMPT_CACHE_KEY, lambda: dict(cls.objects.values_list("key", "text")))

    @classmethod
    def sync_defaults(cls) -> int:
        """把程式碼裡新增的 key 補進資料庫，回傳新增筆數。

        名稱、用途說明與排序是程式碼在描述「這則提示用在哪」，後台不可編輯，
        所以每次都跟著程式碼刷新；**提示內容一個字都不動**，那是營運端的資產。
        """
        from .prompt_defaults import DEFAULT_SYSTEM_PROMPTS

        created = 0
        for order, (key, (name, description, text)) in enumerate(
            DEFAULT_SYSTEM_PROMPTS.items(), start=1
        ):
            prompt, was_created = cls.objects.get_or_create(
                key=key,
                defaults={
                    "name": name,
                    "description": description,
                    "text": text,
                    "sort_order": order,
                },
            )
            created += was_created
            if not was_created and (
                prompt.name,
                prompt.description,
                prompt.sort_order,
            ) != (name, description, order):
                cls.objects.filter(pk=prompt.pk).update(
                    name=name, description=description, sort_order=order
                )
        if created:
            cache.delete(SYSTEM_PROMPT_CACHE_KEY)
            transaction.on_commit(lambda: cache.delete(SYSTEM_PROMPT_CACHE_KEY), using=router.db_for_write(cls))
        return created
