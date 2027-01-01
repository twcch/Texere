"""模板標籤：後台可編輯的文案、數字格式與帶版本戳記的靜態檔網址。

`{% load sitetext %}` 之後就有 `{% t "key" %}`、`{{ n|kcomma }}`、
`{% static_v 'js/studio.js' %}` 可用。
"""
import hashlib
from pathlib import Path

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static as static_url

from core.media import cover_variants
from core.models import SiteText
from core.texts import format_site_text, request_site_texts

register = template.Library()


@register.simple_tag(name="t", takes_context=True)
def t(context, key, **kwargs):
    """讀取後台可編輯的網站文案：{% t "home.title" %}，支援具名佔位符。"""
    request = getattr(context, "request", None)
    if request is not None:
        texts = request_site_texts(request)
    else:
        # 純模板渲染沒有 HttpRequest。render_context 的作用域會隨著本次 render 結束。
        texts = context.render_context.get(t)
        if texts is None:
            context.render_context[t] = texts = SiteText.all_texts()
    return format_site_text(texts, key, **kwargs)


@register.filter(name="abs")
def abs_filter(value):
    """絕對值。點數流水的扣點存成負數，畫面上要顯示成正數再自己加減號。

    轉不成整數就原樣回傳——模板裡不該因為一個格式化 filter 而整頁掛掉。
    """
    try:
        return abs(int(value))
    except (TypeError, ValueError):
        return value


@register.filter(name="get_item")
def get_item(mapping, key):
    """從 dict 取值；模板語法不能用變數當鍵，統計明細依作品 ID 分組時需要它。"""
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter(name="kcomma")
def kcomma(value):
    """千分位逗號。zh-hant locale 的 THOUSAND_SEPARATOR 為空，humanize 的 intcomma
    在本專案語系下不會加逗號，因此一律用這個 filter 格式化數字。"""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return value


# 正式環境每個路徑只算一次雜湊；DEBUG 每次重算，改檔後重新整理就看得到新網址。
_STATIC_STAMPS: dict[str, str | None] = {}


def clear_static_version_cache() -> None:
    """清掉程序內的版本戳記快取（測試用；部署會重啟程序，不需要手動呼叫）。"""
    _STATIC_STAMPS.clear()


def _static_file(path: str) -> str | None:
    """找出靜態檔在磁碟上的位置：先問 finders，找不到再看 collectstatic 的產物。"""
    abs_path = finders.find(path)
    if not abs_path and settings.STATIC_ROOT:
        candidate = Path(settings.STATIC_ROOT) / path
        abs_path = str(candidate) if candidate.exists() else None
    return abs_path or None


def _static_stamp(path: str) -> str | None:
    """內容雜湊的前 12 位：內容相同就相同，不因部署取出時間或程序重啟而改變。

    網址只在內容真的變了才變，瀏覽器與 nginx 可以把帶戳記的網址當成不可變資源長期快取；
    改用 mtime 的話，每次部署重新取出檔案都會讓全站靜態檔失效一次。
    """
    abs_path = _static_file(path)
    if not abs_path:
        return None
    digest = hashlib.sha256()
    try:
        with open(abs_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()[:12]


@register.simple_tag(name="static_v")
def static_v(path):
    """帶版本戳記的靜態檔網址：檔案一改，網址就變，瀏覽器不會拿到舊的 CSS／JS。

    每頁會引用幾十個靜態檔（含每張作品卡的封面），正式環境不為每一次 render 重新
    找檔案與讀內容；找不到檔案時退回沒有戳記的網址。
    """
    url = static_url(path)
    if settings.DEBUG:
        stamp = _static_stamp(path)
    else:
        try:
            stamp = _STATIC_STAMPS[path]
        except KeyError:
            stamp = _STATIC_STAMPS[path] = _static_stamp(path)
    if not stamp:
        return url
    return f"{url}{'&' if '?' in url else '?'}v={stamp}"


@register.simple_tag
def uploaded_srcset(field):
    # 舊站未補齊縮圖時沿用原檔。模板不可在讀取頁面時解碼或寫入圖片。
    sources = [f"{field.storage.url(path)} {width}w" for width, path in cover_variants(field.name)
               if field.storage.exists(path)]
    return ", ".join([*sources, f"{field.url} 600w"]) if sources else ""
