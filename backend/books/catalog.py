"""作品標籤的作者編輯，以及公開探索共用的標籤整理與預取。"""
import unicodedata

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.db.models import Prefetch, prefetch_related_objects
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from audit.services import set_audit_context
from core.db_errors import is_lock_conflict
from core.texts import site_text

from .catalog_models import MAX_BOOK_TAGS, BookTag, BookTagLink, normalize_tag_name
from .models import Book
from .utils import own_book

# 書卡、作品介紹與閱讀頁只需作品外觀與公開署名，不載入全局提示或作者私人資料。
BOOK_CARD_FIELDS = (
    "pk", "title", "blurb", "owner_id", "genre_id", "is_public", "is_finished",
    "created_at", "updated_at",
    "cover_key", "default_cover_key", "cover_image",
    "owner__id", "owner__username", "owner__pen_name", "owner__is_active",
    "genre__id", "genre__name", "genre__is_age_restricted",
)


def normalize_tag_filter(raw):
    """搜尋名稱採與作者標籤相同的 Unicode／大小寫整理。"""
    return unicodedata.normalize("NFKC", str(raw)).strip().casefold()


def public_book_cards(user):
    """首頁與公開書櫃共用的書卡，作者只取公開署名、頭像及啟用狀態。"""
    return (
        Book.objects.listed_for(user).with_published_stats().with_discovery_date()
        .select_related("owner", "genre").only(*BOOK_CARD_FIELDS, "owner__avatar")
    )


def prefetch_public_tags(books, user):
    """分頁後批次取標籤，沿用書列的完成章節統計，不重查章節。"""
    books = list(books)
    eligible = []
    for book in books:
        # 公開呼叫端使用 with_published_stats；沒有統計的書列預設不公開標籤。
        if getattr(book, "_done_count", 0) > 0:
            eligible.append(book)
        else:
            book.public_tag_links = []
    # 同樣限制權限子查詢的範圍，避免 SQLite 為每一頁先列舉全站公開作品。
    public_books = Book.objects.for_age(user).filter(
        pk__in=[book.pk for book in eligible], is_public=True, owner__is_active=True,
    )
    links = BookTagLink.objects.filter(book_id__in=public_books.values("pk")).select_related("tag")
    prefetch_related_objects(eligible, Prefetch("tag_links", queryset=links, to_attr="public_tag_links"))
    return books


class BookTagsForm(forms.Form):
    tags = forms.CharField(required=False, strip=False, widget=forms.Textarea(attrs={"rows": 4, "class": "input"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tags"].label = site_text("catalog.tags_label")
        self.fields["tags"].help_text = site_text("catalog.tags_help")

    def clean_tags(self):
        names = []
        # NFKC 先把全形逗號轉為半形，再分隔；驗證逐項超限，不截斷。
        raw = unicodedata.normalize("NFKC", self.cleaned_data["tags"])
        for part in raw.split(","):
            if not part.strip():
                continue
            try:
                name = normalize_tag_name(part)
            except ValidationError as exc:
                # 指出是哪一個標籤不合規則；控制字元換成替代符號，過長的只顯示開頭。
                shown = "".join("�" if unicodedata.category(ch) == "Cc" else ch for ch in part.strip())
                shown = shown if len(shown) <= 24 else shown[:24] + "…"
                raise ValidationError(site_text("catalog.tags_invalid_item", tag=shown)) from exc
            if name not in names:
                names.append(name)
        if len(names) > MAX_BOOK_TAGS:
            raise ValidationError(site_text("catalog.tags_too_many"))
        return names


def _replace_tags(book, names):
    """在已取寫鎖的交易內批次更新差集。names 已由表單正規化、驗證並去重。"""
    linked = dict(book.tag_links.order_by().values_list("tag__name", "tag_id"))
    removed = linked.keys() - set(names)
    if removed:
        book.tag_links.filter(tag_id__in=[linked[name] for name in removed]).delete()
    added = [name for name in names if name not in linked]
    if not added:
        return
    tags = BookTag.objects.in_bulk(added, field_name="name")
    # SQLite 的 IMMEDIATE 交易避免查詢和建立之間插入同名標籤。
    missing = [BookTag(name=name) for name in added if name not in tags]
    if missing:
        BookTag.objects.bulk_create(missing)
        if missing[0].pk is None:  # 舊版 SQLite 不回傳批次新增的主鍵。
            tags = BookTag.objects.in_bulk(added, field_name="name")
        else:
            tags.update((tag.name, tag) for tag in missing)
    BookTagLink.objects.bulk_create([BookTagLink(book=book, tag=tags[name]) for name in added])


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_tags(request, book_id):
    book = own_book(request, book_id)
    if request.method == "POST":
        form = BookTagsForm(request.POST)
    else:
        names = book.tag_links.values_list("tag__name", flat=True)
        form = BookTagsForm(initial={"tags": "，".join(names)})
    status = 200
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                # 取得寫入權後再確認作品歸屬與年齡分級。
                book = own_book(request, book_id)
                tags = form.cleaned_data["tags"]
                _replace_tags(book, tags)
        except OperationalError as exc:
            if not is_lock_conflict(exc):
                raise
            form.add_error(None, site_text("catalog.tags_busy"))
            status = 409
        else:
            set_audit_context(request, action="book.tags_updated", target_type="book", target_id=book.pk,
                              target_repr=f"作品 #{book.pk}", details={"tag_count": len(tags)})
            messages.success(request, site_text("catalog.tags_saved"))
            return redirect("books:book_tags", book_id=book.pk)
    return render(request, "books/tags.html", {"book": book, "form": form}, status=status)
