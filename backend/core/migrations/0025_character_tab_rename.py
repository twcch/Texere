"""工作台角色分頁改名：主要角色設定 → 角色設定、主要角色名 → 角色名。

後台已經自己改過文案的就不動（只更新仍是舊預設值的那些），位置說明一併跟著改，
免得「網站文案」列表裡還找得到「主要角色區」這種對不上畫面的敘述。
"""
from django.core.cache import cache
from django.db import migrations

# key -> (舊位置說明, 新位置說明, 舊文字, 新文字)；文字為 None 表示這一則只改位置說明
RENAMES = {
    "studio.tab_characters": ("工作台：子選單－主要角色設定", "工作台：子選單－角色設定", "主要角色設定", "角色設定"),
    "studio.mains_title": ("工作台：主要角色區標題", "工作台：角色設定區標題", "主要角色設定", "角色設定"),
    "studio.main_name": ("工作台：主要角色名欄位", "工作台：角色名欄位", "主要角色名", "角色名"),
    "studio.mains_hint": ("工作台：主要角色區說明", "工作台：角色設定區說明", None, None),
    "studio.add_main": ("工作台：新增主要角色按鈕", "工作台：新增角色按鈕", None, None),
    # 這句指向的「主要角色」已經不是畫面上任何一個標籤了
    "errors.lead_exists": (
        "角色 API：已經有主角了",
        "角色 API：已經有主角了",
        "一部作品只能有一位主角，請先把原本的主角改成主要角色。",
        "一部作品只能有一位主角，請先把原本的主角改成一般角色。",
    ),
}


def apply(apps, schema_editor, *, reverse=False):
    """改名的實作，正反兩個方向共用一份。

    reverse=True 就把新舊值對調。只換仍停在舊值的那幾列，
    營運端已經改過的文案不動。
    """
    SiteText = apps.get_model("core", "SiteText")
    for key, (old_desc, new_desc, old_text, new_text) in RENAMES.items():
        if reverse:
            old_desc, new_desc, old_text, new_text = new_desc, old_desc, new_text, old_text
        SiteText.objects.filter(key=key, description=old_desc).update(description=new_desc)
        if old_text is not None:
            SiteText.objects.filter(key=key, text=old_text).update(text=new_text)
    cache.delete("core.site_texts")


def rename(apps, schema_editor):
    """套用改名。"""
    apply(apps, schema_editor)


def restore(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    apply(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0024_systemprompt"),
    ]

    operations = [
        migrations.RunPython(rename, restore),
    ]
