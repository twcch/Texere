import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0039_published_card_index"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReadingActivity",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("day", models.DateField()),
                ("chapter", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="reading_activity", to="books.chapter",
                )),
                ("user", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="reading_activity", to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                "verbose_name": "每日閱讀紀錄", "verbose_name_plural": "每日閱讀紀錄",
                "constraints": [models.UniqueConstraint(fields=("user", "day", "chapter"), name="daily_reader_chapter")],
            },
        ),
    ]
