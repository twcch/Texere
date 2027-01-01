"""稽核資料表：活動紀錄與 AI 呼叫記錄鏈。

兩張表刻意分工相反：

* **ActivityLog** —— 誰、在哪、對什麼做了什麼、成功與否。只留脈絡與白名單
  metadata，不留 request body、密碼、Token、提示詞或小說內文。
* **AiCallLog** —— 每一次呼叫模型送出什麼、收回什麼，**全部保留原文**。
  因為含有會員的創作內容，只有 superuser 看得到，並可在全站設定關閉或設保留天數。

兩者以同一個 request_id 串起來：從一筆活動紀錄可以跳到那次請求實際發出的
AI 呼叫，反之亦然。兩張表都是 append-only，後台一律唯讀。
"""
import uuid

from django.conf import settings
from django.db import models


class ActivityLog(models.Model):
    """前台、API、後台與系統自動操作的唯讀稽核紀錄。

    只保存操作脈絡與白名單 metadata，不保存 request body、密碼、Token、
    提示詞或小說內文。actor 採 SET_NULL，會員刪除後歷史仍會保留。
    """

    class Category(models.TextChoices):
        """後台篩選用的粗分類。只增不減——刪掉一個值會讓既有紀錄顯示不出名稱。"""

        AUTH = "auth", "登入與安全"
        ACCOUNT = "account", "會員帳號"
        NAVIGATION = "navigation", "頁面瀏覽"
        BOOK = "book", "作品與角色"
        CHAPTER = "chapter", "章節"
        # 記憶庫功能已於 2026-08-24 移除，分類保留讓既有紀錄仍顯示得出名稱
        MEMORY = "memory", "記憶庫"
        AI = "ai", "AI 生成"
        BILLING = "billing", "贊助禮包與點數"
        ADMIN = "admin", "後台操作"
        SYSTEM = "system", "系統事件"
        HTTP = "http", "其他請求"

    class Source(models.TextChoices):
        """這筆紀錄從哪一條路進來的：前台頁面、API、後台，或系統自己跑的。"""

        WEB = "web", "網頁"
        API = "api", "API"
        ADMIN = "admin", "Django 後台"
        SYSTEM = "system", "系統"

    request_id = models.UUIDField("請求 ID", default=uuid.uuid4, editable=False, db_index=True)
    created_at = models.DateTimeField("時間", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="操作者",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activity_logs",
    )
    actor_label = models.CharField(
        "操作者快照",
        max_length=150,
        blank=True,
        help_text="保留當時帳號；會員日後刪除或改名，既有紀錄仍可辨識。",
    )
    category = models.CharField("分類", max_length=20, choices=Category.choices, db_index=True)
    action = models.CharField("事件代碼", max_length=80, db_index=True)
    description = models.CharField("操作", max_length=255)
    succeeded = models.BooleanField("成功", default=True, db_index=True)
    source = models.CharField("來源", max_length=12, choices=Source.choices, default=Source.WEB)

    target_type = models.CharField("對象類型", max_length=40, blank=True, db_index=True)
    target_id = models.CharField("對象 ID", max_length=64, blank=True, db_index=True)
    target_repr = models.CharField("對象快照", max_length=200, blank=True)

    route_name = models.CharField("路由名稱", max_length=150, blank=True)
    method = models.CharField("HTTP 方法", max_length=10, blank=True)
    path = models.CharField(
        "路徑",
        max_length=500,
        blank=True,
        help_text="不含 query string，避免把搜尋字詞或內容寫入紀錄。",
    )
    status_code = models.PositiveSmallIntegerField("HTTP 狀態", null=True, blank=True)
    duration_ms = models.PositiveIntegerField("耗時（毫秒）", null=True, blank=True)
    session_fingerprint = models.CharField(
        "工作階段指紋",
        max_length=32,
        blank=True,
        help_text="由 session key 單向雜湊，只用於串聯匿名操作，不保存 session key。",
    )
    ip_address = models.GenericIPAddressField(
        "來源網段",
        null=True,
        blank=True,
        help_text="IPv4 隱去最後一段、IPv6 僅保留 /64，不保存完整位址。",
    )
    user_agent = models.CharField("瀏覽器資訊", max_length=300, blank=True)
    details = models.JSONField(
        "安全明細",
        default=dict,
        blank=True,
        help_text="只保存欄位名稱、代碼、字數與費用等白名單資料，不保存使用者內容。",
    )

    class Meta:
        verbose_name = "使用者活動紀錄"
        verbose_name_plural = "使用者活動紀錄"
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["actor", "-created_at"], name="audit_actor_time_idx"),
            models.Index(fields=["action", "-created_at"], name="audit_action_time_idx"),
            models.Index(
                fields=["target_type", "target_id", "-created_at"],
                name="audit_target_time_idx",
            ),
        ]

    def __str__(self):
        """操作者刪帳號後仍要看得出是誰，所以用當時保存的 actor_label。"""
        actor = self.actor_label or "匿名訪客"
        return f"{actor}・{self.description}"


