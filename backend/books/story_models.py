"""作品私有的長篇筆記、角色關係與每日存稿統計。"""
from django.db import models
from django.utils import timezone


class StoryThread(models.Model):
    book = models.ForeignKey("books.Book", related_name="threads", on_delete=models.CASCADE)
    chapter = models.ForeignKey("books.Chapter", null=True, blank=True, on_delete=models.SET_NULL)
    text = models.CharField("伏筆", max_length=400)
    resolved = models.BooleanField("已回收", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["resolved", "-pk"]
        constraints = [models.UniqueConstraint(fields=["book", "text"], name="book_thread_unique")]


class CharacterLink(models.Model):
    source = models.ForeignKey("books.Character", related_name="outgoing_links", on_delete=models.CASCADE)
    target = models.ForeignKey("books.Character", related_name="incoming_links", on_delete=models.CASCADE)
    label = models.CharField("關係", max_length=40)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["source", "target"], name="single_character_link"),
            models.CheckConstraint(condition=~models.Q(source=models.F("target")), name="link_other_character"),
        ]


class WritingDay(models.Model):
    book = models.ForeignKey("books.Book", related_name="writing_days", on_delete=models.CASCADE)
    date = models.DateField("日期")
    words = models.PositiveIntegerField("新增字數", default=0)
    goal = models.PositiveIntegerField("當日目標")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["book", "date"], name="daily_writing_unique")]

    @classmethod
    def record(cls, chapter, previous_count):
        """與正文同一個寫入交易。只計手動存檔的正增量，保留當天目標。"""
        delta = chapter.word_count - previous_count
        if delta > 0:
            day, _ = cls.objects.get_or_create(
                book_id=chapter.book_id, date=timezone.localdate(), defaults={"goal": chapter.book.daily_goal},
            )
            cls.objects.filter(pk=day.pk).update(words=models.F("words") + delta)


class StoryRun(models.Model):
    """同作品同工具只保留最近一次結果。改寫僅保留識別，選段和建議不另存。"""
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="story_runs")
    purpose = models.CharField(max_length=24)
    serial = models.UUIDField()
    report = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["book", "purpose"], name="latest_story_run")]
