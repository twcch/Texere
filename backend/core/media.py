"""會員上傳影像的驗證與正規化：只接受 JPEG／PNG／WebP，裁成固定比例並重新編碼成 WebP。

重新編碼同時丟掉 EXIF 與其他中繼資料，也保證存進 MEDIA_ROOT 的永遠是我們自己產生的影像檔，
不會有偽裝成圖片的 HTML 或腳本被瀏覽器當成網頁開啟。
"""
from io import BytesIO
from uuid import uuid4

from django.core.files.base import ContentFile
from django.db import DatabaseError, transaction
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 3 * 1024 * 1024
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
COVER_SIZE = (600, 900)
COVER_MIN_SIZE = (300, 450)
AVATAR_SIZE = (256, 256)
AVATAR_MIN_SIZE = (64, 64)


class MediaError(Exception):
    """code 對應 media.error_<code> 文案：too_large、invalid_image、too_small。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def process_image(uploaded, *, size: tuple, min_size: tuple) -> ContentFile:
    """驗證並把上傳檔轉成固定尺寸的 WebP；任何不是圖片的內容都在這裡擋下。"""
    if uploaded is None:
        raise MediaError("invalid_image")
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise MediaError("too_large")
    try:
        uploaded.seek(0)
        probe = Image.open(uploaded)
        probe.verify()
        uploaded.seek(0)
        image = Image.open(uploaded)
        image.load()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise MediaError("invalid_image") from exc
    if (image.format or "").upper() not in ALLOWED_FORMATS:
        raise MediaError("invalid_image")
    image = ImageOps.exif_transpose(image)
    if image.width < min_size[0] or image.height < min_size[1]:
        raise MediaError("too_small")
    if image.mode in ("RGBA", "LA", "P"):
        # 透明區域鋪白底，WebP 輸出一律不透明。
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image.convert("RGBA"), mask=image.convert("RGBA").split()[-1])
        image = background
    else:
        image = image.convert("RGB")
    fitted = ImageOps.fit(image, size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    buffer = BytesIO()
    fitted.save(buffer, "WEBP", quality=82, method=6)
    return ContentFile(buffer.getvalue(), name=f"{uuid4().hex}.webp")


def process_cover(uploaded) -> ContentFile:
    return process_image(uploaded, size=COVER_SIZE, min_size=COVER_MIN_SIZE)


def process_avatar(uploaded) -> ContentFile:
    return process_image(uploaded, size=AVATAR_SIZE, min_size=AVATAR_MIN_SIZE)


def delete_file(field_file) -> None:
    """換圖或移除時刪掉舊檔；檔案不在也不算錯。"""
    try:
        if field_file and field_file.name:
            field_file.storage.delete(field_file.name)
    except OSError:
        pass


def replace_image(instance, field_name, content, *, queryset):
    """以授權查詢重讀並替換圖片；提交後刪舊檔，資料庫失敗則清掉新檔。

    content=None 表示移除。只更新圖片欄位，不保存 instance 的其他舊欄位。
    呼叫端須在自己的最外層寫入交易使用，確保檔案與資料庫的提交時機一致。
    """
    field = instance._meta.get_field(field_name)
    storage = field.storage
    new_name = ""
    if content is not None:
        new_name = storage.save(field.generate_filename(instance, content.name), content)
    try:
        with transaction.atomic(using=queryset.db, durable=True):
            current = queryset.select_for_update().only(field_name).get(pk=instance.pk)
            old_file = getattr(current, field_name)
            if not queryset.filter(pk=instance.pk, **{field_name: old_file.name}).update(**{field_name: new_name}):
                raise DatabaseError("圖片已更新，請重新操作。")
            if old_file and old_file.name != new_name:
                transaction.on_commit(lambda: delete_file(old_file), using=queryset.db, robust=True)
    except Exception:
        if new_name:
            # 不使用 FieldFile.save()，避免原物件與舊檔共用同一個可變的 name。
            delete_file(field.attr_class(instance, field, new_name))
        raise
    setattr(instance, field_name, new_name)
