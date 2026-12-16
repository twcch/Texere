"""作品標籤與作品封面從工作台頂列移到全局設定右欄，補上該區塊標題的可編輯文案；已存在的鍵不覆寫。

文字寫死在這裡而不是匯入 defaults，避免日後改預設值時改變這個遷移的語意。
"""
from django.core.cache import cache
from django.db import migrations

NEW_TEXTS = {
    "studio.book_extras_title": ("工作台：全局設定右欄－作品標籤與封面區標題", "作品展示"),
}


def add_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in NEW_TEXTS.items():
        manager.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0082_remove_coins_and_insights")]

    operations = [migrations.RunPython(add_texts, migrations.RunPython.noop)]
