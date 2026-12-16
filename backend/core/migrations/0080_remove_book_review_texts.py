"""清除已移除的作品書評、收件匣互動來源與評分排行文案，並改寫提到書評、評分或回覆、仍是舊預設值的文字；後台自訂過的內容保留。

舊文字與新文字寫死在這裡而不是匯入 defaults，避免日後改預設值時改變這個遷移的語意。
"""
from django.core.cache import cache
from django.db import migrations
from django.db.models import Q

# `review.` 開頭的書評文案以外，只服務互動來源或評分排行的鍵。
REMOVED_KEYS = (
    "inbox.replies", "inbox.reviews", "inbox.review_replies", "catalog.rating", "catalog.rating_count", "insights.reviews",
)

REPLACEMENTS = {
    "account.lifecycle_note": (
        "你可以下載自己的資料副本，或停用帳號。停用後作品與書評都不再對外顯示，金幣、credit 與購買紀錄仍會保留。",
        "你可以下載自己的資料副本，或停用帳號。停用後作品不再對外顯示，金幣、credit 與購買紀錄仍會保留。",
    ),
    "account.export_help": (
        "包含帳號資料、作品與章節草稿、角色與物件、對話、書評、閱讀紀錄與帳務流水；每 5 分鐘可下載一次。",
        "包含帳號資料、作品與章節草稿、角色與物件、對話、閱讀紀錄與帳務流水；每 5 分鐘可下載一次。",
    ),
    "account.deactivate_lede": (
        "停用後會立即登出且無法再登入；你的作品與書評都不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。日後要恢復使用，請透過人工核身聯絡站方。",
        "停用後會立即登出且無法再登入；你的作品不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。日後要恢復使用，請透過人工核身聯絡站方。",
    ),
    "email.digest_body": (
        "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新或書評。\n前往收件匣查看：{url}\n\n不想再收到摘要時，可在收件匣的「來源設定」關閉。",
        "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新。\n前往收件匣查看：{url}\n\n不想再收到摘要時，可在收件匣的「來源設定」關閉。",
    ),
    "catalog.rankings_note": (
        "只統計作者仍啟用、目前公開且有完成章節的作品。收藏為啟用會員仍保留的收藏數；評分排除作者自評、停用會員及隱藏或刪除的書評。未有資料的作品顯示 0。",
        "只統計作者仍啟用、目前公開且有完成章節的作品。收藏為啟用會員仍保留的收藏數，沒有收藏的作品顯示 0。",
    ),
    "catalog.rankings_period_note": (
        "近 7 天與近 30 天依收藏／書評建立時間計算；不是閱讀次數或字數排行。",
        "近 7 天與近 30 天依收藏建立時間計算；不是閱讀次數或字數排行。",
    ),
    "insights.definition": (
        "收藏與書評計目前有效紀錄；同步閱讀會員計保存過完成章節進度的會員，不含作者與匿名讀者，並非瀏覽次數。成交及收益依購買當時快照計算，收益已扣成交稅額；作品刪除後，成交仍計入總收益。",
        "收藏計目前有效紀錄；同步閱讀會員計保存過完成章節進度的會員，不含作者與匿名讀者，並非瀏覽次數。成交及收益依購買當時快照計算，收益已扣成交稅額；作品刪除後，成交仍計入總收益。",
    ),
    "inbox.title": (
        "更新與回覆",
        "更新通知",
    ),
    "inbox.help": (
        "在這裡查看作品更新與收到的互動。通知不包含回覆正文，開啟時會再次檢查權限；查看更新不等於章節已讀。",
        "在這裡查看收藏作品與追蹤作者的新章節。開啟時會再次檢查權限；查看更新不等於章節已讀。",
    ),
    "inbox.empty": (
        "目前沒有尚未查看的更新或回覆。",
        "目前沒有尚未查看的更新。",
    ),
    "inbox.back": (
        "← 返回更新與回覆",
        "← 返回更新通知",
    ),
}


def remove_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    manager.filter(Q(key__startswith="review.") | Q(key__in=REMOVED_KEYS)).delete()
    for key, (old, new) in REPLACEMENTS.items():
        manager.filter(key=key, text=old).update(text=new)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0079_remove_chapter_comment_texts"),
        ("books", "0032_remove_book_reviews"),
    ]
    operations = [migrations.RunPython(remove_texts, migrations.RunPython.noop)]
