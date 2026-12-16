"""AI 擬提示改成「依實際產出字數計費、用作品自己選的模型」。

全站設定裡那組固定費用與指定模型從此沒有用處，一併移除，免得後台留著兩個
改了也不會生效的欄位。
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0020_ai_fill_blank_hint'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='siteconfiguration',
            name='suggest_cost',
        ),
        migrations.RemoveField(
            model_name='siteconfiguration',
            name='suggest_model',
        ),
    ]
