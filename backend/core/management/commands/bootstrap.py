"""初始化資料：網站文案、系統提示詞、分類、模型、credit 禮包與示範書櫃。

可重複執行（冪等），而且分成兩種補法：

* **文案與系統提示詞**逐筆補：程式碼新增的 key 會補進資料庫，既有內容一個字都不動。
* **分類、模型、credit 禮包**只在整張表還空著時才種：這三者是營運端在後台自己維護的
  清單，逐筆補的話，後台刻意刪掉的項目會在下一次 bootstrap 時復活。

示範書櫃與預設管理員可用 --no-demo／--no-admin 略過。
"""
import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import SupportPack
from books.chapter_publication import draft_publication_token, publish_chapter
from books.models import Book, Chapter, Genre, LlmModel
from books.utils import count_chars
from core.models import SiteConfiguration, SiteText, SystemPrompt

DEFAULT_ADMIN_PASSWORD = "texere-admin"  # 僅供開發用，README 提醒首次登入後立即更換

GENRES = ["奇幻", "科幻", "推理", "言情", "18禁"]

LLM_MODELS = [
    ("Claude Sonnet 4.5", "Anthropic", "敘事細膩，長篇一致性最佳", "anthropic/claude-sonnet-4.5", 45),
    ("GPT-5", "OpenAI", "節奏明快，對白生動", "openai/gpt-5", 40),
    ("Gemini 2.5 Pro", "Google", "超長上下文，善於鋪陳世界觀", "google/gemini-2.5-pro", 30),
    ("Gemini 2.5 Flash", "Google", "高性價比，適合初稿與試寫", "google/gemini-2.5-flash", 10),
]

SUPPORT_PACKS = [
    {
        "name": "小織禮包", "price_twd": 120, "credits": 500,
        "brief": "支持綴章，也替下一段故事補充靈感。",
        "features": "一次入帳 500 credits\ncredit 永久有效\n購買後 30 天可再次購買",
        "is_popular": False, "purchase_interval_days": 30, "sort_order": 1,
    },
    {
        "name": "作家禮包", "price_twd": 590, "credits": 3000,
        "brief": "適合持續創作多個章節。",
        "features": "一次入帳 3,000 credits\ncredit 永久有效\n購買後 30 天可再次購買",
        "is_popular": True, "purchase_interval_days": 30, "sort_order": 2,
    },
    {
        "name": "書院禮包", "price_twd": 1390, "credits": 8000,
        "brief": "給高頻創作者的一次性大額支持。",
        "features": "一次入帳 8,000 credits\ncredit 永久有效\n購買後 30 天可再次購買",
        "is_popular": False, "purchase_interval_days": 30, "sort_order": 3,
    },
]

