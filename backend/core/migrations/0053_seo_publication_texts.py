"""新增 SEO 與作品介紹文案；保留管理員既有自訂值。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'seo.default_description': ('SEO：網站預設摘要',
                             '探索原創小說、閱讀連載與完結故事，和作者及讀者交流，也能整理角色與世界設定，開始自己的創作。'),
 'seo.home_title': ('SEO：首頁標題', '原創小說、連載閱讀與故事創作'),
 'seo.shelf_description': ('SEO：公開書櫃摘要',
                           '探索公開的原創小說，依分類尋找連載、完結與免費故事，查看作者介紹與章節目錄。'),
 'seo.genre_title': ('SEO：分類頁標題（{genre}）', '{genre}小說｜公開書櫃'),
 'seo.book_description': ('SEO：無簡介作品摘要（{title}、{author}）',
                          '閱讀 {author} 的《{title}》，查看作品介紹與已公開章節目錄。'),
 'seo.community_description': ('SEO：社群摘要', '與作者及讀者交流小說、閱讀心得和故事創作，探索公開版區與討論主題。'),
 'seo.profile_description': ('SEO：公開會員名片摘要（{author}）',
                             '查看 {author} 的公開會員名片、成就徽章與公開討論主題。'),
 'seo.shop_description': ('SEO：金幣兌換摘要', '瀏覽站內金幣兌換商品，查看商品說明、兌換條件與供應狀態。'),
 'seo.achievements_description': ('SEO：成就圖鑑摘要', '探索閱讀、創作與社群成就，查看徽章介紹及取得條件。'),
 'seo.page_number': ('SEO：分頁標題（{n}）', '第 {n} 頁'),
 'seo.image_alt': ('SEO：分享圖片替代文字', '展開的書頁與交織的故事線'),
 'publication.overview': ('作品介紹：頁面名稱', '作品介紹'),
 'publication.start': ('作品介紹：開始閱讀', '從第一章開始閱讀'),
 'publication.synopsis': ('作品介紹：簡介標題', '故事簡介'),
 'publication.contents': ('作品介紹：目錄標題', '章節目錄'),
 'publication.updated': ('作品介紹：更新日期', '最近更新'),
 'publication.breadcrumb': ('作品介紹：麵包屑標籤', '目前位置'),
 'publication.length': ('作品介紹：字數標籤', '總字數')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model('core', 'SiteText').objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={'description': description, 'text': text})
    cache.delete('core.site_texts')


class Migration(migrations.Migration):
    dependencies = [('core', '0052_community_achievement_texts')]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