class AiCallLog(models.Model):
    """每一次呼叫雲端模型的完整記錄鏈：送出什麼、收回什麼，全部保留原文。

    與 ActivityLog 的分工刻意相反——ActivityLog 只留脈絡、不留內容；
    這張表是營運與客訴追查用的**內容留存**，會保存完整提示詞與模型輸出。
    兩者以同一個 request_id 串起來，後台可以互相跳轉。

    因為保存的是使用者創作內容與提示詞，這張表：
    - 只有 superuser 看得到（見 audit/admin.py）
    - 可在「全站設定」關閉，或設定保留天數自動清除
    - 一律不保存 API Key、Authorization header 等機密
    """

    class Purpose(models.TextChoices):
        """這次呼叫模型是為了什麼。分得夠細，帳與用量才拆得開。"""

        CHAPTER_GENERATION = "chapter_generation", "章節生成"
        CHAPTER_EXPANSION = "chapter_expansion", "章節擴寫"
        CHARACTER_AI_NOTES = "character_ai_notes", "AI 更新角色進程註記"
        CHAPTER_RECAP = "chapter_recap", "AI 前情摘要"
        STORY_REVIEW = "story_review", "故事一致性檢查"
        SELECTION_EDIT = "selection_edit", "段落改寫"
        BOOK_PROMPT_FILL = "book_prompt_fill", "AI 補全局提示"
        CHARACTER_PROMPT_FILL = "character_prompt_fill", "AI 補角色設定"
        PROP_PROMPT_FILL = "prop_prompt_fill", "AI 補物件設定"
        CHAPTER_PROMPT_FILL = "chapter_prompt_fill", "AI 擬章節提示"
        PROMPT_IDEAS = "prompt_ideas", "AI 構想建議"
        CHAT = "chat", "AI 對話"
        OTHER = "other", "其他"

    class Status(models.TextChoices):
        """呼叫的結局。

        「中途斷線」與「失敗」刻意分開：斷線時使用者已經看到（也已經計費）
        收到的那一段，失敗則是一個字都沒有，兩者的帳完全不同。
        """

        PENDING = "pending", "進行中"
        SUCCEEDED = "succeeded", "成功"
        FAILED = "failed", "失敗"
        DISCONNECTED = "disconnected", "中途斷線"

    # ── 串接 ──────────────────────────────────────────────────────────
    request_id = models.UUIDField(
        "請求 ID",
        default=uuid.uuid4,
        editable=False,
        db_index=True,
        help_text="與同一次請求的活動紀錄相同，用來串起整條記錄鏈。",
    )
    created_at = models.DateTimeField("送出時間", auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField("回應完成時間", null=True, blank=True)
    duration_ms = models.PositiveIntegerField("耗時（毫秒）", null=True, blank=True)

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="使用者",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_call_logs",
    )
    actor_label = models.CharField("使用者快照", max_length=150, blank=True)

    purpose = models.CharField(
        "用途", max_length=32, choices=Purpose.choices,
        default=Purpose.OTHER, db_index=True,
    )
    status = models.CharField(
        "狀態", max_length=16, choices=Status.choices,
        default=Status.PENDING, db_index=True,
    )

    target_type = models.CharField("對象類型", max_length=40, blank=True, db_index=True)
    target_id = models.CharField("對象 ID", max_length=64, blank=True, db_index=True)
    target_repr = models.CharField("對象快照", max_length=200, blank=True)

    # ── 送出去的東西 ──────────────────────────────────────────────────
    provider = models.CharField("供應商", max_length=40, blank=True, default="openrouter")
    endpoint = models.CharField("呼叫位址", max_length=300, blank=True)
    model_ref = models.CharField(
        "模型 ID", max_length=100, blank=True, db_index=True,
        help_text="實際送給供應商的模型代號，例如 anthropic/claude-sonnet-4.5。",
    )
    model_name = models.CharField("模型顯示名稱", max_length=60, blank=True)
    model_pk = models.PositiveIntegerField("後台模型編號", null=True, blank=True)
    streaming = models.BooleanField("串流", default=False)

    request_messages = models.JSONField(
        "送出的提示（messages）", default=list, blank=True,
        help_text="完整的 messages 陣列原文，含 system 與 user 訊息。",
    )
    request_params = models.JSONField(
        "送出的參數", default=dict, blank=True,
        help_text="model、max_tokens、stream 等；不含 API Key 與任何 header。",
    )
    prompt_chars = models.PositiveIntegerField("提示字數", default=0)
    message_count = models.PositiveSmallIntegerField("訊息則數", default=0)

    # ── 收回來的東西 ──────────────────────────────────────────────────
    http_status = models.PositiveSmallIntegerField("HTTP 狀態", null=True, blank=True)
    response_text = models.TextField(
        "模型輸出原文", blank=True,
        help_text="串流則為逐段拼回的完整內容；失敗時保留已收到的片段。",
    )
    response_chars = models.PositiveIntegerField("輸出字數", default=0)
    response_meta = models.JSONField(
        "回應中繼資料", default=dict, blank=True,
        help_text="finish_reason、usage（token 用量）、供應商回傳的 id 等。",
    )
    stream_chunks = models.PositiveIntegerField("串流段數", default=0)

    error_type = models.CharField("錯誤類型", max_length=80, blank=True)
    error_message = models.TextField("錯誤訊息", blank=True)

    # ── 計費 ──────────────────────────────────────────────────────────
    estimated_credits = models.PositiveIntegerField("預扣 credits", null=True, blank=True)
    charged_credits = models.PositiveIntegerField("實扣 credits", null=True, blank=True)

    truncated = models.BooleanField(
        "內容已截斷", default=False,
        help_text="提示或輸出超過保存上限時，只留前段並標記於此。",
    )

    class Meta:
        verbose_name = "AI 呼叫記錄鏈"
        verbose_name_plural = "AI 呼叫記錄鏈"
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["actor", "-created_at"], name="ailog_actor_time_idx"),
            models.Index(fields=["purpose", "-created_at"], name="ailog_purpose_time_idx"),
            models.Index(fields=["status", "-created_at"], name="ailog_status_time_idx"),
            models.Index(
                fields=["target_type", "target_id", "-created_at"],
                name="ailog_target_time_idx",
            ),
        ]

    def __str__(self):
        """清單上一眼看出「誰、為了什麼、結果如何」。"""
        who = self.actor_label or "匿名"
        return f"{who}・{self.get_purpose_display()}・{self.get_status_display()}"

    @property
    def system_prompt(self) -> str:
        """第一則 system 訊息，後台單獨顯示用。"""
        for message in self.request_messages or []:
            if isinstance(message, dict) and message.get("role") == "system":
                return str(message.get("content", ""))
        return ""

    @property
    def user_prompt(self) -> str:
        """所有 user 訊息串接，後台單獨顯示用。"""
        parts = [
            str(message.get("content", ""))
            for message in (self.request_messages or [])
            if isinstance(message, dict) and message.get("role") == "user"
        ]
        return "\n\n".join(part for part in parts if part)
