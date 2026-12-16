"""新增封面圖庫文案，只補缺少的鍵，保留後台自訂值。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "cover.title": ("作品封面：頁面與入口", "作品封面"),
    "cover.lede": ("作品封面：頁首說明", "為故事挑一張風景，讓讀者一眼認出你的作品。"),
    "cover.current": ("作品封面：目前預覽", "目前封面"),
    "cover.automatic": ("作品封面：自動選項", "交給靈感，隨機選一張"),
    "cover.automatic_help": ("作品封面：隨機說明", "未指定時會從圖庫隨機分配，並固定使用同一張。"),
    "cover.automatic_status": ("作品封面：目前隨機狀態", "系統隨機"),
    "cover.manual_status": ("作品封面：目前指定狀態", "自行選定"),
    "cover.gallery": ("作品封面：圖庫標題（{n}）", "封面圖庫 · {n} 款插畫"),
    "cover.gallery_help": ("作品封面：圖庫說明", "選取喜歡的插畫，再儲存變更。自行選定後，就會一直保留。"),
    "cover.shuffle": ("作品封面：重新抽選按鈕", "換一張隨機封面"),
    "cover.shuffle_help": ("作品封面：重新抽選說明", "重新抽選會立即儲存，並切回系統隨機。"),
    "cover.save": ("作品封面：儲存按鈕", "儲存封面"),
    "cover.back_library": ("作品封面：返回書櫃", "返回我的書櫃"),
    "cover.saved": ("作品封面：儲存成功", "作品封面已更新。"),
    "cover.invalid": ("作品封面：無效選項", "請選擇圖庫中的封面，或使用系統隨機。"),
    "cover.busy": ("作品封面：忙碌訊息", "目前忙碌，封面尚未更新。請稍後再試。"),
    "cover.art_forest": ("封面圖庫：森林", "森之秘境"),
    "cover.art_rose": ("封面圖庫：玫瑰", "玫瑰物語"),
    "cover.art_sea": ("封面圖庫：海洋", "遠海燈塔"),
    "cover.art_city": ("封面圖庫：城市", "夜色之城"),
    "cover.art_mountain": ("封面圖庫：群山", "靛青群山"),
    "cover.art_space": ("封面圖庫：星際", "星際航行"),
    "cover.art_underwater": ("封面圖庫：深海", "深海之光"),
    "cover.art_autumn": ("封面圖庫：秋日", "秋日來信"),
    "cover.art_palace": ("封面圖庫：宮闕", "雲上宮闕"),
    "cover.art_desert": ("封面圖庫：沙海", "沙海旅人"),
    "cover.art_cafe": ("封面圖庫：咖啡", "街角咖啡"),
    "cover.art_snow": ("封面圖庫：雪夜", "雪夜歸途"),
    "cover.art_sakura": ("封面圖庫：春櫻", "春櫻小徑"),
    "cover.art_library": ("封面圖庫：藏書", "藏書之塔"),
    "cover.art_train": ("封面圖庫：列車", "遠行列車"),
    "cover.art_whale": ("封面圖庫：鯨魚", "浮空鯨影"),
    "cover.art_clockwork": ("封面圖庫：齒輪", "齒輪之城"),
    "cover.art_bamboo": ("封面圖庫：江湖", "竹影江湖"),
    "cover.art_moon": ("封面圖庫：月夜", "月下花園"),
    "cover.art_island": ("封面圖庫：孤島", "海上孤島"),
    "cover.art_dunes": ("封面圖庫：金色沙丘", "金色潮汐"),
    "cover.art_night-road": ("封面圖庫：雨巷", "霓虹雨巷"),
    "cover.art_observatory": ("封面圖庫：觀星", "觀星之丘"),
    "cover.art_cranes": ("封面圖庫：白鶴", "白鶴雲間"),
}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0059_reader_keyboard_text")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
