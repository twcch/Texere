"""移除本機模型：專案只接 OpenRouter，刪除模型 ID 以 local/ 開頭的模型列。

對話的「最後使用的模型」依既有外鍵設為空值，對話與訊息本身保留；生成與稽核紀錄靠名稱快照，不受影響。
"""
from django.db import migrations

LOCAL_PREFIX = "local/"


def remove_local_models(apps, schema_editor):
    LlmModel = apps.get_model("books", "LlmModel")
    LlmModel.objects.using(schema_editor.connection.alias).filter(openrouter_id__startswith=LOCAL_PREFIX).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0033_remove_paid_chapters_and_read_stats"),
        # 對話指向模型的外鍵要在遷移狀態裡，刪除模型列時才會依 SET_NULL 清掉引用。
        ("chat", "0002_conversation_book"),
    ]

    operations = [
        migrations.RunPython(remove_local_models, migrations.RunPython.noop),
    ]
