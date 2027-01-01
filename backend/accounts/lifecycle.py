"""帳號生命週期：自助停用、個資匯出與後台匿名化。

三件事都不碰帳本：credit、禮包購買與付款訂單是會計事實，停用或匿名化後仍原樣保留；
對外的可見性由各處既有的「作者啟用」檢查負責，這裡只改 is_active 與身分欄位。
"""
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import Prefetch
from django.utils import timezone

from audit.models import ActivityLog
from audit.services import log_event

from .models import CreditTransaction, SupportPackPurchase, User, UserRecoveryCode

EXPORT_THROTTLE_SECONDS = 300
MESSAGE_FIELDS = ("role", "content", "model_name", "charged_credits", "created_at")


def deactivate_account(request, user) -> bool:
    """只把 is_active 關掉；條件式更新讓重送或並行只生效一次。回傳這次有沒有改到。"""
    with transaction.atomic():
        changed = User.objects.filter(pk=user.pk, is_active=True).update(is_active=False)
        if changed:
            from books.catalog_cache import bump_catalog_version

            bump_catalog_version()
            log_event(
                request=request, actor=user, category=ActivityLog.Category.ACCOUNT,
                action="account.deactivated", description="會員自行停用帳號",
                target_type="user", target_id=user.pk, target_repr=f"會員 #{user.pk}",
            )
    return bool(changed)


def claim_export_slot(user) -> bool:
    """每位會員每 5 分鐘匯出一次：匯出要讀整份創作與帳務，不能被連點變成負載。"""
    return bool(cache.add(f"accounts.export:{user.pk}", 1, EXPORT_THROTTLE_SECONDS))


def _rows(queryset, *fields):
    return [dict(zip(fields, row)) for row in queryset.values_list(*fields)]


def _prompt_details(owner) -> list[dict]:
    """作品、角色、道具與章節掛的是同一種補充設定列。"""
    return [{"label": row.label, "value": row.value} for row in owner.prompt_details.all()]


def _exported_book(book) -> dict:
    """一本作品連同它的設定、角色、道具、文風範本與全部章節（草稿也在內）。"""
    people = {row.pk: row.name for row in book.characters.all()}
    chapters = {row.pk: row.order for row in book.chapters.all()}
    return {
        "id": book.pk,
        "title": book.title,
        "blurb": book.blurb,
        "genre": book.genre.name if book.genre else "",
        "is_public": book.is_public,
        "is_finished": book.is_finished,
        "created_at": book.created_at,
        "updated_at": book.updated_at,
        "global_prompt": book.global_prompt,
        "smart_context": book.smart_context,
        "daily_goal": book.daily_goal,
        "writing_days": [
            {"date": day.date, "words": day.words, "goal": day.goal} for day in book.writing_days.all()
        ],
        "story_threads": [
            {"text": row.text, "chapter": chapters.get(row.chapter_id), "resolved": row.resolved}
            for row in book.threads.all()
        ],
        "character_links": [
            {"source": row.name, "target": people[link.target_id], "label": link.label}
            for row in book.characters.all() for link in row.outgoing_links.all() if link.target_id in people
        ],
        "story_reports": [run.report for run in book.story_runs.all() if run.report],
        "prompt_details": _prompt_details(book),
        "characters": [
            {
                "name": row.name, "role": row.role, "summary": row.summary,
                "profile": row.profile, "ai_notes": row.ai_notes,
                "prompt_details": _prompt_details(row),
            }
            for row in book.characters.all()
        ],
        "props": [
            {
                "name": row.name, "summary": row.summary, "profile": row.profile,
                "prompt_details": _prompt_details(row),
            }
            for row in book.props.all()
        ],
        "style_samples": [
            {
                "title": row.title, "focus": row.focus, "content": row.content,
                "is_active": row.is_active, "created_at": row.created_at,
            }
            for row in book.style_samples.all()
        ],
        "chapters": [
            {
                "order": row.order, "volume": row.volume, "title": row.title, "status": row.status,
                "word_count": row.word_count, "prompt": row.prompt, "content": row.content,
                "published_at": row.published_at, "published_title": row.published_title,
                "published_content": row.published_content,
                "prompt_details": _prompt_details(row),
            }
            for row in book.chapters.all()
        ],
    }


def _exported_books(user) -> list[dict]:
    from books.models import Book

    books = (
        Book.objects.filter(owner=user)
        .prefetch_related(
            "prompt_details", "chapters__prompt_details", "characters__prompt_details",
            "props__prompt_details", "style_samples",
            "writing_days", "threads", "characters__outgoing_links", "story_runs",
        )
        .select_related("genre")
        .order_by("pk")
    )
    return [_exported_book(book) for book in books]


