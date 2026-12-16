"""已移除的作品經營頁文案的凍結副本。

作品經營與閱讀統計已移除，這些文案不再併入 DEFAULT_SITE_TEXTS，也由 core.0082 從資料庫刪除。
只因既有遷移 core.0073_read_stats_texts 在新資料庫上仍會讀取這 9 則來補文案而保留；
內容必須維持當時的樣子，不得再增減或改寫。
"""
INSIGHT_SITE_TEXTS = {
    "insights.views_7d": ("作者統計：近 7 天閱讀欄", "近 7 天閱讀"),
    "insights.views_30d": ("作者統計：近 30 天閱讀欄", "近 30 天閱讀"),
    "insights.readers_30d": ("作者統計：近 30 天讀者欄", "近 30 天不重複讀者"),
    "insights.chapter_reads": ("作者統計：章節閱讀標題", "章節閱讀（近 30 天）"),
    "insights.chapter": ("作者統計：章節欄", "章節"),
    "insights.views": ("作者統計：閱讀次數欄", "閱讀次數"),
    "insights.unique_readers": ("作者統計：不重複讀者欄", "不重複讀者"),
    "insights.read_definition": ("作者統計：閱讀口徑", "閱讀次數為章節頁被開啟的次數，不含作者本人；不重複讀者以同一天的登入階段或網段加瀏覽器去重後逐日加總，不保存個人資料。從章節閱讀的逐章數字可以看出讀者在哪裡停下。"),
    "insights.no_reads": ("作者統計：沒有閱讀", "近 30 天沒有閱讀紀錄。"),
}
