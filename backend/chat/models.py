"""會員與 AI 的對話。

記憶的邊界就是一則 Conversation：送給模型的上下文只取這一則對話自己的訊息，
所以「開新對話」＝模型完全不知道之前聊過什麼，同一則對話裡則一路記得。
這件事不是靠提示詞交代的，是靠 build_context() 只讀得到 self.messages。

另一條線是 book：對話可以帶一本作者自己的作品進來討論，帶了就在每次送出時
附上那本書**當下**的設定（見 chat.services）。它同樣綁在一則對話上——
換一則對話就換一本書，也可以不帶。
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

from books.models import Book, LlmModel
from core.texts import site_text

# 一則對話帶進模型的歷史上限。超過就從最舊的開始丟——對話越長越貴，
# 而且提示塞爆上下文視窗時供應商會整個拒絕，不如自己先劃線。
MAX_CONTEXT_MESSAGES = 40
MAX_CONTEXT_CHARS = 24_000

# 單則發言與單一帳號的對話則數上限
MAX_MESSAGE_CHARS = 4_000
MAX_CONVERSATIONS_PER_USER = 100

# 自動命名：拿第一句話的開頭當標題，不另外呼叫模型（那要多收一次錢）
TITLE_CHARS = 24

# 搶佔回覆權的過期時間：行程中途被砍時，鎖不會把對話永遠鎖死
RESPONSE_CLAIM_TIMEOUT = 600


class Conversation(models.Model):
    """一則對話＝一段獨立記憶。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="會員",
        on_delete=models.CASCADE,
        related_name="chat_conversations",
    )
    title = models.CharField("標題", max_length=60, blank=True)
    model = models.ForeignKey(
        LlmModel,
        verbose_name="最後使用的模型",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="chat_conversations",
    )
    book = models.ForeignKey(
        Book,
        verbose_name="帶進來討論的作品",
        null=True,
        blank=True,
        # 作品刪掉時對話留著：往來本身還有意義，只是從此少了那本書的設定
        on_delete=models.SET_NULL,
        related_name="chat_conversations",
        help_text="有值時，這則對話每次送出都會附上這本書當下的設定。",
    )
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("最後更新", auto_now=True)
    responding_at = models.DateTimeField(
        "回覆中起始時間", null=True, blank=True, editable=False,
        help_text="有值代表正在串流回覆；逾時後自動視為失效，不會把對話鎖死。",
    )

    class Meta:
        verbose_name = "AI 對話"
        verbose_name_plural = "AI 對話"
        ordering = ["-updated_at", "-pk"]
        indexes = [
            models.Index(fields=["owner", "-updated_at"], name="chat_conv_owner_time_idx"),
        ]

    def __str__(self):
        """後台清單上就顯示標題。"""
        return self.display_title

    @property
    def display_title(self) -> str:
        """畫面上要顯示的標題。

        標題是第一句話的開頭自動截出來的，所以「還沒說過話」的對話沒有標題；
        這種情況一律叫「新對話」，不要在畫面上留一塊空白。
        """
        return self.title or site_text("chat.untitled")

    def touch(self):
        """把自己推到清單最上面（auto_now 只在 save 時動，這裡明講意圖）。"""
        type(self).objects.filter(pk=self.pk).update(updated_at=timezone.now())

    def name_after(self, text: str):
        """第一句話決定標題；已經有標題就不再改。"""
        if self.title:
            return
        title = " ".join(text.split())[:TITLE_CHARS].strip()
        if not title:
            return
        self.title = title
        type(self).objects.filter(pk=self.pk).update(title=title)

    def build_context(self) -> list[dict]:
        """送給模型的歷史訊息，**只取這一則對話的**。

        由新往舊收，收到則數或字數上限就停，再翻回時間順序；
        這樣砍掉的一定是最舊的，最近的來回永遠留得住。
        """
        recent = list(
            self.messages.order_by("-created_at", "-pk")[:MAX_CONTEXT_MESSAGES]
        )
        picked, used = [], 0
        for message in recent:
            used += len(message.content)
            if picked and used > MAX_CONTEXT_CHARS:
                break
            picked.append({"role": message.role, "content": message.content})
        picked.reverse()
        return picked

    @classmethod
    def claim_response(cls, pk, *, claimed_at=None) -> bool:
        """原子搶佔回覆權：同一則對話同時只有一個請求能在串流。"""
        now = timezone.now() if claimed_at is None else claimed_at
        stale = now - timezone.timedelta(seconds=RESPONSE_CLAIM_TIMEOUT)
        return bool(
            cls.objects.filter(pk=pk)
            .filter(models.Q(responding_at__isnull=True) | models.Q(responding_at__lt=stale))
            .update(responding_at=now)
        )

    @classmethod
    def release_response(cls, pk, *, expected_timestamp=None):
        """只釋放本次回覆權；逾時的舊請求不能解除後來取得的回覆權。"""
        claimed = cls.objects.filter(pk=pk)
        if expected_timestamp is not None:
            claimed = claimed.filter(responding_at=expected_timestamp)
        claimed.update(responding_at=None)


class Message(models.Model):
    """對話裡的一則發言。AI 那側連同實扣 credits 一起留著，方便對帳。"""

    class Role(models.TextChoices):
        """發言者。值刻意與 OpenAI／OpenRouter 的 role 一致，組上下文時可以直接用。"""

        USER = "user", "會員"
        ASSISTANT = "assistant", "AI"

    conversation = models.ForeignKey(
        Conversation,
        verbose_name="對話",
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField("發言者", max_length=12, choices=Role.choices)
    content = models.TextField("內容")
    model_name = models.CharField("模型", max_length=60, blank=True)
    charged_credits = models.PositiveIntegerField("實扣 credits", default=0)
    created_at = models.DateTimeField("時間", auto_now_add=True)

    class Meta:
        verbose_name = "對話訊息"
        verbose_name_plural = "對話訊息"
        ordering = ["created_at", "pk"]

    def __str__(self):
        """後台清單上只放得下開頭幾個字，足以辨認是哪一則。"""
        return f"{self.get_role_display()}：{self.content[:20]}"
