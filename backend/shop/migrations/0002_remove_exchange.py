"""移除金幣兌換：刪除商品、購物車、兌換訂單與訂單品項資料表，以及可授予的權限。

保留內容類型，既有的 Django 後台稽核紀錄（LogEntry）才不會被連帶刪除；活動紀錄同樣保留。
"""
from django.db import migrations


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(content_type__app_label="shop").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("shop", "0001_initial"),
    ]

    # 先刪引用者（品項、購物車），再刪訂單與商品。
    operations = [
        migrations.DeleteModel(name="OrderItem"),
        migrations.DeleteModel(name="CartItem"),
        migrations.DeleteModel(name="Order"),
        migrations.DeleteModel(name="Product"),
        migrations.DeleteModel(name="ProductCodeSequence"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
