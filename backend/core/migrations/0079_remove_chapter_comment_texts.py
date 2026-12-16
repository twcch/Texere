"""清除已移除的章節留言文案，並改寫提到留言、仍是舊預設值的文字；後台自訂過的內容保留。

舊文字與新文字寫死在這裡而不是匯入 defaults，避免日後改預設值時改變這個遷移的語意。
"""
from django.core.cache import cache
from django.db import migrations
from django.db.models import Q

REPLACEMENTS = {
    "inbox.replies": (
        "章節留言與書評互動",
        "書評互動",
    ),
    "account.lifecycle_note": (
        "你可以下載自己的資料副本，或停用帳號。停用後作品、留言與書評都不再對外顯示，金幣、credit 與購買紀錄仍會保留。",
        "你可以下載自己的資料副本，或停用帳號。停用後作品與書評都不再對外顯示，金幣、credit 與購買紀錄仍會保留。",
    ),
    "account.export_help": (
        "包含帳號資料、作品與章節草稿、角色與物件、對話、書評、留言、閱讀紀錄與帳務流水；每 5 分鐘可下載一次。",
        "包含帳號資料、作品與章節草稿、角色與物件、對話、書評、閱讀紀錄與帳務流水；每 5 分鐘可下載一次。",
    ),
    "account.deactivate_lede": (
        "停用後會立即登出且無法再登入；你的作品、書評與留言都不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。"
        "日後要恢復使用，請透過人工核身聯絡站方。",
        "停用後會立即登出且無法再登入；你的作品與書評都不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。"
        "日後要恢復使用，請透過人工核身聯絡站方。",
    ),
    "account.avatar_help": (
        "JPEG、PNG 或 WebP，3 MB 以內、至少 64×64；系統裁成正方形並轉為 WebP。頭像會出現在作者頁與留言。",
        "JPEG、PNG 或 WebP，3 MB 以內、至少 64×64；系統裁成正方形並轉為 WebP。頭像會出現在作者頁與追蹤名單。",
    ),
    "email.digest_body": (
        "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新、留言或書評。\n前往收件匣查看：{url}\n\n"
        "不想再收到摘要時，可在收件匣的「來源設定」關閉。",
        "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新或書評。\n前往收件匣查看：{url}\n\n"
        "不想再收到摘要時，可在收件匣的「來源設定」關閉。",
    ),
}


def remove_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    manager.filter(Q(key__startswith="comment.") | Q(key="inbox.comments")).delete()
    for key, (old, new) in REPLACEMENTS.items():
        manager.filter(key=key, text=old).update(text=new)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0078_footer_column_texts"),
        ("books", "0031_remove_chapter_comments"),
    ]
    operations = [migrations.RunPython(remove_texts, migrations.RunPython.noop)]
