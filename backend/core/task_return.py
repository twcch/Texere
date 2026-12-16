"""補值來源只保存會員與穩定資源 ID；每次返回都重新檢查目前權限。

目前只有工作台會發出來源：作者 credit 不足時先去買 credit 禮包，付款完成後回到原本的章節與分頁。
"""
from dataclasses import dataclass
from urllib.parse import urlencode

from django.core import signing
from django.urls import reverse

TASK_RETURN_TTL_SECONDS = 2 * 60 * 60
TASK_RETURN_MAX_LENGTH = 2048
_SALT = "texere.payment-task-return.v1"
_TABS = {"write", "settings", "characters", "props", "book"}
_KINDS = ("studio",)


@dataclass(frozen=True)
class ReturnTask:
    token: str
    kind: str
    book_id: int
    chapter_id: int
    tab: str
    destination: str


def issue_return_task(user, *, kind, book_id, chapter_id, tab="write"):
    """僅由已授權頁面建立來源；token 不保存網址、提示或正文。"""
    if not getattr(user, "is_authenticated", False) or kind not in _KINDS:
        return ""
    if any(type(value) is not int or not 0 < value < 2**63 for value in (user.pk, book_id, chapter_id)):
        return ""
    return signing.dumps(
        {"user": user.pk, "kind": kind, "book": book_id, "chapter": chapter_id,
         "tab": tab if isinstance(tab, str) and tab in _TABS else "write"},
        salt=_SALT, compress=True,
    )


def resolve_return_task(user, token):
    """驗證簽章／時效／會員，再以最新章次及公開、作者、年齡資格建立本站目的地。"""
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return None
    if not isinstance(token, str) or not token or len(token) > TASK_RETURN_MAX_LENGTH:
        return None
    try:
        data = signing.loads(token, salt=_SALT, max_age=TASK_RETURN_TTL_SECONDS)
    except (signing.BadSignature, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("kind") not in _KINDS:
        return None
    if any(type(data.get(key)) is not int or not 0 < data[key] < 2**63 for key in ("user", "book", "chapter")):
        return None
    if data["user"] != user.pk or not isinstance(data.get("tab"), str) or data["tab"] not in _TABS:
        return None

    # 延後載入避免 core 與 books 模組載入時互相依賴；這裡永遠不讀章節正文。
    from books.age_access import book_access_reason
    from books.models import Book, Chapter

    book = Book.objects.select_related("owner", "genre").filter(pk=data["book"], owner__is_active=True).first()
    if book is None or book_access_reason(book, user):
        return None
    chapter = Chapter.objects.only("pk", "book_id", "status", "order").filter(pk=data["chapter"], book=book).first()
    if chapter is None:
        return None
    if book.owner_id != user.pk or chapter.status == Chapter.Status.GENERATING:
        return None
    destination = reverse("books:studio_chapter", args=[book.pk, chapter.pk])
    destination += "?" + urlencode({"tab": data["tab"], "return_task": token})
    return ReturnTask(token, data["kind"], book.pk, chapter.pk, data["tab"], destination)


def task_url(name, token):
    return reverse(name) + ("?" + urlencode({"return_task": token}) if token else "")


def task_return_context(request, *, token=None):
    """模板只接收重新授權的來源；失效來源不向另一個帳號顯示作品資訊。"""
    raw = token if token is not None else request.POST.get("return_task", request.GET.get("return_task", ""))
    task = resolve_return_task(request.user, raw)
    valid = task.token if task else ""
    return {
        "return_task": valid, "task_return": task, "return_task_invalid": bool(raw) and task is None,
        "task_return_url": task_url("payments:return_task", valid) if task else "",
        "task_packs_url": task_url("books:support_packs", valid),
    }
