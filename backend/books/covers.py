"""作品共用的封面圖庫；只儲存白名單代碼，不接受任意網址或路徑。"""
from dataclasses import dataclass
from secrets import choice


@dataclass(frozen=True)
class CoverArt:
    key: str
    name: str
    tone: str

    @property
    def static_path(self):
        return f"images/editorial/cover-{self.key}.webp"

    @property
    def thumbnail_path(self):
        return f"images/editorial/cover-{self.key}-small.webp"

    @property
    def medium_path(self):
        return f"images/editorial/cover-{self.key}-medium.webp"

    @property
    def text_key(self):
        return f"cover.art_{self.key}"


COVER_ARTS = (
    CoverArt("forest", "森之秘境", "pine"),
    CoverArt("rose", "玫瑰物語", "clay"),
    CoverArt("sea", "遠海燈塔", "sand"),
    CoverArt("city", "夜色之城", "ink"),
    CoverArt("mountain", "靛青群山", "ink"),
    CoverArt("space", "星際航行", "ink"),
    CoverArt("underwater", "深海之光", "pine"),
    CoverArt("autumn", "秋日來信", "clay"),
    CoverArt("palace", "雲上宮闕", "ink"),
    CoverArt("desert", "沙海旅人", "sand"),
    CoverArt("cafe", "街角咖啡", "pine"),
    CoverArt("snow", "雪夜歸途", "ink"),
    CoverArt("sakura", "春櫻小徑", "clay"),
    CoverArt("library", "藏書之塔", "ink"),
    CoverArt("train", "遠行列車", "pine"),
    CoverArt("whale", "浮空鯨影", "ink"),
    CoverArt("clockwork", "齒輪之城", "sand"),
    CoverArt("bamboo", "竹影江湖", "pine"),
    CoverArt("moon", "月下花園", "ink"),
    CoverArt("island", "海上孤島", "pine"),
    CoverArt("dunes", "金色潮汐", "sand"),
    CoverArt("night-road", "霓虹雨巷", "ink"),
    CoverArt("observatory", "觀星之丘", "ink"),
    CoverArt("cranes", "白鶴雲間", "pine"),
)
COVER_BY_KEY = {cover.key: cover for cover in COVER_ARTS}
COVER_CHOICES = [("", "系統隨機"), *((cover.key, cover.name) for cover in COVER_ARTS)]


def random_cover_key(*, exclude=""):
    """建立時抽一次；重新抽選時排除目前封面，閱讀時不呼叫。"""
    return choice(tuple(key for key in COVER_BY_KEY if key != exclude))
