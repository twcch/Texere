"""新作品預設為私人。

只改預設值，既有作品的公開狀態原封不動——寫到想見人再自己按公開。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0007_character_chapters'),
    ]

    operations = [
        migrations.AlterField(
            model_name='book',
            name='is_public',
            field=models.BooleanField(default=False, help_text='新作品預設私人，寫到想見人再公開。', verbose_name='公開'),
        ),
    ]
