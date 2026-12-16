"""章節多一個「生成前狀態」欄位。

伺服器在串流途中被砍時，章節會永遠停在「生成中」；記下開始生成前的原狀態，
下次進工作台就能把這種殭屍狀態還原回去（見 books.utils.reset_stale_generating）。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='chapter',
            name='prior_status',
            field=models.CharField(blank=True, default='', editable=False, help_text='開始生成時的原狀態；伺服器中斷造成的殭屍「生成中」據此還原。', max_length=12, verbose_name='生成前狀態'),
        ),
    ]
