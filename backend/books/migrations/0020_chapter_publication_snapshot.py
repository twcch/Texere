"""承接既有可讀章節；後續草稿與生成只更新作者稿，明確發布才替換讀者快照。"""
import django.db.models.deletion
from django.db import migrations, models


def preserve_existing_publications(apps, schema_editor):
    Chapter = apps.get_model("books", "Chapter")
    Revision = apps.get_model("books", "ChapterRevision")
    alias = schema_editor.connection.alias
    chapters = Chapter.objects.using(alias)
    # 私人作品同樣承接完成稿；是否公開仍由 Book.is_public 與年齡資格決定。
    chapters.filter(status="done").update(
        published_at=models.F("updated_at"), published_title=models.F("title"),
        published_content=models.F("content"), published_word_count=models.F("word_count"),
        published_model_used_id=models.F("model_used_id"),
    )
    # 重生成功前正文仍是原稿，但 model_used 已被 claim 換成新模型；版本保留原模型與章名。
    for chapter in chapters.filter(status="generating", prior_status="done").iterator(chunk_size=500):
        previous = Revision.objects.using(alias).filter(chapter_id=chapter.pk, status="done").order_by(
            "-created_at", "-pk",
        ).first()
        chapters.filter(pk=chapter.pk).update(
            published_at=previous.chapter_updated_at if previous else chapter.updated_at,
            published_title=previous.title if previous else chapter.title,
            published_content=previous.content if previous else chapter.content,
            published_word_count=previous.word_count if previous else chapter.word_count,
            # 缺少歷史版本時仍保留原正文，但 claim 上的新模型不能冒充原稿來源。
            published_model_used_id=previous.model_used_id if previous else None,
        )


class Migration(migrations.Migration):
    dependencies = [("books", "0019_book_cover_library")]

    operations = [
        migrations.AddField(
            model_name="chapter", name="published_at",
            field=models.DateTimeField(blank=True, db_index=True, editable=False, null=True, verbose_name="發布時間"),
        ),
        migrations.AddField(
            model_name="chapter", name="published_title",
            field=models.CharField(blank=True, default="", editable=False, max_length=100, verbose_name="發布章名"),
        ),
        migrations.AddField(
            model_name="chapter", name="published_content",
            field=models.TextField(blank=True, default="", editable=False, verbose_name="發布內文"),
        ),
        migrations.AddField(
            model_name="chapter", name="published_word_count",
            field=models.PositiveIntegerField(default=0, editable=False, verbose_name="發布字數"),
        ),
        migrations.AddField(
            model_name="chapter", name="published_model_used",
            field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="+", to="books.llmmodel", verbose_name="發布生成模型"),
        ),
        migrations.RunPython(preserve_existing_publications, migrations.RunPython.noop),
    ]
