"""OpenRouter API 位址的後台說明改為註明主機白名單；純 help_text，沒有資料表變更。"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0043_openrouter_host_text"),
    ]

    operations = [
        migrations.AlterField(
            model_name="siteconfiguration",
            name="openrouter_base_url",
            field=models.URLField(
                default="https://openrouter.ai/api/v1",
                help_text="一般不需修改。只接受 https 且主機在允許清單內的位址（預設 openrouter.ai），金鑰不會被送到其他主機。",
                verbose_name="OpenRouter API 位址",
            ),
        ),
    ]
