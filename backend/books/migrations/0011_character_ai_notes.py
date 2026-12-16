"""角色多了 AI 註記欄位：記錄他在故事裡已經發生的進程。

每次章節生成、重寫或擴寫成功後由 AI 檢查並增補，作者也可隨時手改；
內容會帶進後續章節生成，但「AI 補完提示」不會動它。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("books", "0010_book_sort_order"),
    ]

    operations = [
        migrations.AddField(
            model_name="character",
            name="ai_notes",
            field=models.TextField(
                blank=True,
                help_text=(
                    "每次章節生成、重寫或擴寫成功後，AI 都會檢查角色是否有新的進程，"
                    "必要時增補；作者也可隨時編輯。內容會帶入後續章節生成，"
                    "「AI 補完提示」不會改動此欄位。"
                ),
                verbose_name="AI 註記",
            ),
        ),
    ]
