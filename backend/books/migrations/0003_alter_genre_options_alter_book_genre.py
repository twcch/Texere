"""分類改成後台可排序：清單依 sort_order、同分再依名稱。"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0002_chapter_prior_status'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='genre',
            options={'ordering': ['sort_order', 'name'], 'verbose_name': '分類', 'verbose_name_plural': '分類'},
        ),
        migrations.AlterField(
            model_name='book',
            name='genre',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='books.genre', verbose_name='分類'),
        ),
    ]
