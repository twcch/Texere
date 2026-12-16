"""活動分類改名：原本的「方案與點數」改為「贊助禮包與點數」。

站上已經沒有月費方案，只剩一次性的贊助禮包，標籤要跟著實際商品走。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="activitylog",
            name="category",
            field=models.CharField(
                choices=[
                    ("auth", "登入與安全"),
                    ("account", "會員帳號"),
                    ("navigation", "頁面瀏覽"),
                    ("book", "作品與角色"),
                    ("chapter", "章節"),
                    ("memory", "記憶庫"),
                    ("ai", "AI 生成"),
                    ("billing", "贊助禮包與點數"),
                    ("admin", "後台操作"),
                    ("system", "系統事件"),
                    ("http", "其他請求"),
                ],
                db_index=True,
                max_length=20,
                verbose_name="分類",
            ),
        ),
    ]
