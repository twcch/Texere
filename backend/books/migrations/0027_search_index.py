"""原本在這裡建立全文搜尋表；改為直接查詢資料表後不再需要。保留檔案只為維持 migration 的相依順序。"""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0026_read_stats"),
        ("community", "0003_admin_field_labels"),
    ]
    operations = []
