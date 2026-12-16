"""角色多了「出現的章節」：只有勾選的章節會把這個角色帶進提示。

留白視為全書都在，既有作品不必回頭一一補勾。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0006_preset_field_help_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='character',
            name='chapters',
            field=models.ManyToManyField(blank=True, help_text='只有勾選的章節會帶上這個角色。留白表示全書都在。主角不適用，每一章都會帶。', related_name='characters', to='books.chapter', verbose_name='出現的章節'),
        ),
    ]
