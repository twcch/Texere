"""公開閱讀測試的明確發布 fixture；正式程式不得使用此捷徑。"""
from django.db.models import F

from .models import Chapter


def publish_chapters(chapters):
    """把指定完成章節的測試稿複製成發布快照，保留傳入物件與原更新時間。

    呼叫處必須明確指出需要已發布內容的 fixture；草稿不發布，沒有 signals 或
    全域 patch。這裡也保留刻意留白的舊測試樣本，發布服務本身另測空稿拒絕。
    """
    items = [chapters] if isinstance(chapters, Chapter) else list(chapters)
    completed = [chapter for chapter in items if chapter.status == Chapter.Status.DONE]
    Chapter.objects.filter(pk__in=[chapter.pk for chapter in completed]).update(
        published_at=F("updated_at"), published_title=F("title"), published_content=F("content"),
        published_word_count=F("word_count"), published_model_used_id=F("model_used_id"),
    )
    for chapter in completed:
        chapter.published_at = chapter.updated_at
        chapter.published_title = chapter.title
        chapter.published_content = chapter.content
        chapter.published_word_count = chapter.word_count
        chapter.published_model_used_id = chapter.model_used_id
    return chapters
