"""補上介面升級文案，保留所有既有自訂文字。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'ui.home_private_note': ('首頁：創作入口說明', '從私人草稿開始，準備好再公開。'),
 'ui.discover_kicker': ('首頁：公開作品區小標', '在故事之間，找到下一頁'),
 'ui.invitation_kicker': ('首頁：創作邀請小標', '你的故事，也值得被寫下'),
 'ui.invitation_title': ('首頁：創作邀請標題', '把靈感，留給下一章。'),
 'ui.invitation_body': ('首頁：創作邀請說明', '建立世界、整理角色，和 AI 一起把構想慢慢寫成作品。'),
 'ui.shelf_collection': ('公開書櫃：作品區標題', '所有公開作品'),
 'ui.work_count': ('書櫃：目前列表作品數（{n}）', '{n} 部作品'),
 'ui.library_lede': ('我的書櫃：頁首說明', '收好每一個構想，從上次停下的地方繼續寫。'),
 'ui.newbook_guide_title': ('新增作品：側欄標題', '一個書名，就是故事的起點。'),
 'ui.newbook_guide_body': ('新增作品：側欄說明', '先留下最初的構想。世界觀、角色和章節，都可以進入工作台後慢慢補上。'),
 'ui.auth_story_title': ('登入與註冊：品牌敘事標題', '為故事，留一張書桌。'),
 'ui.auth_story_body': ('登入與註冊：品牌敘事說明', '收好靈感、展開角色，讓每一次回到案頭，都能接著寫下去。')}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0047_birth_date_age_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
