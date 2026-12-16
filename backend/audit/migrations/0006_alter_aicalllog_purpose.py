"""AI 呼叫記錄的用途清單補上「AI 更新角色進程註記」。

這個呼叫接在章節生成成功之後，用同一顆模型跑，但不另外扣點——
獨立成一種用途，帳才對得起來。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0005_alter_aicalllog_purpose"),
    ]

    operations = [
        migrations.AlterField(
            model_name="aicalllog",
            name="purpose",
            field=models.CharField(
                choices=[
                    ("chapter_generation", "章節生成"),
                    ("chapter_expansion", "章節擴寫"),
                    ("character_ai_notes", "AI 更新角色進程註記"),
                    ("book_prompt_fill", "AI 補全局提示"),
                    ("character_prompt_fill", "AI 補角色設定"),
                    ("prop_prompt_fill", "AI 補物件設定"),
                    ("chapter_prompt_fill", "AI 擬章節提示"),
                    ("chat", "AI 對話"),
                    ("other", "其他"),
                ],
                db_index=True,
                default="other",
                max_length=32,
                verbose_name="用途",
            ),
        ),
    ]
