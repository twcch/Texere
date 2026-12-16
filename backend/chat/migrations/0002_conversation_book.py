"""對話可以帶一本作者自己的作品進來討論。"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0011_character_ai_notes'),
        ('chat', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='conversation',
            name='book',
            field=models.ForeignKey(blank=True, help_text='有值時，這則對話每次送出都會附上這本書當下的設定。', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='chat_conversations', to='books.book', verbose_name='帶進來討論的作品'),
        ),
    ]
