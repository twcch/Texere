"""加入欄位復原提示。既有站方自行撰寫的內容保持原樣。"""
from django.core.cache import cache
from django.db import migrations


PREVIOUS = {
    "studio.draft_hint": "未存妥的正文會在此瀏覽器暫存 24 小時。若使用共用裝置，可關閉並清除此章的暫存。",
    "studio.draft_enable": "在此裝置暫存未儲存的正文",
}


def seed(apps, schema_editor):
    from core.defaults import DEFAULT_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key in (
        *PREVIOUS, "gen.reservation_closed", "sample.conflict", "studio.field_conflict", "studio.field_found",
        "studio.field_select", "studio.field_current", "studio.field_order_changed", "studio.field_volume_changed",
    ):
        description, text = DEFAULT_SITE_TEXTS[key]
        values = {"description": description, "text": text}
        rows.get_or_create(key=key, defaults=values)
        if key in PREVIOUS:
            rows.filter(key=key, text=PREVIOUS[key]).update(**values)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0089_writing_reading_tools")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
