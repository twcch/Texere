"""章節版本加入編修工作階段與合併期限；既有版本不回填，永遠不會被合併。

工作階段欄位帶資料庫預設值：部署健康檢查失敗自動切回舊版時，舊程式寫入版本不會違反 NOT NULL。
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("books", "0021_journeys_inbox_setting_changes")]

    operations = [
        migrations.AddField(
            model_name="chapterrevision",
            name="edit_session",
            field=models.CharField(blank=True, db_default="", default="", editable=False, max_length=36,
                                   verbose_name="編修工作階段"),
        ),
        migrations.AddField(
            model_name="chapterrevision",
            name="coalesce_until",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="合併期限"),
        ),
    ]
