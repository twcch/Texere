"""清除已移除功能的文案，保留其他頁面的自訂內容。"""
from django.db import migrations
from django.db.models import Q


def remove_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    manager = SiteText.objects.using(schema_editor.connection.alias)
    manager.filter(
        Q(key__startswith="community.") | Q(key__startswith="achievements.")
        | Q(key__in=[
            "nav.community", "nav.achievements", "nav.my_badges", "nav.community_mine",
            "nav.community_notifications", "nav.community_profile", "inbox.community",
            "seo.community_description", "seo.profile_description", "seo.achievements_description",
        ]),
    ).delete()
    replacements = {
        "email.digest_body": (
            "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新、留言、書評或社群通知。\n前往收件匣查看：{url}\n\n不想再收到摘要時，可在收件匣的「來源設定」關閉。",
            "{username} 你好，\n\n你在{site}有 {n} 則尚未查看的作品更新、留言或書評。\n前往收件匣查看：{url}\n\n不想再收到摘要時，可在收件匣的「來源設定」關閉。",
        ),
        "account.avatar_help": (
            "JPEG、PNG 或 WebP，3 MB 以內、至少 64×64；系統裁成正方形並轉為 WebP。頭像會出現在作者頁、社群與留言。",
            "JPEG、PNG 或 WebP，3 MB 以內、至少 64×64；系統裁成正方形並轉為 WebP。頭像會出現在作者頁與留言。",
        ),
        "account.deactivate_lede": (
            "停用後會立即登出且無法再登入；你的作品、書評、留言與社群內容都不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。日後要恢復使用，請透過人工核身聯絡站方。",
            "停用後會立即登出且無法再登入；你的作品、書評與留言都不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。日後要恢復使用，請透過人工核身聯絡站方。",
        ),
    }
    for key, (old, new) in replacements.items():
        manager.filter(key=key, text=old).update(text=new)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0074_media_texts"),
        ("books", "0029_remove_community_integration"),
        ("achievements", "0003_remove_achievements"),
    ]
    operations = [migrations.RunPython(remove_texts, migrations.RunPython.noop)]
