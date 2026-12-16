"""補上生日必填及限制級閱讀文案，不覆寫既有自訂文字。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'auth.birth_date': ('註冊：生日欄位', '生日'),
 'account.birth_date': ('會員中心：生日欄位', '生日'),
 'auth.birth_date_help': ('註冊：生日說明', '請填寫真實生日；18 禁作品僅限年滿 20 歲會員瀏覽。'),
 'account.birth_date_help': ('會員中心：生日說明', '生日用於判斷限制級作品的瀏覽資格；填寫後如需更正，請聯絡管理員。'),
 'auth.birth_date_invalid': ('生日：格式錯誤', '請輸入有效日期。'),
 'auth.birth_date_future': ('生日：未來日期', '生日不能是未來日期。'),
 'account.complete_birth_date_title': ('補填生日：標題', '請先補填生日'),
 'account.birth_date_required': ('補填生日：說明', '為確認作品的瀏覽資格，請先填寫生日，再繼續使用網站。'),
 'account.birth_date_continue': ('補填生日：送出按鈕', '儲存並繼續'),
 'account.birth_date_saved': ('補填生日：完成提示', '生日已儲存。'),
 'age_restriction.kicker': ('年齡限制：小標', '限制級作品'),
 'age_restriction.title': ('年齡限制：標題', '此作品限年滿 20 歲瀏覽'),
 'age_restriction.message': ('年齡限制：共用訊息', '18 禁分類作品僅供已登入且年滿 20 歲的會員瀏覽。'),
 'age_restriction.login_note': ('年齡限制：尚未登入', '請先登入，以確認你的瀏覽資格。'),
 'age_restriction.underage_note': ('年齡限制：未滿年齡', '目前尚未符合瀏覽年齡，可以先看看其他分類的作品。')}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0046_theme_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
