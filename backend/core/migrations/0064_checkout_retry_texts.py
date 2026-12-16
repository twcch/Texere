"""補齊兌換重試文案，保留既有自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "shop.checkout_preserved": ("兌換重試：保留備註", "備註已保留。請確認目前的商品、合計與餘額後，再送出一次。"),
    "shop.checkout_review_note": ("兌換重試：檢查備註", "檢查保留的備註"),
    "shop.checkout_conflict": ("兌換重試：送出衝突", "這次送出遇到衝突，請確認下方內容後再試。若訂單已成立，重試會回到原訂單。"),
}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0063_journeys_inbox_settings_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
