"""登入與邀請碼節流：連續失敗達上限時的提示文案。

TEXTS 是 core.defaults 在此時的固定快照，只補缺、不覆寫後台已編輯的內容。
"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "auth.too_many_attempts": ("登入／註冊：連續失敗達上限", "嘗試次數過多，請 15 分鐘後再試。"),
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
        ("core", "0041_shop_limit_reached_text"),
    ]

    operations = [
        migrations.RunPython(seed_texts, migrations.RunPython.noop),
    ]
