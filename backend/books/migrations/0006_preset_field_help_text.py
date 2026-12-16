"""補上「停用預設欄位」的說明文字。

停用只影響之後才打開的空白編輯區，會員已經編好的內容不會被動到——
這件事不寫在後台欄位旁邊，營運端不敢按。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0005_prompt_preset_fields'),
    ]

    operations = [
        migrations.AlterField(
            model_name='promptpresetfield',
            name='is_active',
            field=models.BooleanField(default=True, help_text='停用後不再擺進空白的編輯區；會員已經編好的內容不受影響。', verbose_name='啟用'),
        ),
    ]
