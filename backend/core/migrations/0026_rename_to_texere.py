"""站名由「織章 InkLoom」改為「綴章 Texere」。

網站文案與站名都以資料庫為準（core.texts.site_text 讀 SiteText，缺鍵才退回
core.defaults），所以只改程式裡的預設值不會反映到已經跑起來的站——既有的列要一起搬。

只把舊站名的字樣換成新的，不整列覆寫：營運端在後台改過的其他字句一個都不動。
"""

from django.db import migrations, models

# 舊 → 新；長的排前面，避免「織章 Inkloom」被拆成兩次替換
NAME_PAIRS = (
    ("織章 Inkloom", "綴章 Texere"),
    ("織章 InkLoom", "綴章 Texere"),
    ("INKLOOM", "TEXERE"),
    ("InkLoom", "Texere"),
    ("Inkloom", "Texere"),
    ("inkloom", "texere"),
    ("織章", "綴章"),
)


def _renamed(text: str) -> str:
    """把一段文字裡的舊站名字樣全部換成新的。"""
    for old, new in NAME_PAIRS:
        text = text.replace(old, new)
    return text


def rename(apps, schema_editor):
    """改寫既有文案的內容。只換仍停在舊預設值的那幾列，營運端改過的不動。"""
    SiteText = apps.get_model("core", "SiteText")
    updated = []
    for row in SiteText.objects.all():
        renamed = _renamed(row.text)
        if renamed != row.text:
            row.text = renamed
            updated.append(row)
    SiteText.objects.bulk_update(updated, ["text"])

    SiteConfiguration = apps.get_model("core", "SiteConfiguration")
    for config in SiteConfiguration.objects.all():
        config.site_name = _renamed(config.site_name)
        config.site_name_latin = _renamed(config.site_name_latin)
        config.save(update_fields=["site_name", "site_name_latin"])


def rename_back(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    SiteText = apps.get_model("core", "SiteText")
    updated = []
    for row in SiteText.objects.all():
        reverted = row.text.replace("綴章 Texere", "織章 Inkloom").replace(
            "TEXERE", "INKLOOM"
        ).replace("Texere", "InkLoom").replace("texere", "inkloom").replace("綴章", "織章")
        if reverted != row.text:
            row.text = reverted
            updated.append(row)
    SiteText.objects.bulk_update(updated, ["text"])

    SiteConfiguration = apps.get_model("core", "SiteConfiguration")
    SiteConfiguration.objects.filter(site_name="綴章").update(site_name="織章")
    SiteConfiguration.objects.filter(site_name_latin="TEXERE").update(site_name_latin="INKLOOM")


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0025_character_tab_rename'),
    ]

    operations = [
        migrations.AlterField(
            model_name='siteconfiguration',
            name='site_name',
            field=models.CharField(default='綴章', max_length=50, verbose_name='網站名稱'),
        ),
        migrations.AlterField(
            model_name='siteconfiguration',
            name='site_name_latin',
            field=models.CharField(default='TEXERE', max_length=50, verbose_name='網站英文名'),
        ),
        migrations.RunPython(rename, rename_back),
    ]