# 示範書櫃：作者（筆名）、書名、分類、完結、簡介、模型、章節（章名 -> 段落）
DEMO_BOOKS = [
    {
        "author": "凌雨澈", "title": "霧海燈塔", "genre": "奇幻", "finished": False,
        "blurb": "守塔人沈晝與一艘不該存在的船。霧來的第七夜，海面亮起不屬於塔的燈。",
        "model": "Claude Sonnet 4.5",
        "chapters": [
            ("霧來的第七夜", [
                "霧是第七夜來的。沈晝在值更簿上寫下「無船」兩個字，筆尖頓了頓，又補上一句：霧有燈色。他守這座塔十一年，從未見過會發光的霧——光不是從塔上來的，而是從海裡滲出來，像有人在水底點了一盞很舊的燈。",
                "他吹熄了桌上的油燈，走上旋梯。一百三十七級，他數得比心跳還熟。塔頂的大燈照常旋轉，光柱掃過霧面，霧卻不散，反而像布一樣被光撐開，露出底下一小片安靜得過分的海。海面上，停著一艘不該存在的船。",
            ]),
            ("無名船", [
                "那艘船沒有名字。船身漆黑，桅杆完好，帆卻收得一絲不苟，像一個把衣領扣到最上面一顆釦子的人。沈晝用望遠鏡看了整夜，甲板上沒有一個人影，也沒有一盞燈，可是他清楚地感覺到，船也在看他。",
                "天亮之前，霧退了，船不見了。值更簿攤在桌上，他昨夜寫下的「無船」兩個字墨跡未乾，卻多了一道劃痕，把「無」字劃去了。字跡不是他的。",
            ]),
        ],
    },
    {
        "author": "陸沉", "title": "星軌之下", "genre": "科幻", "finished": True,
        "blurb": "世代艦上的少女在天文課發現：航線偏離已經三百年，而全艦無人知曉。",
        "model": "GPT-5",
        "chapters": [
            ("三百年的弧度", [
                "艦橋的窗外沒有星星，只有星星留下的軌跡。艾洛把作業簿舉到玻璃前比對，第一次發現課本上的星圖與窗外對不上——差了整整三百年的弧度。",
            ]),
        ],
    },
    {
        "author": "顧長生", "title": "長安夜行錄", "genre": "推理", "finished": True,
        "blurb": "上元夜，長安一夜三案。不良人白鹿只有到天亮前的三個時辰。",
        "model": "Claude Sonnet 4.5",
        "chapters": [
            ("上元夜", [
                "上元夜的長安不宵禁。燈樓燒到第三層的時候，白鹿正在西市吃他今夜的第一碗餛飩，也是最後一碗——三聲鑼從朱雀大街傳來，一聲比一聲近。",
            ]),
        ],
    },
    {
        "author": "早川千尋", "title": "貓與時間旅人", "genre": "奇幻", "finished": False,
        "blurb": "每天午後三點，貓會準時消失十七分鐘。牠去的地方，是昨天。",
        "model": "Gemini 2.5 Pro",
        "chapters": [
            ("第十七分鐘", [
                "貓消失的第十七分鐘，時鐘會輕輕倒退一格，像有人不好意思地把借走的東西放回原位。硯子假裝沒看見，繼續替明天的自己泡一杯今天的茶。",
            ]),
        ],
    },
    {
        "author": "林晚", "title": "雨季備忘錄", "genre": "言情", "finished": False,
        "blurb": "他們約好，雨停之前不說再見。於是那年的雨，下了很久。",
        "model": "GPT-5",
        "chapters": [
            ("備忘錄第一條", [
                "備忘錄的第一條是他寫的：雨停之前，不說再見。第二條是她補的：所以請不要偷偷看氣象預報。字跡被水氣洇開，像兩個人都沒打算遵守。",
            ]),
        ],
    },
    {
        "author": "薇奧拉", "title": "蒸汽與玫瑰", "genre": "科幻", "finished": True,
        "blurb": "機械師與公爵小姐，用一座齒輪鐘樓，對整座城市的秩序宣戰。",
        "model": "Gemini 2.5 Flash",
        "chapters": [
            ("第十三響", [
                "鐘樓敲第十三下的時候，全城的懷錶一起停了。維奧拉在齒輪間抬起頭，對滿手機油的機械師說：現在，時間是我們的了。",
            ]),
        ],
    },
    {
        "author": "江離", "title": "深藍檔案", "genre": "推理", "finished": False,
        "blurb": "沉了四十年的船被打撈上岸，保險箱裡的東西，比沉船前多了一件。",
        "model": "Claude Sonnet 4.5",
        "chapters": [
            ("打撈報告", [
                "打撈報告寫得很乾淨：船體完整，艙門鏽死，保險箱未被開啟。所以沒有人能解釋，箱子裡那支還在走的手錶——錶面日期，是明天。",
            ]),
        ],
    },
    {
        "author": "阿澗", "title": "山海食堂", "genre": "奇幻", "finished": False,
        "blurb": "深夜食堂開在山與海的交界，客人都不是人，帳單都不收錢。",
        "model": "Gemini 2.5 Pro",
        "chapters": [
            ("不問來處", [
                "食堂的規矩只有一條：不問來處。所以當渾身濕透的客人把一顆珍珠放在桌上，阿澗只是收下，替他把湯多添了一勺薑。窗外的海，退得比昨夜更遠了。",
            ]),
        ],
    },
]


def _seed_catalogs():
    """分類、模型與 credit 禮包：只在整張表還是空的時候才種一份起始資料。

    這三者是營運端在後台自己維護的清單；逐筆補的話，後台刻意刪掉的項目
    會在下次 bootstrap 時復活。
    """
    if not Genre.objects.exists():
        for i, name in enumerate(GENRES, start=1):
            Genre.objects.create(name=name, sort_order=i)

    if not LlmModel.objects.exists():
        for i, (name, vendor, desc, or_id, rate) in enumerate(LLM_MODELS, start=1):
            LlmModel.objects.create(
                openrouter_id=or_id, name=name, vendor=vendor, description=desc,
                rate_per_kchars=rate, sort_order=i,
            )

    if not SupportPack.objects.exists():
        for spec in SUPPORT_PACKS:
            SupportPack.objects.create(**spec)


def _admin_password():
    """環境變數指定的密碼優先；沒有指定時，只有開發環境才退回公開的預設密碼。"""
    password = os.environ.get("TEXERE_BOOTSTRAP_ADMIN_PASSWORD", "")
    if password:
        return password
    # 公開在原始碼裡的密碼不能出現在正式站上：要嘛給密碼，要嘛自己 createsuperuser
    return DEFAULT_ADMIN_PASSWORD if settings.DEBUG else ""


def _demo_author(number, pen_name):
    """每本示範書專屬的作者；帳號只是展示用的署名，密碼設成不可用，不該真的能登入。"""
    user, created = get_user_model().objects.get_or_create(
        username=f"demo_author_{number}",
        defaults={"pen_name": pen_name, "credits": 0},
    )
    if created:
        user.set_unusable_password()
        user.save()
    return user


