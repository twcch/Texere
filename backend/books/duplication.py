"""把作者的小說本複製成獨立私人作品；不重跑 AI，也不搬動帳務或對話。"""
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import F, Prefetch

from core.texts import site_text

from .catalog_models import BookTagLink
from .models import Book, Chapter
from .sample_models import StyleSample

CHARACTER_FIELDS = ("role", "name", "summary", "profile", "ai_notes", "sort_order")
PROP_FIELDS = ("name", "summary", "profile", "sort_order")


class BookCopyBusy(Exception):
    """作品仍有章節在生成中，暫時無法取得完整副本。"""


def _copy_title(book):
    """在書名長度限制內附上副本編號，避開作者書櫃中已使用的名稱。"""
    titles = set(Book.objects.filter(owner_id=book.owner_id).values_list("title", flat=True))
    limit = Book._meta.get_field("title").max_length
    attempted = set()
    number = 1
    while True:
        key = "book.copy_suffix" if number == 1 else "book.copy_numbered_suffix"
        suffix = site_text(key, n=number)[:limit]
        title = book.title[:limit - len(suffix)] + suffix
        if title in attempted:
            # 文案漏掉 {n} 或長度截斷時，仍保證能產生不同名稱並保留資料庫長度限制。
            marker = f" {number}"
            title = title[:limit - len(marker)] + marker
        if title not in titles:
            return title
        attempted.add(title)
        number += 1


def _copy_details(pairs):
    """複製一批（來源, 副本）的提示詞細項，包含空白值與原本的排序；不論幾個對象都只寫入一次。"""
    rows = []
    for source, target in pairs:
        manager = target.prompt_details
        rows += [
            manager.model(
                **{manager.field.name: target},
                label=row.label,
                value=row.value,
                sort_order=row.sort_order,
            )
            for row in source.prompt_details.all()
        ]
    if rows:
        type(rows[0]).objects.bulk_create(rows)


def _copy_cast(relation, copied, fields, chapter_ids):
    """複製全部角色或物件，連同細項；出場章節改指向副本裡對應的那一章。"""
    model = relation.model
    sources = list(relation.prefetch_related(
        "prompt_details", Prefetch("chapters", queryset=Chapter.objects.only("pk")),
    ))
    targets = model.objects.bulk_create([
        model(book=copied, **{field: getattr(source, field) for field in fields}) for source in sources
    ])
    pairs = list(zip(sources, targets))
    _copy_details(pairs)
    through, owner = model.chapters.through, model._meta.model_name
    through.objects.bulk_create([
        through(**{f"{owner}_id": target.pk, "chapter_id": chapter_ids[chapter.pk]})
        for source, target in pairs for chapter in source.chapters.all()
        if chapter.pk in chapter_ids
    ])


def _lock_source(book) -> list:
    """鎖住來源作品與它的全部章節，回傳這些章節；有章節正在生成就不複製。

    先以不改值的 UPDATE 鎖住作品列，再重新讀取來源並鎖住全部章節，
    避免讀到一半遇到另一個請求改章節、重排或開始生成。這不會改動原書
    的排序或更新時間。
    """
    own_row = Book.objects.filter(pk=book.pk, owner_id=book.owner_id)
    if not own_row.update(sort_order=F("sort_order")):
        raise Book.DoesNotExist
    book.refresh_from_db()
    # 副本不帶發布版，發布內文就不必載入。
    chapters = list(
        book.chapters.select_for_update()
        .defer("published_content")
        .prefetch_related("prompt_details")
    )
    if any(chapter.status == Chapter.Status.GENERATING for chapter in chapters):
        raise BookCopyBusy
    return chapters


def _copy_book_row(book):
    """建立副本的作品列：設定照抄，但一律不公開，也還沒排進書櫃順序。"""
    return Book.objects.create(
        owner_id=book.owner_id,
        title=_copy_title(book),
        cover_key=book.cover_key,
        genre_id=book.genre_id,
        blurb=book.blurb,
        global_prompt=book.global_prompt,
        default_model_id=book.default_model_id,
        is_public=False,
        is_finished=book.is_finished,
        sort_order=0,
    )


def _copy_cover_image(book, copied) -> None:
    """副本有自己的檔案：原作之後換圖或移除，不會連帶讓副本失去封面。"""
    if not book.cover_image:
        return
    with book.cover_image.open("rb") as source:
        copied.cover_image.save(f"{copied.pk}.webp", ContentFile(source.read()), save=False)
    Book.objects.filter(pk=copied.pk).update(cover_image=copied.cover_image.name)


def _copy_tags(book, copied) -> None:
    BookTagLink.objects.bulk_create([
        BookTagLink(book=copied, tag_id=tag_id)
        for tag_id in book.tag_links.values_list("tag_id", flat=True)
    ])


def _copy_style_samples(book, copied) -> None:
    """參考範文連同停用的一起帶走；bulk_create 不經 save()，指紋照抄原稿。"""
    StyleSample.objects.bulk_create([
        StyleSample(
            book=copied, title=sample.title, focus=sample.focus, content=sample.content,
            is_active=sample.is_active, fingerprint=sample.fingerprint,
        )
        for sample in book.style_samples.all()
    ])


def _copy_chapters(chapters, copied) -> dict:
    """複製章節的草稿與細項，回傳「原章節 id → 副本章節 id」供角色與物件改指。"""
    targets = Chapter.objects.bulk_create([
        Chapter(
            book=copied,
            order=chapter.order,
            title=chapter.title,
            prompt=chapter.prompt,
            content=chapter.content,
            status=chapter.status,
            word_count=chapter.word_count,
            model_used_id=chapter.model_used_id,
        )
        for chapter in chapters
    ])
    pairs = list(zip(chapters, targets))
    _copy_details(pairs)
    return {source.pk: target.pk for source, target in pairs}


@transaction.atomic
def duplicate_book(book):
    """完整複製或整筆回滾；所有作品內的關聯都指向新建立的資料。"""
    chapters = _lock_source(book)
    copied = _copy_book_row(book)
    _copy_details([(book, copied)])
    _copy_cover_image(book, copied)
    _copy_tags(book, copied)
    _copy_style_samples(book, copied)
    chapter_ids = _copy_chapters(chapters, copied)
    _copy_cast(book.characters, copied, CHARACTER_FIELDS, chapter_ids)
    _copy_cast(book.props, copied, PROP_FIELDS, chapter_ids)
    return copied