def _exported_conversations(user) -> list[dict]:
    from chat.models import Conversation, Message

    conversations = (
        Conversation.objects.filter(owner=user)
        .prefetch_related(
            Prefetch("messages", queryset=Message.objects.only("conversation", *MESSAGE_FIELDS)),
        )
        .order_by("pk")
    )
    return [
        {
            "title": conversation.title,
            "created_at": conversation.created_at,
            "messages": [
                {name: getattr(message, name) for name in MESSAGE_FIELDS}
                for message in conversation.messages.all()
            ],
        }
        for conversation in conversations
    ]


def _exported_bookmarks(user) -> list[dict]:
    from books.reader_models import BookBookmark

    bookmarks = BookBookmark.objects.filter(user=user).select_related("book")
    return [{"book": row.book.title, "created_at": row.created_at} for row in bookmarks]


def _exported_reading_progress(user) -> list[dict]:
    from books.reader_models import ReadingProgress

    progress = ReadingProgress.objects.filter(user=user).values_list(
        "book__title", "chapter__title", "ratio", "updated_at",
    )
    return [
        {"book": book, "chapter": chapter or "", "ratio": ratio, "updated_at": updated_at}
        for book, chapter, ratio, updated_at in progress
    ]


def _exported_reading_lists(user) -> list[dict]:
    from books.list_models import ReadingList, ReadingListItem

    reading_lists = ReadingList.objects.filter(user=user).prefetch_related(
        Prefetch("items", queryset=ReadingListItem.objects.select_related("book")),
    )
    return [
        {
            "title": row.title, "description": row.description, "is_public": row.is_public,
            "books": [item.book.title for item in row.items.all()],
        }
        for row in reading_lists
    ]


def account_export(user) -> dict:
    """會員自己的資料副本：只含本人建立或屬於本人的紀錄，不含雜湊密碼、備援碼或他人內容。"""
    from payments.models import PaymentOrder

    books = _exported_books(user)
    conversations = _exported_conversations(user)
    return {
        "exported_at": timezone.now(),
        "profile": {
            "username": user.username, "email": user.email, "pen_name": user.pen_name,
            "birth_date": user.birth_date, "date_joined": user.date_joined,
            "last_login": user.last_login, "credits": user.credits,
        },
        "books": books,
        "chat_conversations": conversations,
        "bookmarks": _exported_bookmarks(user),
        "reading_progress": _exported_reading_progress(user),
        "reading_lists": _exported_reading_lists(user),
        "credit_transactions": _rows(
            CreditTransaction.objects.filter(user=user),
            "created_at", "action", "model_name", "delta",
        ),
        "support_pack_purchases": _rows(
            SupportPackPurchase.objects.filter(user=user),
            "purchased_at", "support_pack_name", "credits_granted", "price_twd_snapshot",
        ),
        "payment_orders": _rows(
            PaymentOrder.objects.filter(user=user),
            "merchant_trade_no", "kind", "amount_twd", "status", "created_at", "paid_at",
        ),
    }


def anonymize_user(request, actor, user) -> bool:
    """匿名化並停用：抹掉身分欄位與可用來登入的憑證，保留帳本與內容列（內容因停用而不可見）。

    staff／superuser 不處理（請先取消權限再說）；回傳是否實際處理。
    """
    placeholder = f"deleted-{user.pk}"
    with transaction.atomic():
        if not User.objects.filter(
            pk=getattr(actor, "pk", None), is_active=True, is_superuser=True,
        ).exists():
            raise PermissionDenied
        # 用資料庫當下的權限作條件，避免舊 instance 匿名化剛被升為 staff 的會員。
        changed = User.objects.filter(pk=user.pk, is_staff=False, is_superuser=False).update(
            username=placeholder, email="", pen_name="", first_name="", last_name="",
            is_active=False, password=make_password(None),
        )
        if not changed:
            return False
        from books.catalog_cache import bump_catalog_version

        bump_catalog_version()
        UserRecoveryCode.objects.filter(user=user).delete()
        # 歷史紀錄留下「當時是誰」的快照，匿名化時一併改成佔位名稱。
        ActivityLog.objects.filter(actor=user).update(actor_label=placeholder)
        event = log_event(
            request=request, actor=actor, category=ActivityLog.Category.ACCOUNT,
            action="account.anonymized", description="後台匿名化並停用會員",
            target_type="user", target_id=user.pk, target_repr=f"會員 #{user.pk}",
        )
        if event is None:
            raise DatabaseError("無法保存匿名化稽核紀錄。")
    return True
