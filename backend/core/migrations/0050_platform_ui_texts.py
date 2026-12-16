"""補上小說平台首頁與作品卡文案，保留管理員自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'platform.nav_home': ('導覽：首頁', '首頁'),
 'platform.nav_discover': ('導覽：探索', '探索作品'),
 'platform.search': ('導覽：搜尋提示', '搜尋作品或作者'),
 'platform.creator': ('平台：創作入口', '創作中心'),
 'platform.spotlight': ('首頁：橫幅導覽', '故事特輯'),
 'platform.hero_kicker': ('首頁：閱讀橫幅小標', 'READ A LITTLE  DREAM A LOT'),
 'platform.hero_title': ('首頁：閱讀橫幅標題', '翻開故事的另一面'),
 'platform.hero_body': ('首頁：閱讀橫幅說明', '在每一頁裡，遇見另一個世界。'),
 'platform.hero_read': ('首頁：閱讀橫幅入口', '找一本，開始閱讀'),
 'platform.finished_kicker': ('首頁：完結橫幅小標', 'STORIES TO KEEP'),
 'platform.finished_promo': ('首頁：完結橫幅標題', '好故事，一次讀到最後'),
 'platform.finished_body': ('首頁：完結橫幅說明', '留一段時間，給已經寫好的結局。'),
 'platform.finished_link': ('首頁：完結橫幅入口', '探索完結作品'),
 'platform.writing_body': ('首頁：創作橫幅說明', '角色、章節與 AI 助手，陪你從第一句開始。'),
 'platform.previous': ('首頁：書列上一組', '上一組作品'),
 'platform.next': ('首頁：書列下一組', '下一組作品'),
 'platform.choose_story': ('首頁：快速找書', '今天想讀什麼？'),
 'platform.long_reads': ('首頁：長篇入口', '長篇閱讀'),
 'platform.authors': ('首頁：作者推薦', '認識故事的創作者'),
 'platform.authors_note': ('首頁：作者推薦依據', '來自最近更新與完結作品的作者。'),
 'platform.welcome': ('首頁：導讀提示', '從一段文字開始，找到想繼續讀的故事。'),
 'platform.updated_title': ('首頁：更新書列標題', '最近更新的故事'),
 'platform.updated_note': ('首頁：更新書列說明', '新的章節，新的相遇。'),
 'platform.more': ('平台：更多入口', '更多'),
 'platform.pick_label': ('首頁：單本焦點標籤', '本次閱讀焦點'),
 'platform.finished_title': ('首頁：完結書列標題', '完結故事，慢慢讀'),
 'platform.finished_note': ('首頁：完結書列說明', '從第一章，到故事的最後一頁。'),
 'platform.no_finished': ('首頁：完結書列空白', '還沒有公開的完結作品，先看看正在連載的故事。'),
 'platform.creator_title': ('首頁：創作邀請標題', '下一個故事，也可以由你開始'),
 'platform.creator_body': ('首頁：創作邀請說明', '整理角色與世界設定，逐章寫下你的作品。'),
 'platform.creator_link': ('首頁：創作工作台入口', '前往創作工作台'),
 'platform.long_title': ('首頁：長篇列表標題', '值得慢慢讀的長篇'),
 'platform.long_note': ('首頁：長篇列表依據', '依已完成章節的累計字數排序。'),
 'platform.genre_title': ('首頁：分類列表標題', '逛逛故事分類'),
 'platform.genre_note': ('首頁：分類數量說明', '目前可瀏覽的公開作品。'),
 'platform.credit_title': ('首頁：credit入口標題', '為創作補充靈感'),
 'catalog.word_count': ('作品卡：字數（{n}）', '{n} 字'),
 'ui.library_work_count': ('作者書櫃：目前筆數（{n}）', '目前顯示 {n} 部作品')}


def seed_texts(apps, schema_editor):
    texts = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        texts.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0049_reader_library_revision_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
