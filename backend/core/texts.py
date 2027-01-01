"""網站文案的執行期讀取：後台資料優先，缺鍵時退回程式內建的預設值。

模板走 `{% t "key" %}`（見 core.templatetags.sitetext），Python 這一側走 site_text()。
兩條路最後都到這裡，所以文案只有一個真相來源。
"""
from .defaults import DEFAULT_SITE_TEXTS
from .models import SiteText


def request_site_texts(request):
    """同一次請求的模板與聊天視窗共用一份唯讀文案，下一次請求再檢查版本。"""
    if not hasattr(request, "_texere_site_texts"):
        request._texere_site_texts = SiteText.all_texts()
    return request._texere_site_texts


def site_text(key: str, **kwargs) -> str:
    return format_site_text(SiteText.all_texts(), key, **kwargs)


def format_site_text(texts, key: str, /, **kwargs) -> str:
    """取一段文案，並以具名參數填入其中的花括號佔位符。

    找不到 key 時回傳 key 本身而不是空字串：畫面上出現 `chat.title` 這種字樣，
    一眼就知道是漏了哪一則文案；回空白則會變成一塊查不出原因的空洞。
    """
    value = texts.get(key)
    if value is None:
        value = DEFAULT_SITE_TEXTS.get(key, ("", key))[1]
    if kwargs:
        try:
            value = value.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass  # 後台文案的佔位符寫錯時，寧可原樣呈現也不要整頁掛掉
    return value
