"""公開作者頁、作者追蹤及不載入正文的會員作品更新清單。"""
from time import sleep
from types import SimpleNamespace

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from django.db.models import (
    BooleanField,
    Case,
    Count,
    DateTimeField,
    Exists,
    F,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Greatest, Least
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.api import api_error
from core.db_errors import is_lock_conflict
from core.texts import site_text

from .follow_models import AuthorFollow, BookUpdateSeen
from .models import Book, Chapter
from .navigation import journey_context
from .reader_models import BookBookmark


def _visible_books(user):
    """只以完成章節時間判斷更新；作品設定、草稿及生成中內容不進清單。"""
    latest = Chapter.objects.published().filter(book_id=OuterRef("pk")).order_by("-published_at", "-pk")
    return Book.objects.for_age(user).filter(is_public=True, owner__is_active=True).annotate(
        latest_done_at=Subquery(latest.values("published_at")[:1], output_field=DateTimeField()),
        latest_chapter_title=Subquery(latest.values("published_title")[:1]),
        latest_chapter_order=Subquery(latest.values("order")[:1]),
    ).filter(latest_done_at__isnull=False)


def _book_cards(books):
    return books.with_published_stats().select_related("owner", "genre").only(
        "pk", "title", "blurb", "owner_id", "genre_id", "is_public", "is_finished",
        "created_at", "updated_at",
        "cover_key", "default_cover_key", "cover_image",
        "owner__id", "owner__username", "owner__pen_name",
        "genre__id", "genre__name", "genre__is_age_restricted",
    )


def _public_author(author_id, user):
    # 作者頁按訪客年齡資格列作品；匿名作品介紹入口仍維持自己的收錄政策。
    eligible = _visible_books(user).filter(owner_id=OuterRef("pk"))
    return get_object_or_404(
        get_user_model().objects.only("pk", "username", "pen_name", "avatar").filter(is_active=True)
        .annotate(has_public_work=Exists(eligible)).filter(has_public_work=True), pk=author_id,
    )


def _pagination(queryset, request, size):
    paginator = Paginator(queryset, size)
    page = paginator.get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"page_obj": page, "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)}


def _destination(request, fallback):
    destination = request.POST.get("next", "")
    return destination if url_has_allowed_host_and_scheme(
        destination, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ) else fallback


@never_cache
@require_GET
def author_detail(request, author_id):
    author = _public_author(author_id, request.user)
    books = _book_cards(_visible_books(request.user).filter(owner_id=author.pk)).order_by("-latest_done_at", "-pk")
    context = _pagination(books, request, 12)
    # 模板只收到署名、頭像與識別，不把會員物件的電子郵件、生日或帳戶資料放進 context。
    public_author = SimpleNamespace(pk=author.pk, author_name=author.author_name, avatar=author.avatar)
    journey = journey_context(request)
    followed = request.user.is_authenticated and AuthorFollow.objects.filter(user=request.user, author_id=author.pk).exists()
    return render(request, "books/author_detail.html", {
        **context, "profile_author": public_author, "author_books": context["page_obj"].object_list,
        "is_following": followed,
        "can_follow": request.user.pk != author.pk,
        **journey, "pagination_query": journey["journey_query"],
    })


@login_required
@require_POST
def set_author_follow(request, author_id):
    author = _public_author(author_id, request.user)
    if author.pk == request.user.pk:
        return api_error("self_follow", site_text("following.self_follow"), 400)
    state = request.POST.get("following")
    if state not in {"0", "1"}:
        return api_error("invalid_follow", site_text("following.invalid_follow"), 400)
    if state == "1":
        AuthorFollow.objects.get_or_create(user=request.user, author_id=author.pk)
    else:
        AuthorFollow.objects.filter(user=request.user, author_id=author.pk).delete()
    messages.success(request, site_text("following.followed" if state == "1" else "following.unfollowed"))
    return redirect(_destination(request, reverse("books:author_detail", args=[author.pk])))


@login_required
@never_cache
@require_GET
def following_authors(request):
    public_books = _visible_books(request.user).filter(owner_id=OuterRef("pk"))
    counts = public_books.order_by().values("owner_id").annotate(n=Count("pk")).values("n")
    authors = get_user_model().objects.filter(is_active=True, followers__user=request.user).only(
        "pk", "username", "pen_name",
    ).annotate(has_public_work=Exists(public_books), public_count=Subquery(counts)).filter(
        has_public_work=True,
    ).order_by("-followers__created_at", "-pk")
    context = _pagination(authors, request, 12)
    cards = [
        {"author": SimpleNamespace(pk=author.pk, author_name=author.author_name),
         "public_count": author.public_count}
        for author in context["page_obj"].object_list
    ]
    # 同樣不傳完整會員 model 給模板。
    context["page_obj"].object_list = cards
    return render(request, "books/following.html", {**context, "author_cards": cards, "pagination_query": ""})


def _update_books(user):
    bookmarks = BookBookmark.objects.filter(user=user, book_id=OuterRef("pk")).order_by()
    follows = AuthorFollow.objects.filter(user=user, author_id=OuterRef("owner_id")).order_by()
    seen = BookUpdateSeen.objects.filter(user=user, book_id=OuterRef("pk")).order_by()
    return _visible_books(user).annotate(
        bookmarked_at=Subquery(bookmarks.values("created_at")[:1], output_field=DateTimeField()),
        followed_at=Subquery(follows.values("created_at")[:1], output_field=DateTimeField()),
        checked_at=Subquery(seen.values("checked_at")[:1], output_field=DateTimeField()),
    ).filter(Q(bookmarked_at__isnull=False) | Q(followed_at__isnull=False)).annotate(
        tracking_started_at=Least(Coalesce("bookmarked_at", "followed_at"), Coalesce("followed_at", "bookmarked_at")),
    ).annotate(
        update_threshold=Greatest("tracking_started_at", Coalesce("checked_at", "tracking_started_at")),
    ).annotate(
        has_unseen_update=Case(When(latest_done_at__gt=F("update_threshold"), then=Value(True)),
                              default=Value(False), output_field=BooleanField()),
    )


@login_required
@never_cache
@require_GET
def book_updates(request):
    tab = "all" if request.GET.get("tab") == "all" else "new"
    books = _update_books(request.user)
    if tab == "new":
        books = books.filter(has_unseen_update=True)
    books = _book_cards(books).order_by("-latest_done_at", "-pk")
    context = _pagination(books, request, 20)
    # 閱讀網址使用目前完成章次；不能把章節原始 order 當成公開讀者章次。
    positions = Q(pk__in=[])
    targets = Q(pk__in=[])
    for book in context["page_obj"].object_list:
        positions |= Q(book_id=book.pk, order__lte=book.latest_chapter_order)
        targets |= Q(book_id=book.pk, order=book.latest_chapter_order)
    chapter_numbers = dict(Chapter.objects.published().filter(positions).order_by().values(
        "book_id",
    ).annotate(n=Count("pk"), target_count=Count("pk", filter=targets)).filter(
        target_count__gt=0,
    ).values_list("book_id", "n"))
    available_books = []
    for book in context["page_obj"].object_list:
        number = chapter_numbers.get(book.pk)
        if not number:
            continue
        book.latest_chapter_url = reverse("books:reader_chapter", args=[book.pk, number])
        available_books.append(book)
    context["page_obj"].object_list = available_books
    return render(request, "books/updates.html", {
        **context, "update_books": available_books, "updates_tab": tab,
        "pagination_query": "tab=" + tab,
    })


def _advance_seen(user, book_id, checked_at):
    """條件更新防止延遲送達的舊快照，把較新的查閱時間退回。"""
    seen, _ = BookUpdateSeen.objects.get_or_create(user=user, book_id=book_id, defaults={"checked_at": checked_at})
    BookUpdateSeen.objects.filter(pk=seen.pk, checked_at__lt=checked_at).update(checked_at=checked_at)


@login_required
@require_POST
def mark_update_seen(request, book_id):
    for attempt in range(4):
        try:
            with transaction.atomic():
                # 先以不改值的 UPDATE 鎖住會員列，再讀授權快照；同一會員的請求會依序處理。
                # 不改登入時間，也不觸發會員 save。
                member = get_user_model().objects.filter(pk=request.user.pk, is_active=True)
                if not member.update(last_login=F("last_login")):
                    raise Http404
                # 每次新交易都重查授權與完成時間；不沿用鎖定失敗前的快照。
                book = get_object_or_404(_update_books(request.user).only("pk"), pk=book_id)
                _advance_seen(request.user, book.pk, book.latest_done_at)
            break
        except OperationalError as error:
            if not is_lock_conflict(error):
                raise
            if attempt == 3:
                return api_error("updates_busy", site_text("following.busy"), 409)
            sleep((0.03, 0.06, 0.1)[attempt])
    messages.success(request, site_text("following.checked"))
    return redirect(_destination(request, reverse("books:book_updates")))
