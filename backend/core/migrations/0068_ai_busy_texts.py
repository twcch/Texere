"""補齊 AI 生成名額已滿的錯誤文案，保留既有自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "errors.ai_busy": ("AI 服務：全站生成名額已滿（HTTP 429）", "目前同時進行的 AI 任務較多，請稍候幾秒再試；這次沒有扣款。"),
    "errors.ai_busy_user": ("AI 服務：會員生成名額已滿（HTTP 429）", "你已有多個 AI 任務進行中，請等它們完成後再試；這次沒有扣款。"),
}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0067_siteconfiguration_activity_log_retention_days")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
