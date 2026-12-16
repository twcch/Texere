"""「我的書櫃」的自訂排序。

刻意**不**回填既有作品：全部留在預設的 0，排序就繼續照原本的「最近更新在前」。
會員第一次拖動時才會把整櫃寫成 1..n，自訂順序從那一刻起接管——
在那之前沒有人的書櫃順序會因為這次上線而變動。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0009_prop'),
    ]

    operations = [
        migrations.AddField(
            model_name='book',
            name='sort_order',
            field=models.PositiveIntegerField(default=0, help_text='作者在「我的書櫃」拖動排出來的順序，數字小的排前面；0 表示還沒排過，排在最前。', verbose_name='書櫃排序'),
        ),
    ]
