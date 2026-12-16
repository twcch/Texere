"""關站維護開關與維護頁文案。"""
from django.core.cache import cache
from django.db import migrations, models

TEXTS = {
    "maintenance.kicker": ("維護頁：頂部小標", "暫停服務"),
    "maintenance.title": ("維護頁：主標題", "網站維護中"),
    "maintenance.body": (
        "維護頁：說明",
        "我們正在整理書房，稍後再回來。若你是管理員，請直接登入以繼續使用。",
    ),
    "maintenance.login": ("維護頁：登入按鈕", "管理員登入"),
    "maintenance.no_permission": (
        "維護頁：已登入但無權限的提示",
        "目前登入的帳號沒有管理權限，維護期間暫時無法使用。",
    ),
    "maintenance.logout": ("維護頁：登出按鈕", "登出"),
}


def add_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )
    cache.delete("core.site_texts")
    cache.delete("core.site_configuration")


def remove_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")
    cache.delete("core.site_configuration")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0026_rename_to_texere"),
    ]

    operations = [
        migrations.AddField(
            model_name="siteconfiguration",
            name="maintenance_mode",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "開啟後，前台所有頁面與 API 都改顯示「網站維護中」，並提示訪客登入；"
                    "只有具後台權限（staff）的帳號登入後才能正常使用。後台本身不受影響。"
                ),
                verbose_name="關站維護中",
            ),
        ),
        migrations.RunPython(add_texts, remove_texts),
    ]
