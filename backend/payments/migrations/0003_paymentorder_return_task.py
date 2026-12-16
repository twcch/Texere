from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0002_coin_topups")]

    operations = [
        migrations.AddField(
            model_name="paymentorder", name="return_task",
            field=models.CharField(
                "補值來源", max_length=2048, blank=True, default="", editable=False,
                help_text="有時效且綁定會員的簽章來源；只含資源 ID，不含稿件或提示。",
            ),
        ),
    ]
