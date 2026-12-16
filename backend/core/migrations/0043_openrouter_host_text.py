"""OpenRouter 位址主機白名單：被擋下時給會員看的錯誤文案。

TEXTS 是 core.defaults 在此時的固定快照，只補缺、不覆寫後台已編輯的內容。
"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "errors.llm_base_url_blocked": (
        "系統與錯誤訊息：OpenRouter 位址不在允許清單",
        "OpenRouter API 位址不在允許的主機清單，請至後台「全站設定」確認。",
    ),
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
        ("core", "0042_auth_throttle_text"),
    ]

    operations = [
        migrations.RunPython(seed_texts, migrations.RunPython.noop),
    ]
