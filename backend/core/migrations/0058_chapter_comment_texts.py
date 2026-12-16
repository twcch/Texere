"""新增章節留言、回覆、檢舉與作者隱藏文案，保留後台自訂值。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'comment.title': ('章節留言：頁面標題', '章節留言'),
 'comment.lede': ('章節留言：說明', '和其他讀者聊聊這一章。請避免透露後續劇情，也請尊重作者與其他讀者。'),
 'comment.back': ('章節留言：返回閱讀', '返回本章閱讀'),
 'comment.count': ('章節留言：留言總數（{n}）', '{n} 則留言'),
 'comment.entry_title': ('章節留言：閱讀頁入口標題', '章節留言'),
 'comment.entry_link': ('章節留言：閱讀頁入口按鈕', '查看並參與留言'),
 'comment.write': ('章節留言：發表區標題', '發表留言'),
 'comment.body': ('章節留言：留言欄位', '留言內容'),
 'comment.reply_body': ('章節留言：回覆欄位', '回覆內容'),
 'comment.reason': ('章節留言：檢舉原因欄位', '檢舉原因'),
 'comment.plain_text': ('章節留言：純文字說明', '以純文字發表，最多 1,000 字。請避免透露個人資料；討論劇情時，也請留意其他讀者的閱讀進度。'),
 'comment.submit': ('章節留言：送出按鈕', '送出留言'),
 'comment.login': ('章節留言：登入按鈕', '登入後留言'),
 'comment.empty': ('章節留言：空狀態', '還沒有留言，來留下第一則吧。'),
 'comment.author_tag': ('章節留言：作品作者標示', '作者'),
 'comment.author_hidden_note': ('章節留言：作者隱藏提示', '你已隱藏這則留言，其他讀者看不到。'),
 'comment.reply': ('章節留言：回覆展開', '回覆'),
 'comment.reply_submit': ('章節留言：送出回覆', '送出回覆'),
 'comment.all_replies': ('章節留言：全部回覆入口（{n}）', '查看全部 {n} 則回覆'),
 'comment.replies_title': ('章節留言：回覆頁標題', '留言回覆'),
 'comment.replies_empty': ('章節留言：回覆空狀態', '目前沒有公開的回覆。'),
 'comment.replies_back': ('章節留言：回覆頁返回', '返回章節留言'),
 'comment.replies_reply': ('章節留言：回覆頁回覆入口', '回到留言列表回覆'),
 'comment.report': ('章節留言：檢舉展開', '檢舉'),
 'comment.report_submit': ('章節留言：送出檢舉', '送出檢舉'),
 'comment.reported': ('章節留言：已檢舉標示', '已送出檢舉'),
 'comment.delete': ('章節留言：刪除展開', '刪除我的留言'),
 'comment.delete_help': ('章節留言：刪除說明', '刪除後其他讀者不再看到這則留言，底下的回覆也會一併隱藏。'),
 'comment.delete_confirm': ('章節留言：確認刪除', '確認刪除'),
 'comment.hide': ('章節留言：作者隱藏按鈕', '隱藏這則留言'),
 'comment.restore': ('章節留言：作者恢復按鈕', '恢復顯示'),
 'comment.inbox_title': ('章節留言：收到的留言標題與導覽', '收到的留言'),
 'comment.inbox_lede': ('章節留言：收到的留言說明', '讀者在你公開作品的完成章節留下的最新留言與回覆。你隱藏的留言也會保留在這裡，可前往章節恢復顯示。'),
 'comment.inbox_empty': ('章節留言：收到的留言空狀態', '目前還沒有讀者留言。'),
 'comment.inbox_open': ('章節留言：前往章節留言', '前往章節留言'),
 'comment.inbox_reply_tag': ('章節留言：回覆標示', '回覆'),
 'comment.inbox_hidden_tag': ('章節留言：已隱藏標示', '已隱藏'),
 'comment.pagination': ('章節留言：分頁標籤', '留言分頁'),
 'comment.previous': ('章節留言：上一頁', '上一頁'),
 'comment.next': ('章節留言：下一頁', '下一頁'),
 'comment.locked_title': ('章節留言：付費章節標題', '購買本章後才能查看留言'),
 'comment.locked_back': ('章節留言：付費章節返回', '回到本章'),
 'comment.saved': ('章節留言：發表成功', '留言已送出。'),
 'comment.reply_saved': ('章節留言：回覆成功', '回覆已送出。'),
 'comment.report_saved': ('章節留言：檢舉成功', '檢舉已送出，管理員會進行處理。'),
 'comment.deleted': ('章節留言：刪除成功', '留言已刪除。'),
 'comment.author_hidden': ('章節留言：作者隱藏成功', '已隱藏這則留言。'),
 'comment.author_restored': ('章節留言：作者恢復成功', '已恢復這則留言。'),
 'comment.error_login': ('章節留言：需要登入', '請登入後再發表留言。'),
 'comment.error_locked': ('章節留言：付費章節未購買', '這是付費章節，購買後才能查看留言與參與討論。'),
 'comment.error_empty': ('章節留言：內容空白', '請填寫內容。'),
 'comment.error_too_long': ('章節留言：超長內容', '內容超過允許長度，請縮短後再送出；原稿已保留。'),
 'comment.error_invalid': ('章節留言：不支援的字元', '內容含有不支援的控制字元，請移除後再送出；原稿已保留。'),
 'comment.error_conflict': ('章節留言：識別碼或內容衝突', '送出識別碼已用於其他內容，或這則留言剛被更動。原稿已保留，請重新載入頁面後再送出。'),
 'comment.error_gone': ('章節留言：留言已不存在', '這則留言已被刪除或隱藏，無法再次送出。原稿已保留，請重新載入頁面。'),
 'comment.error_hidden': ('章節留言：留言已隱藏', '這則留言已被隱藏，無法自行刪除。'),
 'comment.error_cooldown': ('章節留言：節流', '送出太頻繁，請保留原稿，稍候再試。'),
 'comment.error_busy': ('章節留言：忙碌', '目前暫時無法儲存，原稿與識別碼已保留，請稍後重試。'),
 'comment.error_request_key': ('章節留言：無效識別碼', '送出識別碼無效，請重新載入頁面。'),
 'comment.error_action': ('章節留言：無效操作', '請選擇有效的操作。')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0057_reader_engagement_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
