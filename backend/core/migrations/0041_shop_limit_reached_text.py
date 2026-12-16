"""金幣兌換：商品卡在購物車已達上限時的按鈕文案。

TEXTS 是 core.defaults 在此時的固定快照，只補缺、不覆寫後台已編輯的內容。
"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "shop.limit_reached": ("金幣兌換：購物車已達此商品上限的按鈕", "購物車已達此商品的數量上限"),
}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0040_credit_pack_copy"),
    ]

    operations = [
        migrations.RunPython(seed_texts, migrations.RunPython.noop),
    ]
