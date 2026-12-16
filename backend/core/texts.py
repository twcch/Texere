"""網站文案的執行期讀取：後台資料優先，缺鍵時退回程式內建的預設值。

模板走 `{% t "key" %}`（見 core.templatetags.sitetext），Python 這一側走 site_text()。
兩條路最後都到這裡，所以文案只有一個真相來源。
"""
from .defaults import DEFAULT_SITE_TEXTS
from .models import SiteText


def site_text(key: str, **kwargs) -> str:
    """取一段文案，並以具名參數填入其中的花括號佔位符。

    找不到 key 時回傳 key 本身而不是空字串：畫面上出現 `chat.title` 這種字樣，
    一眼就知道是漏了哪一則文案；回空白則會變成一塊查不出原因的空洞。
    """
    texts = SiteText.all_texts()
    value = texts.get(key)
    if value is None:
        value = DEFAULT_SITE_TEXTS.get(key, ("", key))[1]
    if kwargs:
        try:
            value = value.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass  # 後台文案的佔位符寫錯時，寧可原樣呈現也不要整頁掛掉
    return value
