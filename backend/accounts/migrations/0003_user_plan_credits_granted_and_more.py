"""記下「本期已發放的方案配額」與發放時間。

同一個計費週期只發一次、升級方案時只補差額，靠的就是這兩個欄位。
（隨方案制在 0005 一併退場。）
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0002_plan_free_suggestions'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='plan_credits_granted',
            field=models.PositiveIntegerField(default=0, help_text='本期內已入帳的方案配額上限；升級方案時僅補差額。', verbose_name='本期已發放配額'),
        ),
        migrations.AddField(
            model_name='user',
            name='plan_credits_granted_at',
            field=models.DateTimeField(blank=True, help_text='用於限制每個計費週期只發放一次方案配額。', null=True, verbose_name='本期配額發放時間'),
        ),
    ]
