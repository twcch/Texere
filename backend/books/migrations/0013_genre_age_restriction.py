from django.db import migrations, models


def restrict_existing_genres(apps, schema_editor):
    Genre = apps.get_model("books", "Genre")
    ids = [
        pk for pk, name in Genre.objects.using(schema_editor.connection.alias).values_list("pk", "name")
        if "".join(name.split()) == "18禁"
    ]
    Genre.objects.using(schema_editor.connection.alias).filter(pk__in=ids).update(is_age_restricted=True)


class Migration(migrations.Migration):
    dependencies = [("books", "0012_chapter_revenue")]

    operations = [
        migrations.AddField(
            model_name="genre", name="is_age_restricted",
            field=models.BooleanField(
                "限年滿 20 歲", default=False,
                help_text="勾選後僅限已填生日且年滿 20 歲的會員瀏覽；18 禁分類一律套用此限制。",
            ),
        ),
        migrations.RunPython(restrict_existing_genres, migrations.RunPython.noop),
    ]
