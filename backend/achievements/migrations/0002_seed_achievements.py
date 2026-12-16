from django.db import migrations


def seed_achievements(apps, schema_editor):
    database = schema_editor.connection.alias
    Achievement = apps.get_model("achievements", "Achievement")
    Rule = apps.get_model("achievements", "AchievementRule")
    seeds = [
        ("first-topic", "初次發帖", "在開放的社群版區發表第一篇主題。", "✍", "coral", 10, "forum_topics"),
        ("first-reply", "首次回覆", "在公開主題留下第一則回覆。", "↗", "navy", 10, "forum_replies"),
        ("first-like", "首次獲讚", "主題首次獲得其他會員的讚。", "♥", "coral", 20, "forum_likes_received"),
        ("first-public-book", "公開新作", "讓第一部作品與讀者見面。", "◇", "gold", 20, "books_public"),
        ("first-chapter", "完成第一章", "保存第一個已完成章節。", "✦", "green", 20, "chapters_done"),
        ("first-bookmark", "開始收藏", "收藏第一部目前可以閱讀的作品。", "▣", "violet", 10, "bookmarks"),
    ]
    for order, (code, name, description, symbol, color, points, metric) in enumerate(seeds, 1):
        achievement, created = Achievement.objects.using(database).get_or_create(code=code, defaults={
            "name": name, "description": description, "badge_symbol": symbol,
            "badge_color": color, "points": points, "sort_order": order * 10,
        })
        if created:
            Rule.objects.using(database).create(achievement=achievement, metric=metric, threshold=1)


class Migration(migrations.Migration):
    dependencies = [("achievements", "0001_initial")]
    operations = [migrations.RunPython(seed_achievements, migrations.RunPython.noop)]