def _publish_demo_book(author, spec, genre, model):
    book = Book.objects.create(
        owner=author,
        title=spec["title"],
        genre=genre,
        blurb=spec["blurb"],
        is_public=True,
        is_finished=spec["finished"],
        default_model=model,
    )
    for order, (title, paragraphs) in enumerate(spec["chapters"], start=1):
        content = "\n\n".join(paragraphs)
        chapter = Chapter.objects.create(
            book=book,
            order=order,
            title=title,
            content=content,
            status=Chapter.Status.DONE,
            word_count=count_chars(content),
            model_used=model,
        )
        publish_chapter(
            user=author, book_id=book.pk, chapter_id=chapter.pk,
            expected_token=draft_publication_token(chapter),
        )


class Command(BaseCommand):
    """`manage.py bootstrap`：把一個全新的資料庫種到「可以開站」的狀態。"""

    help = "初始化網站文案、系統提示詞、分類、模型、credit 禮包與示範書櫃（可重複執行）。"

    def add_arguments(self, parser):
        """正式環境通常兩個都要關：不需要示範書，也不該多一個預設密碼的管理員。"""
        parser.add_argument("--no-demo", action="store_true", help="不建立示範書籍。")
        parser.add_argument("--no-admin", action="store_true", help="不建立預設管理員帳號。")
        parser.add_argument("--admin-birth-date", help="建立管理員時必填的生日，格式 YYYY-MM-DD。")

    @transaction.atomic
    def handle(self, *args, **options):
        """整包種完或整包不種：中途失敗時不留下半套資料。"""
        SiteConfiguration.get()          # 順手把全站設定那唯一一筆建出來

        created = SiteText.sync_defaults()
        self.stdout.write(f"網站文案：新增 {created} 筆（既有的不覆寫）")

        # 系統提示詞的 key 由程式碼決定；補上後台還沒有的，既有內容一個字都不動
        added = SystemPrompt.sync_defaults()
        self.stdout.write(f"系統提示詞：新增 {added} 則（既有的不覆寫）")

        _seed_catalogs()

        if not options["no_admin"]:
            self._ensure_admin(options["admin_birth_date"])

        if not options["no_demo"]:
            self._seed_demo_books()

        self.stdout.write(self.style.SUCCESS("bootstrap 完成。"))

    def _ensure_admin(self, birth_date=None):
        """系統還沒有任何管理員時才建一個，已經有就完全不動。

        密碼是公開在原始碼裡的開發用預設值，所以刻意用 WARNING 樣式提醒立刻更換。
        """
        User = get_user_model()
        if User.objects.filter(is_superuser=True).exists():
            self.stdout.write("管理員：已存在，略過")
            return
        if not birth_date:
            self.stdout.write(self.style.WARNING(
                "管理員：建立帳號需要生日，請加上 --admin-birth-date YYYY-MM-DD，"
                "或執行 createsuperuser。"
            ))
            return
        try:
            birth_date = User._meta.get_field("birth_date").clean(birth_date, None)
        except ValidationError:
            self.stdout.write(self.style.WARNING("管理員：生日格式無效或為未來日期，未建立帳號。"))
            return
        password = _admin_password()
        if not password:
            self.stdout.write(self.style.WARNING(
                "管理員：正式環境不建立預設密碼的管理員。請執行 createsuperuser，"
                "或以 TEXERE_BOOTSTRAP_ADMIN_PASSWORD 指定密碼後重跑 bootstrap。"
            ))
            return
        User.objects.create_superuser(
            "admin", "admin@example.com", password, pen_name="站長", birth_date=birth_date,
        )
        shown = (
            DEFAULT_ADMIN_PASSWORD if password == DEFAULT_ADMIN_PASSWORD
            else "（TEXERE_BOOTSTRAP_ADMIN_PASSWORD）"
        )
        self.stdout.write(
            self.style.WARNING(f"管理員：已建立 admin / {shown} —— 請登入後立即修改密碼！")
        )

    def _seed_demo_books(self):
        """種一批公開的示範作品，讓全新的站台一打開就有東西可看。

        書名重複時跳過，所以重跑不會長出第二套。
        """
        model_by_name = {m.name: m for m in LlmModel.objects.all()}
        genre_by_name = {g.name: g for g in Genre.objects.all()}
        for number, spec in enumerate(DEMO_BOOKS, start=1):
            author = _demo_author(number, spec["author"])
            if Book.objects.filter(owner=author, title=spec["title"]).exists():
                continue
            _publish_demo_book(
                author, spec, genre_by_name.get(spec["genre"]), model_by_name.get(spec["model"]),
            )
        self.stdout.write("示範書櫃：已就緒")
