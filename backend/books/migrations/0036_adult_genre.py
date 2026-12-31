"""既有站若已有分類清單，補上「18禁」；全新空庫留給 bootstrap 一次種齊。"""
from django.db import migrations

ADULT_GENRE_NAME = "18禁"


def add_adult_genre(apps, schema_editor):
    Genre = apps.get_model("books", "Genre")
    genres = Genre.objects.using(schema_editor.connection.alias)
    if not genres.exists():
        return
    if any("".join(name.split()) == ADULT_GENRE_NAME for name in genres.values_list("name", flat=True)):
        return
    last = genres.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0
    genres.create(name=ADULT_GENRE_NAME, is_age_restricted=True, is_active=True, sort_order=last + 1)


class Migration(migrations.Migration):
    dependencies = [("books", "0035_genre_style_samples")]
    operations = [migrations.RunPython(add_adult_genre, migrations.RunPython.noop)]
