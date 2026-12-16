"""方案多一個「AI 擬提示不扣點」開關。（此欄位隨方案制在 0005 一併退場。）"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='plan',
            name='free_suggestions',
            field=models.BooleanField(default=False, verbose_name='AI 擬提示不扣點'),
        ),
    ]
