"""工作台：提示詞、角色與物件設定、生成、計費與排序。

站上最大的一組測試，守的是四件事：

* **作者寫下的東西不能弄丟** —— AI 補完可以改寫、換位、合併，但不能吃掉內容；
  模型回空的、回壞的一律退還點數，絕不清空作者的欄位。
* **已完成的章節不能被殘稿覆蓋** —— 重新生成失敗時要完整還原舊稿。
* **收到的字照實計費，預估就是上限** —— 中途斷線也照收到的字數收，
  模型寫爆了也不加收。
* **別人的東西一律 404** —— 作品、章節、角色、物件都只認擁有者。
"""
import json
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from audit.models import ActivityLog
from books.testing import publish_chapters
from core import prompt_defaults
from core.models import SiteConfiguration, SystemPrompt
from core.testing import keep_database_connection
from core.texts import site_text

from . import services
from .models import (
    Book,
    Chapter,
    Character,
    LlmModel,
    PromptPresetField,
    Prop,
    PropPromptDetail,
)
from .utils import (
    MAX_PROMPT_DETAIL_LABEL_CHARS,
    MAX_PROMPT_DETAIL_VALUE_CHARS,
    MAX_PROMPT_DETAILS,
    SUGGEST_ESTIMATE_CHARS,
    expansion_target_chars,
    prompt_rows,
)

User = get_user_model()



def varied_text(length: int) -> str:
    """沒有週期重複的假正文。模擬長輸出時不用同一個字重複，否則會被當成重複迴圈而自動停止。"""
    return "".join(chr(0x4E00 + index * 7919 % 20_000) for index in range(length))

class NewBookPageTests(TestCase):
    """新增作品頁只問三件事，其餘欄位連硬塞都塞不進去。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="new-book-author",
            password="New-Book-Password-2026!",
        )
        self.client.force_login(self.user)

    def test_new_book_page_does_not_render_prompt_or_visibility_controls(self):
        """新增頁只問書名、分類與簡介；全局提示與公開狀態不在這裡。"""
        response = self.client.get(reverse("books:new_book"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="global_prompt"')
        self.assertNotContains(response, 'name="is_public"')
        self.assertNotContains(response, "公開狀態")

    def test_create_endpoint_ignores_prompt_and_visibility_values(self):
        """就算硬塞這兩個欄位進 POST 也不生效——新作品一律從私人、空提示開始。"""
        response = self.client.post(
            reverse("books:my_books"),
            {
                "title": "只在工作台設定的作品",
                "global_prompt": "不應由新增頁寫入的提示",
                "is_public": "0",
            },
        )

        book = Book.objects.get(owner=self.user, title="只在工作台設定的作品")
        self.assertRedirects(
            response,
            reverse("books:studio", args=[book.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(book.global_prompt, "")
        # 新作品一律從私人開始，就算表單硬塞 is_public 也不理
        self.assertFalse(book.is_public)


class PagesRenderTests(TestCase):
    """記憶庫移除後，每個畫面都還要能整頁渲染，且不留任何記憶庫痕跡。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="page-smoke",
            password="Page-Smoke-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="渲染測試", is_public=True)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="第一章", content="內文",
        )
        Character.objects.create(book=self.book, name="主角", role="lead")
        self.client.force_login(self.user)

    def test_all_member_and_public_pages_render(self):
        """會員頁與公開頁一次全掃過，任何一頁 500 都算失敗。"""
        urls = (
            reverse("books:home"),
            reverse("books:shelf"),
            reverse("books:reader", args=[self.book.pk]),
            reverse("books:support_packs"),
            reverse("books:my_books"),
            reverse("books:new_book"),
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
            reverse("accounts:account"),
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_studio_entry_still_redirects_to_the_first_chapter(self):
        """工作台入口沒指定章節時導向第一章，網址永遠指名到某一章。"""
        self.assertRedirects(
            self.client.get(reverse("books:studio", args=[self.book.pk])),
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
        )

    def test_studio_tabs_carry_no_memory_markup(self):
        """記憶庫已移除，工作台不該再留下任何相關痕跡。"""
        url = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])
        for tab in ("write", "settings", "characters", "book"):
            with self.subTest(tab=tab):
                page = self.client.get(url, {"tab": tab}).content.decode("utf-8")
                self.assertEqual(page.count("<html"), 1)
                for marker in ("memory", "記憶庫", "mem-picker"):
                    self.assertNotIn(marker, page)

    def test_every_page_carries_the_back_to_top_button(self):
        """「回到頂部」是全站共用元件，每一頁都要有。"""
        urls = (
            reverse("books:home"),
            reverse("books:shelf"),
            reverse("books:reader", args=[self.book.pk]),
            reverse("books:support_packs"),
            reverse("books:my_books"),
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
            reverse("accounts:account"),
        )
        for url in urls:
            with self.subTest(url=url):
                page = self.client.get(url).content.decode("utf-8")
                self.assertIn("data-back-to-top", page)
                # 沒有 JS 時不該出現一顆按不動的按鈕
                self.assertIn('class="back-to-top" data-back-to-top hidden', page)
                self.assertIn('aria-label="回到頂部"', page)

    def test_memory_routes_are_gone(self):
        """記憶庫的路由整組消失，不是只把入口藏起來。"""
        for path in ("/my/memory/", "/my/memory/global/", "/api/memories/1/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)


class PromptDetailTests(TestCase):
    """三個提示詞編輯區的細項：後台決定擺哪些欄位，內容合成後才送進模型。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="detail-author", password="Detail-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="細項測試")
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.character = Character.objects.create(book=self.book, name="沈晝", role="lead")
        self.client.force_login(self.user)

    def patch(self, url, payload):
        """打一次 PATCH，測試都從這個入口進去。"""
        return self.client.patch(url, data=json.dumps(payload), content_type="application/json")

    # ── 後台設定 ──────────────────────────────────────────────────────

    def test_seeded_presets_cover_all_three_editors(self):
        """後台的起手欄位涵蓋每一個編輯區，沒有哪一區是空的。"""
        for scope in PromptPresetField.Scope.values:
            with self.subTest(scope=scope):
                self.assertTrue(PromptPresetField.active_for(scope))

    def test_an_untouched_editor_starts_from_the_presets_in_admin_order(self):
        """沒編過的編輯區照後台排好的順序擺出起手欄位。"""
        PromptPresetField.objects.filter(scope="global").delete()
        for order, label in ((2, "文風"), (1, "世界觀"), (3, "禁則")):
            PromptPresetField.objects.create(scope="global", label=label, sort_order=order)

        rows = prompt_rows(self.book.prompt_details.all(), "global")

        self.assertEqual([r["label"] for r in rows], ["世界觀", "文風", "禁則"])
        self.assertTrue(all(r["value"] == "" for r in rows))

    def test_labels_can_be_renamed_added_and_removed(self):
        """欄位名可以改、可以加、可以刪——後台給的只是起點，不是規定。"""
        url = reverse("api:book", args=[self.book.pk])
        self.patch(url, {"prompt_details": [
            {"label": "世界觀", "value": "霧海"},
            {"label": "禁則", "value": "不可以死人"},
        ]})

        # 改名、刪掉一列、加一列自訂的
        self.patch(url, {"prompt_details": [
            {"label": "世界設定", "value": "霧海"},
            {"label": "配樂", "value": "低限電子"},
        ]})

        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()],
            [("世界設定", "霧海"), ("配樂", "低限電子")],
        )

    def test_an_edited_editor_ignores_later_preset_changes(self):
        """編過之後就以作者存的為準，後台再改起手欄位也不會回頭覆蓋他。"""
        url = reverse("api:book", args=[self.book.pk])
        self.patch(url, {"prompt_details": [{"label": "我自己的欄位", "value": "內容"}]})

        PromptPresetField.objects.filter(scope="global").delete()
        PromptPresetField.objects.create(scope="global", label="後來才加的", sort_order=1)
        rows = prompt_rows(self.book.prompt_details.all(), "global")

        self.assertEqual([r["label"] for r in rows], ["我自己的欄位"])

    def test_a_label_without_content_is_kept_so_the_layout_survives_a_reload(self):
        """只填了欄位名、還沒寫內容的那一列要留著，重整頁面不會把版面弄丟。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {"prompt_details": [
                {"label": "世界觀", "value": "霧海"},
                {"label": "禁則", "value": "   "},
                {"label": "", "value": ""},
            ]},
        )

        # 只有欄位名的列留著（版面），兩邊都空白的不留
        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()],
            [("世界觀", "霧海"), ("禁則", "   ")],
        )

    # ── 三個編輯區各自存得起來 ────────────────────────────────────────

    def test_global_details_save_and_compose_into_the_prompt(self):
        """全局細項存得起來，並合成到送出的提示裡。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {
                "prompt_details": [
                    {"label": "世界觀", "value": "霧海"},
                    {"label": "禁則", "value": "不可以死人"},
                ],
                "global_prompt": "其餘照常識判斷。",
            },
        )
        self.book.refresh_from_db()

        self.assertEqual(
            self.book.prompt_text(),
            "- 世界觀: 霧海\n- 禁則: 不可以死人\n\n其餘照常識判斷。",
        )

    def test_chapter_details_save_and_compose_into_the_prompt(self):
        """本章細項存得起來，並合成到送出的提示裡。"""
        self.patch(
            reverse("api:chapter", args=[self.book.pk, self.chapter.pk]),
            {"prompt_details": [{"label": "本段劇情", "value": "主角進城"}], "prompt": "節奏放慢。"},
        )
        self.chapter.refresh_from_db()

        self.assertEqual(self.chapter.prompt_text(), "- 本段劇情: 主角進城\n\n節奏放慢。")

    def test_character_details_save_and_compose_into_the_prompt(self):
        """角色細項存得起來，並合成到送出的提示裡。"""
        self.patch(
            reverse("api:character", args=[self.book.pk, self.character.pk]),
            {"prompt_details": [{"label": "性格", "value": "寡言"}], "profile": "左撇子。"},
        )
        self.character.refresh_from_db()

        self.assertEqual(
            self.character.as_prompt(), "【主角】沈晝\n- 性格: 寡言\n\n左撇子。",
        )

    def test_saving_details_replaces_the_whole_set(self):
        """存細項是整組取代，不是逐列合併——畫面上刪掉的列真的會消失。"""
        url = reverse("api:book", args=[self.book.pk])
        self.patch(url, {"prompt_details": [{"label": "甲", "value": "1"}, {"label": "乙", "value": "2"}]})

        self.patch(url, {"prompt_details": [{"label": "乙", "value": "改過"}]})

        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()], [("乙", "改過")],
        )

    def test_a_request_without_details_leaves_them_untouched(self):
        """請求裡沒帶細項就完全不動它，改別的欄位不會誤刪整組設定。"""
        url = reverse("api:book", args=[self.book.pk])
        self.patch(url, {"prompt_details": [{"label": "世界觀", "value": "霧海"}]})

        self.patch(url, {"title": "改了書名"})

        self.assertEqual(self.book.prompt_details.count(), 1)

    # ── 上限與組裝 ────────────────────────────────────────────────────

    def test_row_count_and_length_are_capped(self):
        """列數與單列長度都有上限，避免一份設定把上下文吃光。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {"prompt_details": [
                {"label": "欄" * 80, "value": "值" * 5000} for _ in range(80)
            ]},
        )

        details = list(self.book.prompt_details.all())
        self.assertEqual(len(details), MAX_PROMPT_DETAILS)
        self.assertEqual(len(details[0].label), MAX_PROMPT_DETAIL_LABEL_CHARS)
        self.assertEqual(len(details[0].value), MAX_PROMPT_DETAIL_VALUE_CHARS)

    def test_multiline_values_stay_inside_their_list_item(self):
        """內容裡的換行要縮排，不能把後續行變成另一個列表項。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {"prompt_details": [{"label": "禁則", "value": "第一條\n第二條"}]},
        )
        self.book.refresh_from_db()

        self.assertEqual(self.book.prompt_text(), "- 禁則: 第一條\n  第二條")

    def test_a_label_with_no_value_is_left_out_of_the_prompt(self):
        """沒有內容的欄位不進提示——欄位名本身不是資訊。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {"prompt_details": [{"label": "世界觀", "value": "霧海"}, {"label": "禁則", "value": ""}]},
        )
        self.book.refresh_from_db()

        self.assertEqual(self.book.prompt_text(), "- 世界觀: 霧海")

    def test_generation_prompt_carries_the_details(self):
        """章節生成的提示確實帶上了細項的內容。"""
        self.patch(
            reverse("api:book", args=[self.book.pk]),
            {"prompt_details": [{"label": "世界觀", "value": "霧海"}]},
        )
        self.patch(
            reverse("api:chapter", args=[self.book.pk, self.chapter.pk]),
            {"prompt_details": [{"label": "本段劇情", "value": "主角進城"}]},
        )
        self.book.refresh_from_db()
        self.chapter.refresh_from_db()

        messages = services.generation_messages(self.book, self.chapter, 3000)
        user_message = messages[-1]["content"]

        self.assertIn("- 世界觀: 霧海", user_message)
        self.assertIn("- 本段劇情: 主角進城", user_message)

    def test_the_fill_prompt_carries_the_labels_and_what_is_already_filled(self):
        """AI 補完要看得到目前的欄位名與已填內容，才知道要接著補什麼。"""
        messages = services.prompt_fill_messages(
            subject="《霧海》的全局設定",
            context=["書名：《霧海》"],
            labels=["世界觀", "禁則"],
            values=["霧海", ""],
            supplement="其餘照常識判斷。",
            instruction="再兇一點",
        )
        system, user = messages[0]["content"], messages[1]["content"]

        self.assertIn("由你依這一筆的實際需要決定", system)
        self.assertIn("1. 世界觀", user)
        self.assertIn("2. 禁則", user)
        self.assertIn("- 世界觀: 霧海", user)
        self.assertIn("其餘照常識判斷。", user)
        self.assertIn("再兇一點", user)

    # ── 畫面 ──────────────────────────────────────────────────────────

    def test_studio_starts_each_editor_from_its_presets(self):
        """工作台每一個編輯區都從自己那一區的起手欄位開始。"""
        url = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])

        for tab, scope in (("settings", "global"), ("write", "chapter"), ("characters", "character")):
            with self.subTest(tab=tab):
                page = self.client.get(url, {"tab": tab}).content.decode("utf-8")
                self.assertIn(f'data-detail-block="{scope}"', page)
                for preset in PromptPresetField.active_for(scope):
                    self.assertIn(preset.label, page)

    def test_every_row_is_editable_and_removable(self):
        """每一列都可以改名、也可以整列移除。"""
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
            {"tab": "settings"},
        ).content.decode("utf-8")
        # 這一區的結尾就是「＋ 新增一列」，拿它當邊界最穩
        block = page.split('data-detail-block="global"', 1)[1].split('class="detail-add"', 1)[0]
        presets = PromptPresetField.active_for("global")

        # 每一列都是可編輯的欄位名輸入框 + 刪除鈕，沒有寫死的標籤
        self.assertEqual(block.count("data-detail-label-input"), len(presets))
        self.assertEqual(block.count("data-detail-remove"), len(presets))
        self.assertNotIn("data-detail-label>", block)


class CharacterChapterTests(TestCase):
    """配角可以指定出現在哪幾章；主角每一章都在。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="cast-author", password="Cast-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="出場測試")
        self.ch1 = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.ch2 = Chapter.objects.create(book=self.book, order=2, title="第二章")
        self.lead = Character.objects.create(book=self.book, name="主角", role="lead")
        self.side = Character.objects.create(book=self.book, name="配角", role="main")
        self.client.force_login(self.user)

    def patch(self, character, payload):
        """打一次 PATCH，測試都從這個入口進去。"""
        return self.client.patch(
            reverse("api:character", args=[self.book.pk, character.pk]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_a_side_character_only_reaches_the_chapters_it_was_picked_for(self):
        """配角只出現在勾選的那幾章，其他章的提示不帶他。"""
        self.patch(self.side, {"chapter_ids": [self.ch2.pk]})

        first = services.generation_messages(self.book, self.ch1, 3000)[-1]["content"]
        second = services.generation_messages(self.book, self.ch2, 3000)[-1]["content"]

        self.assertNotIn("配角", first)
        self.assertIn("配角", second)

    def test_picking_nothing_means_the_character_is_in_every_chapter(self):
        """沒勾選任何章節＝全書都在，既有作品不必回頭補勾。"""
        for chapter in (self.ch1, self.ch2):
            with self.subTest(chapter=chapter.order):
                message = services.generation_messages(self.book, chapter, 3000)[-1]["content"]
                self.assertIn("配角", message)

    def test_the_lead_is_carried_by_every_chapter_and_takes_no_picks(self):
        """主角每一章都在，而且畫面上不給他勾選章節。"""
        self.patch(self.lead, {"chapter_ids": [self.ch2.pk]})

        self.assertEqual(self.lead.chapters.count(), 0)
        for chapter in (self.ch1, self.ch2):
            with self.subTest(chapter=chapter.order):
                message = services.generation_messages(self.book, chapter, 3000)[-1]["content"]
                self.assertIn("主角", message)

    def test_picks_are_replaced_wholesale_and_survive_a_reload(self):
        """勾選是整組取代，而且存得住，重整後還在。"""
        self.patch(self.side, {"chapter_ids": [self.ch1.pk, self.ch2.pk]})

        self.patch(self.side, {"chapter_ids": [self.ch1.pk]})

        self.assertEqual([c.pk for c in self.side.chapters.all()], [self.ch1.pk])

    def test_chapters_from_another_book_are_ignored(self):
        """別本書的章節編號一律忽略，不能靠猜編號把設定綁到別人的章節上。"""
        other = Book.objects.create(owner=self.user, title="別本")
        stranger = Chapter.objects.create(book=other, order=1, title="別本第一章")

        self.patch(self.side, {"chapter_ids": [self.ch1.pk, stranger.pk]})

        self.assertEqual([c.pk for c in self.side.chapters.all()], [self.ch1.pk])

    def test_deleting_a_chapter_drops_it_from_every_character(self):
        """章節刪掉時，所有角色的勾選也跟著消失，不留孤兒關聯。"""
        self.patch(self.side, {"chapter_ids": [self.ch1.pk, self.ch2.pk]})

        self.ch2.delete()

        self.assertEqual([c.pk for c in self.side.chapters.all()], [self.ch1.pk])

    def test_a_request_without_picks_leaves_them_untouched(self):
        """請求裡沒帶勾選就完全不動它。"""
        self.patch(self.side, {"chapter_ids": [self.ch1.pk]})

        self.patch(self.side, {"summary": "改了簡介"})

        self.assertEqual(self.side.chapters.count(), 1)

    def test_the_form_lists_every_chapter_for_side_characters_only(self):
        """配角的表單帶著已勾選的章節，主角那張沒有這一區；完整清單只在新增用的範本裡送一次。"""
        self.patch(self.side, {"chapter_ids": [self.ch2.pk]})
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.ch1.pk]),
            {"tab": "characters"},
        ).content.decode("utf-8")

        # 只看角色的表單區，別讓後面分頁的勾選區混進來
        area = page.split("<div data-character-forms>", 1)[1].split("</section>", 1)[0]
        lead_form = area.split(f'data-character-form="{self.lead.pk}"', 1)[1].split(
            "data-character-form=", 1
        )[0]
        side_form = area.split(f'data-character-form="{self.side.pk}"', 1)[1].split(
            "data-character-form=", 1
        )[0]

        self.assertNotIn("data-chapter-picks", lead_form)
        # 只有第二章是勾起來的
        self.assertIn(f'data-chapter-picks-selected="{self.ch2.pk}"', side_form)
        self.assertNotIn("data-chapter-pick ", area)
        template = page.split('id="character-form-template"', 1)[1].split("</template>", 1)[0]
        for chapter in (self.ch1, self.ch2):
            with self.subTest(chapter=chapter.order):
                self.assertEqual(template.count(f'data-chapter-pick value="{chapter.pk}"'), 1)


class PropTests(TestCase):
    """物件設定：與角色平行的一份設定，但 AI 補完時刻意不看劇情、全局與人物。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="prop-author", password="Prop-Password-2026!", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.book = Book.objects.create(
            owner=self.user, title="物件測試", blurb="霧海與燈塔。",
            global_prompt="全書都在下雨", default_model=self.model,
        )
        self.ch1 = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.ch2 = Chapter.objects.create(book=self.book, order=2, title="第二章")
        self.lighthouse = Prop.objects.create(book=self.book, name="霧海燈塔", summary="一座塔")
        self.client.force_login(self.user)

    def patch(self, prop, payload):
        """打一次 PATCH，測試都從這個入口進去。"""
        return self.client.patch(
            reverse("api:prop", args=[self.book.pk, prop.pk]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def suggest_url(self, prop):
        """這一筆的 AI 補完網址。"""
        return reverse("api:prop_profile_suggestions", args=[self.book.pk, prop.pk])

    def reply(self, payload):
        """組一份模型回應的替身內容。"""
        return patch("books.services.complete_chat", return_value=json.dumps(payload))

    # ── 建立與編修 ────────────────────────────────────────────────────

    def test_a_new_prop_starts_from_the_default_name(self):
        """新增物件從預設名稱開始，不會是一片空白。"""
        response = self.client.post(
            reverse("api:props", args=[self.book.pk]),
            data=json.dumps({}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["name"], site_text("prop.untitled"))
        self.assertEqual(self.book.props.count(), 2)

    def test_name_summary_profile_and_details_all_save(self):
        """名稱、簡介、詳細設定與細項全部存得起來。"""
        self.patch(self.lighthouse, {
            "name": "無名船",
            "summary": "不該存在的船",
            "profile": "船身漆黑。",
            "prompt_details": [{"label": "外觀與材質", "value": "黑木"}],
        })

        self.lighthouse.refresh_from_db()
        self.assertEqual(self.lighthouse.name, "無名船")
        self.assertEqual(self.lighthouse.summary, "不該存在的船")
        self.assertEqual(self.lighthouse.profile, "船身漆黑。")
        self.assertEqual(
            [(d.label, d.value) for d in self.lighthouse.prompt_details.all()],
            [("外觀與材質", "黑木")],
        )

    def test_the_name_cannot_be_cleared(self):
        """物件名不能清成空的——清單上會變成一個點不到的空白項。"""
        self.patch(self.lighthouse, {"name": "   "})

        self.lighthouse.refresh_from_db()
        self.assertEqual(self.lighthouse.name, "霧海燈塔")

    def test_someone_elses_prop_is_a_404(self):
        """別人的物件一律 404。"""
        stranger = User.objects.create_user(
            birth_date="1990-01-01", username="prop-stranger", password="Stranger-Password-2026!",
        )
        self.client.force_login(stranger)

        self.assertEqual(self.patch(self.lighthouse, {"name": "偷改"}).status_code, 404)

    def test_deleting_a_prop_takes_its_details_with_it(self):
        """刪物件要連細項一起帶走，不留孤兒資料。"""
        self.patch(self.lighthouse, {"prompt_details": [{"label": "來歷", "value": "百年前"}]})

        response = self.client.delete(reverse("api:prop", args=[self.book.pk, self.lighthouse.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.book.props.exists())
        self.assertFalse(PropPromptDetail.objects.exists())

    # ── 出現的章節 ────────────────────────────────────────────────────

    def test_a_prop_only_reaches_the_chapters_it_was_picked_for(self):
        """物件只出現在勾選的那幾章。"""
        self.patch(self.lighthouse, {"chapter_ids": [self.ch2.pk]})

        first = services.generation_messages(self.book, self.ch1, 3000)[-1]["content"]
        second = services.generation_messages(self.book, self.ch2, 3000)[-1]["content"]

        self.assertNotIn("霧海燈塔", first)
        self.assertIn("霧海燈塔", second)

    def test_picking_nothing_means_the_prop_is_in_every_chapter(self):
        """沒勾選＝全書都在，與角色同一套規則。"""
        for chapter in (self.ch1, self.ch2):
            with self.subTest(chapter=chapter.order):
                message = services.generation_messages(self.book, chapter, 3000)[-1]["content"]
                self.assertIn("霧海燈塔", message)

    def test_deleting_a_chapter_drops_it_from_every_prop(self):
        """章節刪掉時，所有物件的勾選也跟著消失。"""
        self.patch(self.lighthouse, {"chapter_ids": [self.ch1.pk, self.ch2.pk]})

        self.client.delete(reverse("api:chapter", args=[self.book.pk, self.ch2.pk]))

        self.assertEqual(
            list(self.lighthouse.chapters.values_list("pk", flat=True)), [self.ch1.pk]
        )

    def test_chapters_from_another_book_are_ignored(self):
        """別本書的章節編號一律忽略，不能靠猜編號把設定綁到別人的章節上。"""
        other = Book.objects.create(owner=self.user, title="別本")
        outsider = Chapter.objects.create(book=other, order=1, title="別章")

        self.patch(self.lighthouse, {"chapter_ids": [self.ch1.pk, outsider.pk]})

        self.assertEqual(
            list(self.lighthouse.chapters.values_list("pk", flat=True)), [self.ch1.pk]
        )

    def test_a_request_without_picks_leaves_them_untouched(self):
        """請求裡沒帶勾選就完全不動它。"""
        self.patch(self.lighthouse, {"chapter_ids": [self.ch2.pk]})
        self.patch(self.lighthouse, {"summary": "只改簡介"})

        self.assertEqual(
            list(self.lighthouse.chapters.values_list("pk", flat=True)), [self.ch2.pk]
        )

    # ── 寫進提示 ──────────────────────────────────────────────────────

    def test_props_follow_the_characters_in_the_generation_prompt(self):
        """提示裡物件設定接在角色設定之後——人先於物，讀起來才順。"""
        Character.objects.create(book=self.book, name="沈晝", role="lead")

        message = services.generation_messages(self.book, self.ch1, 3000)[-1]["content"]

        self.assertLess(message.index("沈晝"), message.index("霧海燈塔"))
        self.assertIn(services.PROP_HEADING, message)

    def test_the_prompt_carries_the_summary_and_the_details(self):
        """一句話簡介與細項都要進得了提示。"""
        self.patch(self.lighthouse, {
            "profile": "終年不熄。",
            "prompt_details": [{"label": "來歷", "value": "百年前建的"}],
        })

        message = services.generation_messages(self.book, self.ch1, 3000)[-1]["content"]

        self.assertIn("【物件】霧海燈塔——一座塔", message)
        self.assertIn("- 來歷: 百年前建的", message)
        self.assertIn("終年不熄。", message)

    def test_reordering_props_reorders_the_prompt(self):
        """拖動排序之後，提示裡的順序跟著換。"""
        ship = Prop.objects.create(book=self.book, name="無名船", sort_order=2)

        response = self.client.put(
            reverse("api:prop_order", args=[self.book.pk]),
            data=json.dumps({"ids": [ship.pk, self.lighthouse.pk]}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        message = services.generation_messages(self.book, self.ch1, 3000)[-1]["content"]
        self.assertLess(message.index("無名船"), message.index("霧海燈塔"))

    def test_the_id_list_must_match_the_books_props_exactly(self):
        """換序的 id 清單必須與這本書的物件完全對應，少一個多一個都整批拒絕。"""
        response = self.client.put(
            reverse("api:prop_order", args=[self.book.pk]),
            data=json.dumps({"ids": [self.lighthouse.pk, self.lighthouse.pk + 999]}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)

    # ── AI 補完 ───────────────────────────────────────────────────────

    def fill(self, prop, instruction="把設定補完整"):
        """打一次「AI 補完提示」，測試都從這個入口進去。"""
        return self.client.post(
            self.suggest_url(prop),
            data=json.dumps({
                "instruction": instruction,
                "labels": ["外觀與材質"],
                "values": [""],
                "supplement": "",
            }),
            content_type="application/json",
        )

    def sent_message(self, mock) -> str:
        """取出替身收到的 user 訊息，用來檢查提示裡帶了什麼。"""
        return mock.call_args[0][1][-1]["content"]

    def test_filling_a_prop_writes_the_fields_back(self):
        """AI 補完物件之後，欄位內容真的寫回資料庫。"""
        answer = {
            "fields": [{"label": "外觀與材質", "value": "花崗岩"}],
            "supplement": "塔身有裂縫。",
        }
        with self.reply(answer):
            response = self.fill(self.lighthouse)

        self.assertEqual(response.status_code, 201)
        self.lighthouse.refresh_from_db()
        self.assertEqual(
            [(d.label, d.value) for d in self.lighthouse.prompt_details.all()],
            [("外觀與材質", "花崗岩")],
        )
        self.assertEqual(self.lighthouse.profile, "塔身有裂縫。")

    def test_the_prop_brief_leaves_out_the_plot_the_globals_and_the_cast(self):
        """物件比較獨立：全局設定、角色與各章劇情都不送過去，只留書名分類簡介。"""
        Character.objects.create(book=self.book, name="沈晝", role="lead")
        self.client.patch(
            reverse("api:chapter", args=[self.book.pk, self.ch1.pk]),
            data=json.dumps({"prompt": "主角登塔"}),
            content_type="application/json",
        )

        with patch(
            "books.services.complete_chat",
            return_value=json.dumps({"fields": [{"label": "來歷", "value": "百年"}], "supplement": ""}),
        ) as mock:
            self.fill(self.lighthouse)
        message = self.sent_message(mock)

        self.assertIn("《物件測試》", message)
        self.assertIn("霧海與燈塔。", message)
        self.assertNotIn("全書都在下雨", message)
        self.assertNotIn("沈晝", message)
        self.assertNotIn("主角登塔", message)

    def test_the_other_props_come_along_so_nothing_gets_duplicated(self):
        """補完時看得到其他物件，才不會生出兩個一模一樣的東西。"""
        Prop.objects.create(book=self.book, name="無名船", summary="不該存在的船")

        with patch(
            "books.services.complete_chat",
            return_value=json.dumps({"fields": [{"label": "來歷", "value": "百年"}], "supplement": ""}),
        ) as mock:
            self.fill(self.lighthouse)
        message = self.sent_message(mock)

        self.assertIn("無名船", message)
        self.assertNotIn("【物件】霧海燈塔", message)   # 不拿自己當自己的參考

    def test_a_blank_prop_card_gets_a_name_and_a_summary(self):
        """空白的物件卡片：模型連名稱與一句話簡介都要一起想。"""
        blank = Prop.objects.create(book=self.book, name=site_text("prop.untitled"))
        answer = {
            "name": "拾光燈",
            "summary": "會記住看過的人的燈",
            "fields": [{"label": "外觀與材質", "value": "黃銅"}],
            "supplement": "",
        }
        with self.reply(answer):
            response = self.fill(blank, instruction="")

        self.assertEqual(response.status_code, 201)
        blank.refresh_from_db()
        self.assertEqual(blank.name, "拾光燈")
        self.assertEqual(blank.summary, "會記住看過的人的燈")
        self.assertEqual(response.json()["name"], "拾光燈")

    def test_a_prop_the_author_named_keeps_its_name(self):
        """作者已經命名的物件，補完不會改掉它的名字。"""
        answer = {
            "name": "模型自己取的",
            "fields": [{"label": "外觀與材質", "value": "花崗岩"}],
            "supplement": "",
        }
        with self.reply(answer):
            self.fill(self.lighthouse)

        self.lighthouse.refresh_from_db()
        self.assertEqual(self.lighthouse.name, "霧海燈塔")

    def test_filling_a_prop_never_touches_its_chapter_picks(self):
        """補完只動設定欄位，出場章節的勾選一個都不碰。"""
        self.patch(self.lighthouse, {"chapter_ids": [self.ch2.pk]})
        answer = {"fields": [{"label": "外觀與材質", "value": "花崗岩"}], "supplement": ""}

        with self.reply(answer):
            self.fill(self.lighthouse)

        self.assertEqual(
            list(self.lighthouse.chapters.values_list("pk", flat=True)), [self.ch2.pk]
        )

    def test_the_charge_follows_the_actual_output(self):
        """依實際產出的字數計費，不是照預扣收。"""
        answer = {"fields": [{"label": "外觀與材質", "value": "花崗岩"}], "supplement": ""}
        with self.reply(answer):
            response = self.fill(self.lighthouse)

        self.user.refresh_from_db()
        self.assertEqual(response.json()["balance"], self.user.credits)
        self.assertLess(self.user.credits, 1000)

    def test_an_unusable_answer_refunds_the_credits(self):
        """模型回了沒法用的東西就全額退還，不記帳。"""
        with patch("books.services.complete_chat", return_value="這不是 JSON"):
            response = self.fill(self.lighthouse)

        self.assertEqual(response.status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)

    # ── 本章提示的補完看得到這一章的物件 ──────────────────────────────

    def test_the_chapter_brief_carries_the_props_picked_for_that_chapter(self):
        """補章節提示時，只帶「這一章會出現的物件」，不是全部。"""
        self.patch(self.lighthouse, {"chapter_ids": [self.ch2.pk]})
        answer = {"fields": [{"label": "本段劇情", "value": "登塔"}], "supplement": ""}

        for chapter, expected in ((self.ch1, False), (self.ch2, True)):
            with self.subTest(chapter=chapter.order):
                with patch(
                    "books.services.complete_chat", return_value=json.dumps(answer)
                ) as mock:
                    self.client.post(
                        reverse("api:prompt_suggestions", args=[self.book.pk, chapter.pk]),
                        data=json.dumps({
                            "instruction": "擬一段", "labels": [], "values": [], "supplement": "",
                        }),
                        content_type="application/json",
                    )
                message = self.sent_message(mock)
                self.assertEqual("霧海燈塔" in message, expected)

    # ── 畫面 ──────────────────────────────────────────────────────────

    def test_the_studio_starts_with_writing_and_keeps_props_next_to_characters(self):
        """主流程先進內文撰寫；角色與物件設定仍相鄰，方便連續整理。"""
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.ch1.pk])
        ).content.decode("utf-8")

        navigation = page.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
        tabs = re.findall(r'data-tab-link="([^"]+)"', navigation)
        self.assertEqual(tabs[0], "write")
        self.assertEqual(tabs[tabs.index("characters") + 1], "props")

    def test_the_props_tab_renders_the_form_with_its_chapter_picks(self):
        """物件分頁渲染得出表單，包含出場章節的勾選。"""
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.ch1.pk]),
            {"tab": "props"},
        ).content.decode("utf-8")

        area = page.split("<div data-prop-forms>", 1)[1].split("</section>", 1)[0]
        form = area.split(f'data-prop-form="{self.lighthouse.pk}"', 1)[1]

        self.assertIn("data-chapter-picks-selected=", form)
        self.assertIn('data-detail-block="prop"', form)
        template = page.split('id="prop-form-template"', 1)[1].split("</template>", 1)[0]
        for chapter in (self.ch1, self.ch2):
            with self.subTest(chapter=chapter.order):
                self.assertIn(f'data-chapter-pick value="{chapter.pk}"', template)

    def test_an_untouched_prop_editor_starts_from_the_presets(self):
        """沒編過的物件編輯區從後台的起手欄位開始。"""
        blank = Prop.objects.create(book=self.book, name="新物件")
        labels = [
            preset.label
            for preset in PromptPresetField.active_for(PromptPresetField.Scope.PROP)
        ]

        self.assertTrue(labels)
        self.assertEqual(
            [row["label"] for row in prompt_rows(blank.prompt_details.all(), "prop")], labels
        )


class AiFillTests(TestCase):
    """AI 補完：依作者的指示，把內容依序填進「現有欄位」，不新增欄位。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="fill-author", password="Fill-Password-2026!", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.book = Book.objects.create(
            owner=self.user, title="補完測試", default_model=self.model,
        )
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.character = Character.objects.create(book=self.book, name="沈晝", role="main")
        self.client.force_login(self.user)

    def reply(self, payload):
        """組一份模型回應的替身內容。"""
        return patch("books.services.complete_chat", return_value=json.dumps(payload))

    def seed(self, url, rows):
        """先塞好一組欄位，當作補完前的既有內容。"""
        self.client.patch(
            url, data=json.dumps({"prompt_details": rows}), content_type="application/json",
        )

    def fill(self, url, instruction="把設定補完整", labels=None, values=None, supplement=""):
        """打一次「AI 補完提示」，測試都從這個入口進去。"""
        return self.client.post(
            url,
            data=json.dumps({
                "instruction": instruction,
                "labels": labels if labels is not None else ["世界觀", "禁則"],
                "values": values if values is not None else ["霧海", ""],
                "supplement": supplement,
            }),
            content_type="application/json",
        )

    # ── 核心行為 ──────────────────────────────────────────────────────

    def test_the_model_decides_the_final_shape_of_the_fields(self):
        """欄位最後長什麼樣由模型決定；作者排的只是參考。"""
        answer = {
            "fields": [
                {"label": "世界觀", "value": "霧海，終年不散"},
                {"label": "禁則", "value": "不可以死人"},
                {"label": "配樂", "value": "低限電子"},      # 自己多加的
            ],
            "supplement": "節奏偏慢。",
        }
        with self.reply(answer):
            response = self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(response.status_code, 201)
        self.book.refresh_from_db()
        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()],
            [("世界觀", "霧海，終年不散"), ("禁則", "不可以死人"), ("配樂", "低限電子")],
        )
        self.assertEqual(self.book.global_prompt, "節奏偏慢。")

    def test_the_model_may_drop_rename_and_reorder_the_original_fields(self):
        """模型可以刪、可以改名、可以調換順序——但作者寫下的內容不能弄丟。"""
        answer = {
            "fields": [
                {"label": "禁則", "value": "不可以死人"},        # 換到前面
                {"label": "世界設定", "value": "霧海"},          # 改名
            ],
            "supplement": "",
        }
        with self.reply(answer):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.book.refresh_from_db()
        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()],
            [("禁則", "不可以死人"), ("世界設定", "霧海")],
        )

    def test_everything_can_be_moved_into_the_supplement(self):
        """不適合切成欄位的整段敘述，可以整批歸到「補充內容」。"""
        answer = {"fields": [], "supplement": "整段敘述，不切欄位。"}
        with self.reply(answer):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.book.refresh_from_db()
        self.assertFalse(self.book.prompt_details.exists())
        self.assertEqual(self.book.global_prompt, "整段敘述，不切欄位。")

    def test_empty_fields_and_duplicate_labels_are_dropped(self):
        """空欄位與重複的欄位名要濾掉，不要留一堆填了「無」「待補」的列。"""
        answer = {
            "fields": [
                {"label": "世界觀", "value": "霧海"},
                {"label": "禁則", "value": "   "},          # 沒有內容
                {"label": "世界觀", "value": "重複的一列"},   # 同名
            ],
            "supplement": "",
        }
        with self.reply(answer):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(
            [(d.label, d.value) for d in self.book.prompt_details.all()], [("世界觀", "霧海")],
        )

    def test_a_completely_empty_result_refunds_instead_of_wiping_the_author(self):
        """模型什麼都沒回時退還點數，絕不能把作者原本寫的東西清空。"""
        self.seed(
            reverse("api:book", args=[self.book.pk]),
            [{"label": "世界觀", "value": "作者自己寫的，不能被清掉"}],
        )
        before = User.objects.get(pk=self.user.pk).credits

        with self.reply({"fields": [], "supplement": ""}):
            response = self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(response.status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, before)
        self.assertEqual(
            [d.value for d in self.book.prompt_details.all()], ["作者自己寫的，不能被清掉"],
        )

    def test_unparsable_output_refunds_the_credits(self):
        """解析不出來就全額退還、不記帳。"""
        before = self.user.credits
        with patch("books.services.complete_chat", return_value="這不是 JSON"):
            response = self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(response.status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, before)
        self.assertFalse(self.book.prompt_details.exists())

    def test_the_field_list_is_offered_as_a_suggestion_not_a_rule(self):
        """提示裡要講明欄位清單只是建議，不是必須照抄的規格。"""
        messages = services.prompt_fill_messages(
            subject="測試", context=[], labels=["世界觀"], values=["霧海"],
            supplement="", instruction="",
        )
        system, user = messages[0]["content"], messages[1]["content"]

        self.assertIn("只是**參考**", system)
        self.assertIn("由你依這一筆的實際需要決定", system)
        self.assertIn("絕對不能弄丟", system)      # 但作者寫的東西要留著
        self.assertIn("僅供參考，可增刪、改名、調換順序", user)
        self.assertIn("意思一定要留著", user)

    # ── 一片空白時：主動構思，而不是把欄位名抄回去 ────────────────────

    def sent_prompt(self, url, **payload):
        """取出替身收到的提示全文，用來檢查提示裡帶了什麼。"""
        captured = {}

        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的模型呼叫。"""
            captured["messages"] = messages
            return json.dumps({"fields": [{"label": "甲", "value": "1"}], "supplement": ""})

        body = {"instruction": "", "labels": ["章節目標"], "values": [""], "supplement": ""}
        body.update(payload)
        with patch("books.services.complete_chat", side_effect=fake):
            self.client.post(url, data=json.dumps(body), content_type="application/json")
        return captured["messages"]

    def test_a_blank_chapter_asks_the_model_to_invent_the_next_stretch_of_plot(self):
        """空白的本章提示：要模型主動構思接得上前文的新劇情，不是把欄位名抄回去。"""
        messages = self.sent_prompt(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk])
        )
        system, user = messages[0]["content"], messages[-1]["content"]

        self.assertIn("主動構思", system)
        self.assertIn("構思出新的一段劇情", user)
        self.assertIn("接得上前面的章節", user)
        self.assertIn("不要重複前面章節已經演過的內容", user)
        self.assertNotIn("請依上述資訊整理出完整的一份", user)

    def test_a_blank_character_and_a_blank_global_get_their_own_brief(self):
        """空白的角色與空白的全局各有各的說明，不共用同一句話。"""
        cases = (
            (
                reverse(
                    "api:character_profile_suggestions",
                    args=[self.book.pk, self.character.pk],
                ),
                "構思一份完整的角色設定",
            ),
            (
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                "構思一份完整的",
            ),
        )
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertIn(expected, self.sent_prompt(url)[-1]["content"])

    def test_something_already_written_goes_back_to_tidying_up(self):
        """已經寫了東西就回到「整理」模式，不再重新發明。"""
        messages = self.sent_prompt(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
            values=["主角進城"],
        )
        user = messages[-1]["content"]

        self.assertIn("請依上述資訊整理出完整的一份", user)
        self.assertNotIn("構思出新的一段劇情", user)

    def test_an_instruction_always_wins_over_the_blank_brief(self):
        """作者當場寫的指示優先於「空白時主動構思」的預設說明。"""
        user = self.sent_prompt(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
            instruction="這章要下雨",
        )[-1]["content"]

        self.assertIn("這章要下雨", user)
        self.assertNotIn("構思出新的一段劇情", user)

    # ── 未命名的章由模型順便取名 ──────────────────────────────────────

    def test_an_untitled_chapter_gets_a_name_from_the_model(self):
        """還沒命名的章節，補完時順便請模型取一個章名。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(title=site_text("book.untitled"))
        answer = {
            "fields": [{"label": "本段劇情", "value": "主角進城"}],
            "supplement": "",
            "title": "進城",
        }

        with self.reply(answer):
            response = self.client.post(
                reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
                data=json.dumps({
                    "instruction": "", "labels": ["本段劇情"], "values": [""], "supplement": "",
                }),
                content_type="application/json",
            )

        self.assertEqual(response.json()["title"], "進城")
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, "進城")

    def test_a_chapter_the_author_named_keeps_its_title(self):
        """作者已經取好章名的章節，補完不會改掉它。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(title="作者自己取的")
        answer = {
            "fields": [{"label": "本段劇情", "value": "主角進城"}],
            "supplement": "",
            "title": "模型想取的",
        }

        with self.reply(answer):
            response = self.client.post(
                reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
                data=json.dumps({
                    "instruction": "", "labels": ["本段劇情"], "values": [""], "supplement": "",
                }),
                content_type="application/json",
            )

        self.assertEqual(response.json()["title"], "作者自己取的")
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, "作者自己取的")

    def test_only_an_untitled_chapter_asks_for_a_name(self):
        """只有未命名的章節才會多要一個章名，其他情況不加這個欄位。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(title=site_text("book.untitled"))
        untitled = self.sent_prompt(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk])
        )[-1]["content"]

        Chapter.objects.filter(pk=self.chapter.pk).update(title="已經有名字")
        named = self.sent_prompt(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk])
        )[-1]["content"]

        self.assertIn('請在 JSON 最上層加一個 "title"', untitled)
        self.assertNotIn('"title"', named)

    def test_only_the_chapter_editor_ever_asks_for_a_title(self):
        """章名這個額外欄位只出現在章節編輯區，全局與角色那兩區不會有。"""
        for url in (
            reverse("api:book_prompt_suggestions", args=[self.book.pk]),
            reverse(
                "api:character_profile_suggestions", args=[self.book.pk, self.character.pk]
            ),
        ):
            with self.subTest(url=url):
                self.assertNotIn('"title"', self.sent_prompt(url)[-1]["content"])

    # ── 全空的角色卡：由模型構思一個新角色，連名字一起給 ──────────────

    def blank_character(self):
        """建一個什麼都還沒填的空白角色。"""
        return Character.objects.create(
            book=self.book, name=site_text("character.untitled"), role="main",
        )

    def test_a_blank_character_card_asks_the_model_to_invent_someone_new(self):
        """空白的角色卡片：請模型依既有劇情想一個新的人出來。"""
        blank = self.blank_character()

        user = self.sent_prompt(
            reverse("api:character_profile_suggestions", args=[self.book.pk, blank.pk])
        )[-1]["content"]

        self.assertIn("連名字都還沒取", user)
        self.assertIn("這個故事現在還缺什麼樣的人", user)
        self.assertIn("不要與既有角色重複或撞名", user)
        self.assertIn('請在 JSON 最上層加 "name"', user)
        self.assertIn('"summary"', user)

    def test_the_model_names_the_new_character_and_the_list_gets_a_subtitle(self):
        """新角色由模型命名，左欄清單也跟著出現一句話簡介。"""
        blank = self.blank_character()
        answer = {
            "fields": [{"label": "身分／定位", "value": "教會的內線"}],
            "supplement": "",
            "name": "秦九",
            "summary": "教會安插在公安裡的內線",
        }

        with self.reply(answer):
            response = self.client.post(
                reverse("api:character_profile_suggestions", args=[self.book.pk, blank.pk]),
                data=json.dumps({
                    "instruction": "", "labels": ["身分／定位"], "values": [""], "supplement": "",
                }),
                content_type="application/json",
            )

        body = response.json()
        self.assertEqual(body["name"], "秦九")
        self.assertEqual(body["summary"], "教會安插在公安裡的內線")
        blank.refresh_from_db()
        self.assertEqual(blank.name, "秦九")
        self.assertEqual(blank.summary, "教會安插在公安裡的內線")

    def test_a_character_the_author_named_keeps_its_name_and_summary(self):
        """作者已經命名的角色，名字與簡介都保住。"""
        named = Character.objects.create(
            book=self.book, name="作者取的", summary="作者寫的一句話", role="main",
        )
        answer = {
            "fields": [{"label": "性格", "value": "寡言"}],
            "supplement": "",
            "name": "模型想取的",
            "summary": "模型想寫的",
        }

        with self.reply(answer):
            response = self.client.post(
                reverse("api:character_profile_suggestions", args=[self.book.pk, named.pk]),
                data=json.dumps({
                    "instruction": "", "labels": ["性格"], "values": [""], "supplement": "",
                }),
                content_type="application/json",
            )

        self.assertEqual(response.json()["name"], "作者取的")
        named.refresh_from_db()
        self.assertEqual(named.name, "作者取的")
        self.assertEqual(named.summary, "作者寫的一句話")

    def test_a_named_character_with_no_summary_still_gets_one(self):
        """有名字但還沒有簡介的角色，補完時要補上簡介。"""
        named = Character.objects.create(book=self.book, name="有名字沒簡介", role="main")
        answer = {
            "fields": [{"label": "性格", "value": "寡言"}],
            "supplement": "",
            "summary": "模型補的一句話",
        }

        with self.reply(answer):
            self.client.post(
                reverse("api:character_profile_suggestions", args=[self.book.pk, named.pk]),
                data=json.dumps({
                    "instruction": "", "labels": ["性格"], "values": [""], "supplement": "",
                }),
                content_type="application/json",
            )

        named.refresh_from_db()
        self.assertEqual(named.name, "有名字沒簡介")
        self.assertEqual(named.summary, "模型補的一句話")

    def test_naming_output_counts_towards_the_charge(self):
        """命名產出的字數也算進計費——那也是模型寫出來的字。"""
        blank = self.blank_character()
        answer = {"fields": [], "supplement": "", "name": "秦九", "summary": "教會的內線"}
        before = self.user.credits

        with self.reply(answer):
            response = self.client.post(
                reverse("api:character_profile_suggestions", args=[self.book.pk, blank.pk]),
                data=json.dumps({
                    "instruction": "", "labels": [], "values": [], "supplement": "",
                }),
                content_type="application/json",
            )

        # 只有名字與一句話也算產出，不會因為欄位是空的就免費
        self.assertEqual(response.status_code, 201)
        self.user.refresh_from_db()
        self.assertGreater(before - self.user.credits, 0)

    # ── 計費：沒有固定費用，依實際產出的字數算 ────────────────────────

    def test_the_charge_follows_the_actual_output(self):
        """依實際產出的字數計費，不是照預扣收。"""
        answer = {
            "fields": [{"label": "世界觀", "value": "霧" * 300}],   # 欄位名 3 字 + 內容 300 字
            "supplement": "補" * 197,
            "title": "",
        }
        before = self.user.credits

        with self.reply(answer):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        # 共 500 字、費率 10/千字 → 5 credits
        self.user.refresh_from_db()
        self.assertEqual(before - self.user.credits, 5)
        self.assertEqual(self.user.transactions.get().delta, -5)

    def test_a_bigger_answer_costs_more_than_a_smaller_one(self):
        """回得多就收得多，計費真的跟著字數走。"""
        def charge(chars):
            """取出這一次實際扣了多少 credits。"""
            user = User.objects.create_user(birth_date="1990-01-01", username=f"u{chars}", credits=1000)
            book = Book.objects.create(
                owner=user, title="計費", default_model=self.model,
            )
            self.client.force_login(user)
            with self.reply({"fields": [{"label": "甲", "value": "字" * chars}], "supplement": ""}):
                self.fill(reverse("api:book_prompt_suggestions", args=[book.pk]))
            user.refresh_from_db()
            return 1000 - user.credits

        self.assertLess(charge(200), charge(1200))

    def test_the_charge_never_exceeds_the_reserved_estimate(self):
        """預扣就是單次上限，模型寫爆了也不加收。"""
        # 產出遠超過預估字數時，超出的部分不加收
        answer = {"fields": [{"label": "甲", "value": "字" * 9000}], "supplement": ""}
        before = self.user.credits

        with self.reply(answer):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.user.refresh_from_db()
        ceiling = self.model.estimate_cost(SUGGEST_ESTIMATE_CHARS)
        self.assertEqual(before - self.user.credits, ceiling)

    def test_all_three_editors_use_the_model_picked_in_the_book_settings(self):
        """三個編輯區一律用作品在「全局設定」選的那顆模型。"""
        other = LlmModel.objects.create(
            name="別的模型", vendor="Test", openrouter_id="test/other",
            rate_per_kchars=99, is_active=True,
        )
        Book.objects.filter(pk=self.book.pk).update(default_model=other)
        captured = {}

        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的模型呼叫。"""
            captured.setdefault("ids", []).append(model_id)
            return json.dumps({"fields": [{"label": "甲", "value": "1"}], "supplement": ""})

        urls = (
            reverse("api:book_prompt_suggestions", args=[self.book.pk]),
            reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
            reverse(
                "api:character_profile_suggestions", args=[self.book.pk, self.character.pk]
            ),
        )
        with patch("books.services.complete_chat", side_effect=fake):
            for url in urls:
                self.fill(url)

        self.assertEqual(captured["ids"], ["test/other"] * 3)

    def test_a_book_whose_model_was_deactivated_falls_back(self):
        """作品選的模型被後台下架時，退回任一啟用中的模型，不要整個失敗。"""
        self.model.is_active = False
        self.model.save()
        spare = LlmModel.objects.create(
            name="備用", vendor="Test", openrouter_id="test/spare",
            rate_per_kchars=5, is_active=True,
        )

        captured = {}

        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的模型呼叫。"""
            captured["id"] = model_id
            return json.dumps({"fields": [{"label": "甲", "value": "1"}], "supplement": ""})

        with patch("books.services.complete_chat", side_effect=fake):
            self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(captured["id"], spare.openrouter_id)

    def test_not_enough_credits_for_the_estimate_is_a_402(self):
        """餘額不足以支付預扣時回 402，並在呼叫模型之前就擋下。"""
        self.user.credits = 1
        self.user.save(update_fields=["credits"])

        with patch("books.services.complete_chat") as mocked:
            response = self.fill(reverse("api:book_prompt_suggestions", args=[self.book.pk]))

        self.assertEqual(response.status_code, 402)
        mocked.assert_not_called()

    def test_the_admin_no_longer_carries_a_fixed_suggest_cost(self):
        """AI 補完已改成依字數計費，後台不該再留一個固定費用的欄位。"""
        config = SiteConfiguration.get()

        self.assertFalse(hasattr(config, "suggest_cost"))
        self.assertFalse(hasattr(config, "suggest_model"))

    # ── 三個編輯區一樣的邏輯 ──────────────────────────────────────────

    def test_all_three_editors_fill_their_own_fields(self):
        """三個編輯區各補各的欄位，不會互相寫錯地方。"""
        answer = {
            "fields": [{"label": "甲", "value": "1"}, {"label": "乙", "value": "2"}],
            "supplement": "補充",
        }
        cases = (
            (
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                lambda: (self.book, self.book.prompt_details, "global_prompt"),
            ),
            (
                reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
                lambda: (self.chapter, self.chapter.prompt_details, "prompt"),
            ),
            (
                reverse(
                    "api:character_profile_suggestions",
                    args=[self.book.pk, self.character.pk],
                ),
                lambda: (self.character, self.character.prompt_details, "profile"),
            ),
        )
        for url, resolve in cases:
            with self.subTest(url=url):
                with self.reply(answer):
                    response = self.fill(url, labels=["甲", "乙"], values=["", ""])

                self.assertEqual(response.status_code, 201)
                obj, manager, field = resolve()
                obj.refresh_from_db()
                self.assertEqual(
                    [(d.label, d.value) for d in manager.all()], [("甲", "1"), ("乙", "2")],
                )
                self.assertEqual(getattr(obj, field), "補充")

    def test_filling_a_character_never_touches_its_chapter_picks(self):
        """補角色只動設定欄位，出場章節的勾選一個都不碰。"""
        self.character.chapters.set([self.chapter])
        answer = {"fields": [{"label": "性格", "value": "寡言"}], "supplement": ""}

        with self.reply(answer):
            self.fill(
                reverse(
                    "api:character_profile_suggestions",
                    args=[self.book.pk, self.character.pk],
                ),
                labels=["性格"],
                values=[""],
            )

        self.assertEqual([c.pk for c in self.character.chapters.all()], [self.chapter.pk])

    def test_the_instruction_reaches_the_model(self):
        """對話框裡寫的指示要真的送到模型手上。"""
        answer = {"fields": [], "supplement": ""}
        with self.reply(answer) as mocked:
            self.fill(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                instruction="寫得再冷一點",
            )

        user_message = mocked.call_args.args[1][-1]["content"]
        self.assertIn("寫得再冷一點", user_message)

    def test_the_button_sits_in_the_detail_header_of_every_editor(self):
        """四個編輯區的「AI 補完」按鈕都在細項的右上角，位置一致。"""
        url = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])
        for tab, scope in (("settings", "global"), ("write", "chapter"), ("characters", "character")):
            with self.subTest(tab=tab):
                page = self.client.get(url, {"tab": tab}).content.decode("utf-8")
                head = page.split(f'data-detail-block="{scope}"', 1)[1].split(
                    "detail-hint", 1
                )[0]
                self.assertIn("data-detail-ai", head)


class ReorderTests(TestCase):
    """章節與主要角色都能整批換序；章次與提示順序跟著新順序走。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="order-author", password="Order-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="排序測試")
        self.chapters = [
            Chapter.objects.create(
                book=self.book, order=i, title=f"原第{i}章",
                content=f"第{i}章內文", status=Chapter.Status.DONE,
            )
            for i in (1, 2, 3)
        ]
        self.lead = Character.objects.create(book=self.book, name="主角", role="lead")
        self.m1 = Character.objects.create(book=self.book, name="甲配角", role="main", sort_order=1)
        self.m2 = Character.objects.create(book=self.book, name="乙配角", role="main", sort_order=2)
        self.client.force_login(self.user)

    def put(self, url, ids):
        """打一次 PUT（整批換序），測試都從這個入口進去。"""
        return self.client.put(
            url, data=json.dumps({"ids": ids}), content_type="application/json",
        )

    def test_chapters_reorder_and_renumber_by_the_new_positions(self):
        """章節換序後章次跟著重編，第幾章永遠等於它在清單裡的位置。"""
        c1, c2, c3 = self.chapters

        response = self.put(
            reverse("api:chapter_order", args=[self.book.pk]), [c3.pk, c1.pk, c2.pk],
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["chapters"],
            [
                {"id": c3.pk, "display_no": "第一章"},
                {"id": c1.pk, "display_no": "第二章"},
                {"id": c2.pk, "display_no": "第三章"},
            ],
        )
        self.assertEqual(
            list(self.book.chapters.order_by("order").values_list("pk", flat=True)),
            [c3.pk, c1.pk, c2.pk],
        )

    def test_generation_context_follows_the_new_order(self):
        """換序之後，生成時帶的前情也照新順序走。"""
        c1, c2, c3 = self.chapters
        self.put(reverse("api:chapter_order", args=[self.book.pk]), [c2.pk, c3.pk, c1.pk])

        c1.refresh_from_db()
        message = services.generation_messages(self.book, c1, 3000)[-1]["content"]

        # c1 現在排最後，前面兩章照新順序列為已完成章節
        self.assertIn("已完成章節：第一章〈原第2章〉、第二章〈原第3章〉", message)
        self.assertIn("第3章內文", message)   # 前一章結尾節錄來自新順序的前一章

    def test_the_id_list_must_match_the_books_chapters_exactly(self):
        """id 清單必須與這本書的章節完全對應，少一個多一個都整批拒絕。"""
        c1, c2, c3 = self.chapters
        other = Book.objects.create(owner=self.user, title="別本")
        stranger = Chapter.objects.create(book=other, order=1, title="外人")
        url = reverse("api:chapter_order", args=[self.book.pk])

        for bad in (
            [c1.pk, c2.pk],                       # 少一章
            [c1.pk, c2.pk, c3.pk, stranger.pk],   # 多了別本的章
            [c1.pk, c2.pk, stranger.pk],          # 換成別本的章
            [c1.pk, c1.pk, c2.pk],                # 重複
            "not-a-list",
        ):
            with self.subTest(bad=bad):
                response = self.put(url, bad)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(
            list(self.book.chapters.order_by("order").values_list("pk", flat=True)),
            [c1.pk, c2.pk, c3.pk],
        )

    def test_someone_elses_book_is_a_404(self):
        """別人的作品一律 404。"""
        outsider = User.objects.create_user(birth_date="1990-01-01", username="order-outsider")
        self.client.force_login(outsider)

        response = self.put(
            reverse("api:chapter_order", args=[self.book.pk]),
            [c.pk for c in self.chapters],
        )

        self.assertEqual(response.status_code, 404)

    def test_main_characters_reorder_and_prompts_follow(self):
        """主要角色換序後，寫進提示的順序跟著換。"""
        response = self.put(
            reverse("api:character_order", args=[self.book.pk]), [self.m2.pk, self.m1.pk],
        )

        self.assertEqual(response.status_code, 200)
        message = services.generation_messages(self.book, self.chapters[0], 3000)[-1]["content"]
        self.assertLess(message.index("主角"), message.index("乙配角"))
        self.assertLess(message.index("乙配角"), message.index("甲配角"))

    def test_the_lead_is_not_part_of_the_orderable_list(self):
        """主角固定排最前面，不參與拖動，也不能混進換序清單。"""
        url = reverse("api:character_order", args=[self.book.pk])

        for bad in (
            [self.lead.pk, self.m1.pk, self.m2.pk],   # 主角混進來
            [self.m1.pk],                              # 少一個
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.put(url, bad).status_code, 400)


class DeleteAnywhereTests(TestCase):
    """任何一章都能刪，之後的章節自動遞補章次；唯一的一章也能刪，生成中不可刪。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="cut-author", password="Cut-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="刪章測試")
        self.chapters = [
            Chapter.objects.create(book=self.book, order=i, title=f"第{i}章原稿")
            for i in (1, 2, 3)
        ]
        self.client.force_login(self.user)

    def delete(self, chapter):
        """打一次 DELETE，測試都從這個入口進去。"""
        return self.client.delete(
            reverse("api:chapter", args=[self.book.pk, chapter.pk]),
        )

    def test_a_middle_chapter_can_go_and_the_rest_close_ranks(self):
        """刪中間一章，後面的章節往前遞補章次。"""
        c1, c2, c3 = self.chapters

        response = self.delete(c2)

        self.assertEqual(response.status_code, 200)
        # 退回前一章
        self.assertIn(f"/my/books/{self.book.pk}/chapters/{c1.pk}/", response.json()["next"])
        remaining = list(self.book.chapters.order_by("order"))
        self.assertEqual([(c.pk, c.order) for c in remaining], [(c1.pk, 1), (c3.pk, 2)])
        self.assertEqual(remaining[1].display_no, "第二章")

    def test_deleting_the_first_chapter_moves_you_to_the_new_first(self):
        """刪第一章時前進到遞補上來的那一章，畫面要有地方去。"""
        c1, c2, c3 = self.chapters

        response = self.delete(c1)

        self.assertIn(f"/my/books/{self.book.pk}/chapters/{c2.pk}/", response.json()["next"])
        self.assertEqual(
            [(c.pk, c.order) for c in self.book.chapters.order_by("order")],
            [(c2.pk, 1), (c3.pk, 2)],
        )

    def test_the_last_remaining_chapter_can_go_too(self):
        """唯一的一章也刪得掉；沒有鄰章可退時回工作台入口。"""
        c1, c2, c3 = self.chapters
        self.delete(c3)
        self.delete(c2)

        response = self.delete(c1)

        self.assertEqual(response.status_code, 200)
        # 沒有鄰章可退，回工作台入口
        self.assertEqual(
            response.json()["next"], reverse("books:studio", args=[self.book.pk])
        )
        self.assertFalse(self.book.chapters.exists())

    def test_the_studio_hands_back_a_blank_first_chapter_after_the_last_one_goes(self):
        """刪光之後回到工作台，會拿到一章空白的第一章重新開始。"""
        for chapter in reversed(self.chapters):
            self.delete(chapter)

        response = self.client.get(
            reverse("books:studio", args=[self.book.pk]), follow=True
        )

        self.assertEqual(response.status_code, 200)
        fresh = self.book.chapters.get()
        self.assertEqual(fresh.order, 1)
        self.assertEqual(fresh.content, "")
        self.assertEqual(fresh.status, Chapter.Status.DRAFT)

    def test_a_generating_chapter_cannot_be_deleted(self):
        """生成中的章節刪不掉——串流正在寫它。"""
        c2 = self.chapters[1]
        Chapter.objects.filter(pk=c2.pk).update(status=Chapter.Status.GENERATING)

        response = self.delete(c2)

        self.assertEqual(response.status_code, 409)
        self.assertTrue(self.book.chapters.filter(pk=c2.pk).exists())


class BookDeleteTests(TestCase):
    """作者可以從工作台整本刪除；生成中不可刪，帳務流水不受影響。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="close-author", password="Close-Password-2026!", credits=100,
        )
        self.book = Book.objects.create(owner=self.user, title="要收掉的書")
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.character = Character.objects.create(book=self.book, name="主角", role="lead")
        self.client.force_login(self.user)

    def test_new_books_start_private(self):
        """新作品一律從私人開始。"""
        book = Book.objects.create(owner=self.user, title="新書")
        self.assertFalse(book.is_public)

    def test_deleting_a_book_takes_everything_with_it_but_not_the_ledger(self):
        """整本刪除會帶走章節、角色與物件，但點數流水留著——帳不能因為刪書就消失。"""
        self.user.add_credits(50, "測試入帳")
        tx_count = self.user.transactions.count()

        response = self.client.delete(reverse("api:book", args=[self.book.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["next"], reverse("books:my_books"))
        self.assertFalse(Book.objects.filter(pk=self.book.pk).exists())
        self.assertFalse(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.assertFalse(Character.objects.filter(pk=self.character.pk).exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 150)
        self.assertEqual(self.user.transactions.count(), tx_count)

    def test_a_generating_chapter_blocks_the_whole_book(self):
        """只要有一章在生成中，整本就不能刪。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(
            status=Chapter.Status.GENERATING,
        )

        response = self.client.delete(reverse("api:book", args=[self.book.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())

    def test_someone_elses_book_is_a_404(self):
        """別人的作品一律 404。"""
        outsider = User.objects.create_user(birth_date="1990-01-01", username="close-outsider")
        self.client.force_login(outsider)

        response = self.client.delete(reverse("api:book", args=[self.book.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())

    def test_the_button_and_dialog_render_in_the_settings_tab(self):
        """刪除按鈕與確認對話框都在全局設定分頁裡。"""
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
            {"tab": "settings"},
        ).content.decode("utf-8")

        self.assertIn('id="delete-book-btn"', page)
        self.assertIn('id="book-delete-dialog"', page)
        self.assertIn("要收掉的書", page)

    def test_chapter_and_main_lists_are_draggable(self):
        """章節與角色清單都要掛上可拖動的標記。"""
        Chapter.objects.create(book=self.book, order=2, title="第二章")
        Character.objects.create(book=self.book, name="配角", role="main")
        url = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])

        write = self.client.get(url).content.decode("utf-8")
        chars = self.client.get(url, {"tab": "characters"}).content.decode("utf-8")

        chapter_list = write.split("data-chapter-list", 1)[1].split("add-chapter-btn", 1)[0]
        self.assertEqual(chapter_list.count("data-chapter-item"), 2)
        self.assertEqual(chapter_list.count('draggable="true"'), 2)
        lead_item = chars.split('data-character-list="lead"', 1)[1].split(
            'data-character-list="main"', 1
        )[0]
        main_list = chars.split('data-character-list="main"', 1)[1].split("</div>", 1)[0]
        self.assertNotIn("draggable", lead_item)
        self.assertIn('draggable="true"', main_list)


class ExpandModeTests(TestCase):
    """重新生成的「延伸加長」：脈絡不動、只補細節，篇幅至少拉到預設單章字數。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="expand-author", password="Expand-Password-2026!", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        SiteConfiguration.objects.create(
            openrouter_api_key="test-key", default_chapter_chars=4000,
        )
        self.book = Book.objects.create(
            owner=self.user, title="延伸測試", default_model=self.model,
        )
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="用餐",
            content="原稿內文。" * 100, status=Chapter.Status.DONE, word_count=500,
        )
        self.client.force_login(self.user)

    def generate(self, payload):
        """打一次章節生成，測試都從這個入口進去。"""
        return self.client.post(
            reverse("api:generations", args=[self.book.pk, self.chapter.pk]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    # ── 目標篇幅的規則 ────────────────────────────────────────────────

    def test_target_is_at_least_the_default_chapter_length(self):
        """延伸加長的目標篇幅至少是後台設定的預設單章字數。"""
        self.assertEqual(expansion_target_chars(4000, "短" * 500), 4000)

    def test_a_long_chapter_still_grows_by_a_quarter(self):
        """原文已經超過預設字數時，至少再加四分之一。"""
        self.assertEqual(expansion_target_chars(4000, "字" * 4800), 6000)

    # ── 訊息內容 ──────────────────────────────────────────────────────

    def test_expansion_messages_carry_the_full_text_and_the_floor(self):
        """擴寫要把整章原文與篇幅下限一起送出去。"""
        messages = services.expansion_messages(self.book, self.chapter, 4000, "廚房多寫一點")
        system, user = messages[0]["content"], messages[1]["content"]

        self.assertIn("不得新增、刪除或改動任何情節", system)
        self.assertIn("不是續寫", system)
        self.assertIn(self.chapter.content.strip(), user)
        self.assertIn("至少 4000 字", user)
        self.assertIn("廚房多寫一點", user)

    def test_generation_and_expansion_prompts_both_still_exist(self):
        """生成與擴寫是兩則不同的 system 提示，兩則都要在。"""
        # 補完的合約改過好幾輪，別把章節生成這兩支順手削掉了
        for builder in (services.generation_messages, services.expansion_messages):
            with self.subTest(builder=builder.__name__):
                messages = builder(self.book, self.chapter, 4000)
                self.assertEqual(len(messages), 2)
                self.assertTrue(messages[-1]["content"].strip())

    def test_fresh_generation_now_asks_for_at_least_the_target(self):
        """一般生成也改成「至少 N 字」，寧長勿短。"""
        message = services.generation_messages(self.book, self.chapter, 4000)[-1]["content"]
        self.assertIn("至少 4000 字", message)
        self.assertNotIn("約 4000 字", message)

    def test_the_backend_system_prompt_is_what_gets_sent(self):
        """真正送出的是後台那一則提示詞，不是程式裡寫死的字串。"""
        # 後台「系統提示詞」改完，下一次生成就要用新的；user 訊息不受影響
        self.addCleanup(cache.clear)   # 提示詞快取是 process 級的，別留給下一個測試
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_EXPAND).update(text="改稿時只補細節。")
        cache.delete("core.system_prompts")

        messages = services.expansion_messages(self.book, self.chapter, 4000)

        self.assertEqual(messages[0]["content"], "改稿時只補細節。")
        self.assertIn("至少 4000 字", messages[-1]["content"])

    # ── API 行為 ──────────────────────────────────────────────────────

    def test_expanding_an_empty_chapter_is_a_400(self):
        """空章節沒有東西可以擴寫，回 400。"""
        empty = Chapter.objects.create(book=self.book, order=2, title="空章")

        response = self.client.post(
            reverse("api:generations", args=[self.book.pk, empty.pk]),
            data=json.dumps({"mode": "expand"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "expand_empty")
        empty.refresh_from_db()
        self.assertEqual(empty.status, Chapter.Status.DRAFT)

    def test_expand_mode_streams_the_expansion_prompt(self):
        """mode=expand 走擴寫提示。"""
        captured = {}

        def fake_stream(model_id, messages, config, **kwargs):
            """替身：模擬 OpenRouter 的串流回應。"""
            captured["messages"] = messages
            yield "加長後的內文段落。" + varied_text(441)

        with patch("books.api.services.stream_chat", side_effect=fake_stream):
            response = self.generate({"mode": "expand", "extra_prompt": "多寫對白"})
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        user_message = captured["messages"][-1]["content"]
        self.assertIn("目前的完整內文，請整章擴寫加長", user_message)
        self.assertIn("原稿內文。", user_message)
        self.assertIn("多寫對白", user_message)
        self.chapter.refresh_from_db()
        self.assertIn("加長後的內文段落。", self.chapter.content)
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.endpoints.generation.CONTINUATION_MAX_ROUNDS", 0)
    def test_rewrite_mode_still_uses_the_generation_prompt(self):
        """重寫模式仍走一般的生成提示。"""
        captured = {}

        def fake_stream(model_id, messages, config, **kwargs):
            """替身：模擬 OpenRouter 的串流回應。"""
            captured["messages"] = messages
            yield "重寫後的內文。"

        with patch("books.api.services.stream_chat", side_effect=fake_stream):
            response = self.generate({"mode": "rewrite"})
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        user_message = captured["messages"][-1]["content"]
        self.assertIn("現在請撰寫第一章〈用餐〉", user_message)
        self.assertNotIn("請整章擴寫加長", user_message)

    def test_expand_estimates_by_the_expansion_target(self):
        """擴寫的預估費用照擴寫後的目標篇幅算，不是照原文長度。"""
        # 內文 4,800 字 → 目標 6,000 字 → 預估 60 credits（費率 10/千字）
        Chapter.objects.filter(pk=self.chapter.pk).update(content="字" * 4800)
        self.user.credits = 55   # 夠付重寫（40）但不夠付延伸（60）
        self.user.save(update_fields=["credits"])

        with patch("books.api.services.stream_chat") as mocked:
            response = self.generate({"mode": "expand"})

        self.assertEqual(response.status_code, 402)
        mocked.assert_not_called()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)   # 搶佔已釋放


class GenerationBillingCapTests(TestCase):
    """計費上限與斷線計費：預估就是單次上限，串流出去的字不能白拿。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.enterContext(keep_database_connection())
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="billing-author", password="Billing-Password-2026!", credits=45,
        )
        self.model = LlmModel.objects.create(
            name="計費模型", vendor="Test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        SiteConfiguration.objects.create(
            openrouter_api_key="test-key", default_chapter_chars=4000,
        )
        self.book = Book.objects.create(
            owner=self.user, title="計費測試", default_model=self.model,
        )
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.url = reverse("api:generations", args=[self.book.pk, self.chapter.pk])
        self.client.force_login(self.user)

    def post(self):
        """打一次 POST，測試都從這個入口進去。"""
        return self.client.post(self.url, data=json.dumps({}), content_type="application/json")

    def test_a_long_output_never_charges_past_the_estimate(self):
        """模型寫超過時，超出的部分不加收——畫面上的預估就是單次上限。"""
        # 目標 4,000 字（預估 40）；模型照「至少」寫了 6,000 字（未封頂是 60）
        with patch("books.api.services.stream_chat", return_value=iter([varied_text(6000)])):
            response = self.post()
            b"".join(response.streaming_content)

        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 5)   # 45 − 40，而不是 45 − 60 = −15
        self.assertEqual(self.user.transactions.get().delta, -40)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_disconnecting_mid_regeneration_still_pays_for_streamed_text(self):
        """使用者中途斷線：已經串流出去的字照實計費，那些字看得到也複製得走。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(
            content="舊稿。" * 200, word_count=600,
            status=Chapter.Status.DONE, model_used=self.model,
        )

        def fake_stream(model_id, messages, config, **kwargs):
            """替身：模擬 OpenRouter 的串流回應。"""
            yield "偷" * 2000   # 已送到瀏覽器的 2,000 字
            yield "後面還有"

        with patch("books.api.services.stream_chat", side_effect=fake_stream):
            response = self.post()
            next(iter(response.streaming_content))   # 收到第一段後就斷線
            response.close()   # 觸發 GeneratorExit，等同瀏覽器中斷連線

        self.user.refresh_from_db()
        # 2,000 字 → 20 credits；舊稿完整還原，但看得到的內容照實收費
        self.assertEqual(self.user.credits, 25)
        self.assertEqual(self.user.transactions.get().delta, -20)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "舊稿。" * 200)
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        disconnected = ActivityLog.objects.get(action="ai.chapter_generation_disconnected")
        self.assertEqual(disconnected.details["charged_credits"], 20)

    def test_a_402_leaves_the_original_model_attribution(self):
        """餘額不足而失敗時，章節上原本記的生成模型不能被改掉。"""
        other = LlmModel.objects.create(
            name="原本的模型", vendor="Test", openrouter_id="test/old",
            rate_per_kchars=10, is_active=True,
        )
        Chapter.objects.filter(pk=self.chapter.pk).update(
            content="舊稿", word_count=2, status=Chapter.Status.DONE, model_used=other,
        )
        self.user.credits = 5   # 不夠 40 的預估
        self.user.save(update_fields=["credits"])

        response = self.post()

        self.assertEqual(response.status_code, 402)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.model_used, other)
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)


class ChapterTocTests(TestCase):
    """閱讀器與瀏覽全文的左欄目錄：列出章節、標記現在這章、快速切換。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.author = User.objects.create_user(
            birth_date="1990-01-01", username="toc-author", password="Toc-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.author, title="目錄測試", is_public=True)
        self.done = [
            publish_chapters(Chapter.objects.create(
                book=self.book, order=i, title=f"完成章{i}",
                content=f"第{i}章內文", status=Chapter.Status.DONE, word_count=10,
            ))
            for i in (1, 2, 3)
        ]
        self.draft = Chapter.objects.create(book=self.book, order=4, title="草稿章")

    def toc_of(self, page):
        """取出頁面上的目錄區塊，只比對那一段。"""
        return page.split('class="reader-toc"', 1)[1].split("</aside>", 1)[0]

    def test_the_reader_lists_every_readable_chapter_with_titles(self):
        """閱讀器的目錄列出所有可讀的章節與章名。"""
        page = self.client.get(
            reverse("books:reader_chapter", args=[self.book.pk, 2])
        ).content.decode("utf-8")
        toc = self.toc_of(page)

        for chapter in self.done:
            self.assertIn(chapter.title, toc)
        self.assertNotIn("草稿章", toc)   # 沒生成的章不給讀者看
        self.assertEqual(toc.count('class="toc-item'), 3)
        self.assertEqual(toc.count("is-current"), 1)

    def test_the_current_chapter_is_highlighted(self):
        """目錄要標出現在讀到哪一章。"""
        page = self.client.get(
            reverse("books:reader_chapter", args=[self.book.pk, 2])
        ).content.decode("utf-8")
        toc = self.toc_of(page)

        current = toc.split("is-current", 1)[1]
        self.assertIn("完成章2", current.split("</a>", 1)[0])

    def test_toc_links_keep_the_from_mine_origin(self):
        """從自己的書櫃點進來時，目錄連結要保留來源，返回才回得對地方。"""
        self.client.force_login(self.author)
        page = self.client.get(
            reverse("books:reader", args=[self.book.pk]), {"from": "mine"},
        ).content.decode("utf-8")
        toc = self.toc_of(page)

        self.assertEqual(toc.count("?from=mine"), 3)

    def test_a_book_with_no_readable_chapters_has_no_toc(self):
        """一章都還沒生成的書不顯示目錄，不要留一塊空殼。"""
        empty = Book.objects.create(owner=self.author, title="空書", is_public=True)

        page = self.client.get(reverse("books:reader", args=[empty.pk])).content.decode("utf-8")

        self.assertNotIn("reader-toc", page)
        self.assertEqual(page.count("<html"), 1)

    def test_both_tocs_are_sticky_collapsible_and_scroll_on_their_own(self):
        """兩處目錄都要浮動跟捲、可收合，而且章節多時自己捲。"""
        reader = self.client.get(
            reverse("books:reader", args=[self.book.pk])
        ).content.decode("utf-8")
        self.client.force_login(self.author)
        studio = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.done[0].pk]),
            {"tab": "book"},
        ).content.decode("utf-8")

        for name, page in (("reader", reader), ("studio", studio)):
            with self.subTest(page=name):
                self.assertIn("toc-sticky", page)        # 浮動跟著視窗
                self.assertIn("data-toc-toggle", page)   # 可收合
                self.assertIn("data-toc-scroll", page)   # 章節多時清單自己捲
                self.assertIn("js/toc.js", page)

    def test_the_full_text_tab_lists_every_chapter_including_drafts(self):
        """「瀏覽全文」是作者視角，草稿章節也要列出來。"""
        self.client.force_login(self.author)

        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.done[0].pk]),
            {"tab": "book"},
        ).content.decode("utf-8")
        toc = page.split("data-book-toc", 1)[1].split("</aside>", 1)[0]

        for chapter in [*self.done, self.draft]:
            with self.subTest(chapter=chapter.title):
                self.assertIn(f'data-book-toc-item="{chapter.pk}"', toc)
                self.assertIn(chapter.title, toc)


class FillReferenceContextTests(TestCase):
    """補完某一筆時，同一本書其他已設定好的資料要一起交給模型當參考。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="ref-author", password="Ref-Password-2026!", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        SiteConfiguration.objects.create(
            openrouter_api_key="test-key", default_chapter_chars=2000,
        )
        self.book = Book.objects.create(
            owner=self.user, title="參考測試", default_model=self.model,
        )
        self.lead = Character.objects.create(book=self.book, name="林莎", role="lead", summary="主角")
        self.rival = Character.objects.create(
            book=self.book, name="趙國棟", role="main", summary="局長", sort_order=1,
        )
        self.target = Character.objects.create(
            book=self.book, name="新角色", role="main", sort_order=2,
        )
        self.ch1 = Chapter.objects.create(book=self.book, order=1, title="辦公室的命令")
        self.ch2 = Chapter.objects.create(book=self.book, order=2, title="夜晚的會所")
        self.ch3 = Chapter.objects.create(book=self.book, order=3, title="用餐")
        self.client.force_login(self.user)

    def seed(self, url, rows):
        """先塞好一組欄位，當作補完前的既有內容。"""
        self.client.patch(
            url, data=json.dumps({"prompt_details": rows}), content_type="application/json",
        )

    def fill(self, url, labels):
        """打一次「AI 補完提示」，測試都從這個入口進去。"""
        captured = {}

        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的模型呼叫。"""
            captured["messages"] = messages
            return json.dumps({"fields": [], "supplement": ""})

        with patch("books.api.services.complete_chat", side_effect=fake):
            self.client.post(
                url,
                data=json.dumps({
                    "instruction": "補完",
                    "labels": labels,
                    "values": [""] * len(labels),
                    "supplement": "",
                }),
                content_type="application/json",
            )
        return captured["messages"][-1]["content"]

    # ── 角色 ──────────────────────────────────────────────────────────

    def test_filling_a_character_sees_the_rest_of_the_cast(self):
        """補一個角色時看得到其他角色，人物關係與稱謂才對得起來。"""
        self.seed(
            reverse("api:character", args=[self.book.pk, self.rival.pk]),
            [{"label": "身分／定位", "value": "中央政治局局長"}],
        )

        message = self.fill(
            reverse("api:character_profile_suggestions", args=[self.book.pk, self.target.pk]),
            ["人際關係"],
        )

        self.assertIn("這本書的角色設定", message)
        self.assertIn("林莎", message)
        self.assertIn("趙國棟", message)
        self.assertIn("- 身分／定位: 中央政治局局長", message)

    def test_the_character_being_filled_is_not_listed_as_its_own_reference(self):
        """正在補的那一個不會出現在自己的參考資料裡。"""
        self.seed(
            reverse("api:character", args=[self.book.pk, self.target.pk]),
            [{"label": "性格", "value": "獨一無二的特徵"}],
        )

        message = self.fill(
            reverse("api:character_profile_suggestions", args=[self.book.pk, self.target.pk]),
            ["性格"],
        )

        roster = message.split("這本書的角色設定", 1)[1]
        self.assertNotIn("獨一無二的特徵", roster)

    def test_a_book_with_only_one_character_has_no_roster_block(self):
        """只有一個角色時整段角色參考直接不出現，不要留一塊空標題。"""
        solo = Book.objects.create(owner=self.user, title="獨角戲", default_model=self.model)
        alone = Character.objects.create(book=solo, name="孤鳥", role="lead")

        message = self.fill(
            reverse("api:character_profile_suggestions", args=[solo.pk, alone.pk]), ["性格"],
        )

        self.assertNotIn("這本書的角色設定", message)

    # ── 章節 ──────────────────────────────────────────────────────────

    def test_filling_a_chapter_sees_the_outline_and_the_other_chapters_prompts(self):
        """補章節時看得到全書章節一覽與其他章已排好的提示。"""
        self.seed(
            reverse("api:chapter", args=[self.book.pk, self.ch1.pk]),
            [{"label": "本段劇情", "value": "主角接到命令"}],
        )
        self.seed(
            reverse("api:chapter", args=[self.book.pk, self.ch3.pk]),
            [{"label": "本段劇情", "value": "餐桌上的攤牌"}],
        )

        message = self.fill(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            ["本段劇情"],
        )

        self.assertIn("全書章節一覽", message)
        self.assertIn("第二章〈夜晚的會所〉（目前這一章）", message)
        # 前後位置要標對，模型才知道哪些是鋪陳、哪些是後面要收的
        self.assertIn("〔前面〕第一章〈辦公室的命令〉", message)
        self.assertIn("主角接到命令", message)
        self.assertIn("〔後面〕第三章〈用餐〉", message)
        self.assertIn("餐桌上的攤牌", message)

    def test_the_chapter_being_filled_is_not_listed_as_its_own_reference(self):
        """正在補的那一章不會出現在自己的參考資料裡。"""
        self.seed(
            reverse("api:chapter", args=[self.book.pk, self.ch2.pk]),
            [{"label": "本段劇情", "value": "這一章自己的內容"}],
        )

        message = self.fill(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            ["本段劇情"],
        )

        references = message.split("全書章節一覽", 1)[1]
        self.assertNotIn("〔前面〕第二章", references)
        self.assertNotIn("〔後面〕第二章", references)

    def test_chapters_with_nothing_written_only_appear_in_the_outline(self):
        """還沒寫提示的章節只出現在一覽裡，不佔參考資料的額度。"""
        message = self.fill(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            ["本段劇情"],
        )

        self.assertIn("第一章〈辦公室的命令〉", message)   # 一覽裡有
        self.assertNotIn("各章已經排好的提示", message)   # 但沒有可參考的內容

    # ── 互相看得到 ────────────────────────────────────────────────────

    def test_filling_a_character_also_sees_every_chapters_plot(self):
        """補角色時也看得到各章劇情——才知道這個人要在故事裡做什麼。"""
        self.seed(
            reverse("api:chapter", args=[self.book.pk, self.ch1.pk]),
            [{"label": "本段劇情", "value": "主角接到命令"}],
        )

        message = self.fill(
            reverse("api:character_profile_suggestions", args=[self.book.pk, self.target.pk]),
            ["人際關係"],
        )

        self.assertIn("全書章節一覽", message)
        self.assertIn("各章已經排好的提示", message)
        self.assertIn("主角接到命令", message)
        # 補角色時沒有「目前這一章」，不該標前後
        self.assertNotIn("〔前面〕", message)
        self.assertNotIn("〔後面〕", message)
        self.assertNotIn("（目前這一章）", message)

    def test_filling_a_chapter_sees_every_character_not_just_the_ones_in_it(self):
        """補章節時看得到全部角色，不只這一章勾選出場的那幾位。"""
        self.rival.chapters.set([self.ch1])   # 趙國棟只出現在第一章
        self.seed(
            reverse("api:character", args=[self.book.pk, self.rival.pk]),
            [{"label": "身分／定位", "value": "中央政治局局長"}],
        )

        message = self.fill(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            ["出場人物"],
        )

        self.assertIn("這本書的角色設定", message)
        self.assertIn("趙國棟", message)
        self.assertIn("- 身分／定位: 中央政治局局長", message)
        self.assertIn("林莎", message)

    def test_a_character_appears_only_once_in_a_chapter_fill(self):
        """同一個角色不該在同一份參考裡出現兩次。"""
        self.seed(
            reverse("api:character", args=[self.book.pk, self.rival.pk]),
            [{"label": "身分／定位", "value": "獨特的身分描述"}],
        )

        message = self.fill(
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            ["出場人物"],
        )

        self.assertEqual(message.count("獨特的身分描述"), 1)

    def test_reference_material_never_includes_generated_chapter_text(self):
        """參考只帶提示設定，絕不帶已生成的內文——內文動輒數千字，會把欄位指示擠出上下文。"""
        Chapter.objects.filter(pk=self.ch1.pk).update(
            content="這是第一章已經生成好的內文，不該進參考。",
            status=Chapter.Status.DONE,
            word_count=20,
        )
        self.seed(
            reverse("api:chapter", args=[self.book.pk, self.ch1.pk]),
            [{"label": "本段劇情", "value": "主角接到命令"}],
        )

        cases = (
            reverse("api:prompt_suggestions", args=[self.book.pk, self.ch2.pk]),
            reverse("api:character_profile_suggestions", args=[self.book.pk, self.target.pk]),
        )
        for url in cases:
            with self.subTest(url=url):
                message = self.fill(url, ["本段劇情"])
                self.assertIn("主角接到命令", message)          # 設定進得去
                self.assertNotIn("已經生成好的內文", message)   # 內文不進去
                self.assertNotIn("結尾節錄", message)

    # ── 上限與約束 ────────────────────────────────────────────────────

    def test_reference_material_is_capped_per_entry_and_in_total(self):
        """參考資料有單筆與總長度兩層上限，一筆再長也吃不掉整份額度。"""
        for i in range(12):
            character = Character.objects.create(
                book=self.book, name=f"路人{i}", role="main", sort_order=10 + i,
            )
            self.seed(
                reverse("api:character", args=[self.book.pk, character.pk]),
                [{"label": "來歷", "value": "長" * 1500}],
            )

        message = self.fill(
            reverse("api:character_profile_suggestions", args=[self.book.pk, self.target.pk]),
            ["性格"],
        )
        roster = message.split("這本書的角色設定", 1)[1]

        self.assertLess(len(roster), services.REFERENCE_CONTEXT_LIMIT + 2000)
        self.assertIn("…", roster)   # 過長的單筆有被截斷

    def test_the_model_is_told_not_to_copy_the_reference_material(self):
        """提示裡要明講「參考不可照抄進這一筆的欄位」。"""
        system = services.prompt_fill_messages(
            subject="測試", context=["參考"], labels=["甲"], values=[""],
            supplement="", instruction="",
        )[0]["content"]

        self.assertIn("只是參考", system)
        self.assertIn("不可以照抄", system)

    def test_an_empty_reference_block_leaves_no_blank_gap(self):
        """沒有參考可帶時整段略過，不要留下一塊空白。"""
        messages = services.prompt_fill_messages(
            subject="測試", context=["書名：《X》", "", "   "], labels=["甲"], values=[""],
            supplement="", instruction="",
        )

        self.assertNotIn("\n\n\n", messages[-1]["content"])


class MalformedFillJsonTests(TestCase):
    """模型吐壞 JSON 時的三層容錯。

    起因是 2026-08-25 的實際故障：grok-4.5 把 12 個欄位全寫對了，
    結尾卻多打一個 `]`，strict json.loads 整份報廢 → 502，
    而那次呼叫的供應商費用是真的付掉了。
    """

    # 真實故障的形狀：fields 收尾多一個 ]
    EXTRA_BRACKET = (
        '{"fields": [{"label": "姓名", "value": "林莎"}, '
        '{"label": "身分定位", "value": "資工系教授"}]], "supplement": ""}'
    )

    def test_an_extra_closing_bracket_is_repaired(self):
        """多出來的右中括號修得掉。"""
        rows, supplement, extras = services.parse_prompt_fill(self.EXTRA_BRACKET)

        self.assertEqual([r["label"] for r in rows], ["姓名", "身分定位"])
        self.assertEqual(rows[0]["value"], "林莎")
        self.assertEqual(supplement, "")
        self.assertEqual(extras, {})

    def test_the_repair_layer_is_reported(self):
        """修補過要回報是哪一層救回來的，方便日後統計模型的品質。"""
        _, mode = services.load_prompt_fill(self.EXTRA_BRACKET)
        self.assertEqual(mode, "repaired")

        clean = json.dumps({"fields": [{"label": "甲", "value": "乙"}], "supplement": ""})
        self.assertEqual(services.load_prompt_fill(clean)[1], "")

    def test_a_stray_closing_brace_is_dropped_too(self):
        """多出來的右大括號一樣丟得掉。"""
        raw = '{"fields": [{"label": "甲", "value": "乙"}}], "supplement": "補"}'
        rows, supplement, _ = services.parse_prompt_fill(raw)

        self.assertEqual(rows, [{"label": "甲", "value": "乙"}])
        self.assertEqual(supplement, "補")

    def test_prose_around_the_json_is_trimmed(self):
        """JSON 前後多寫的贅字要去掉，只取最外層大括號。"""
        raw = (
            "好的，以下是整理後的設定：\n"
            '{"fields": [{"label": "世界觀", "value": "霧海"}], "supplement": ""}\n'
            "希望這份設定對你有幫助！"
        )
        rows, _, _ = services.parse_prompt_fill(raw)
        self.assertEqual(rows, [{"label": "世界觀", "value": "霧海"}])

    def test_a_truncated_reply_keeps_the_fields_that_did_arrive(self):
        """回應從中間斷掉時，斷點之前已經到手的欄位仍然保得住。"""
        raw = (
            '{"fields": [{"label": "甲", "value": "第一欄"}, '
            '{"label": "乙", "value": "第二欄"}, {"label": "丙", "value": "第三欄寫到一半'
        )
        payload, mode = services.load_prompt_fill(raw)

        self.assertEqual(mode, "repaired")
        rows, _, _ = services.parse_prompt_fill(raw)
        self.assertEqual([r["label"] for r in rows], ["甲", "乙", "丙"])
        self.assertEqual(rows[2]["value"], "第三欄寫到一半")

    def test_escapes_inside_salvaged_values_are_restored(self):
        """用 regex 撈回來的值，裡面的跳脫字元要還原成原本的字。"""
        # 前面塞一段讓 repair 也救不回來的垃圾，逼它走到最後的 regex 撈取層
        raw = (
            '{"fields" : [1,2,3 "label" ] } garbage '
            '{"label": "說話方式", "value": "會說：「好的」\\n語尾常帶「嘛」"}'
        )
        payload, mode = services.load_prompt_fill(raw)

        self.assertEqual(mode, "salvaged")
        self.assertEqual(payload["fields"][0]["label"], "說話方式")
        self.assertIn("\n", payload["fields"][0]["value"])
        self.assertIn("「好的」", payload["fields"][0]["value"])

    def test_repair_never_rewrites_the_content_itself(self):
        """字串裡本來就有的括號與引號不能被當成結構符號動到。"""
        raw = json.dumps(
            {
                "fields": [{"label": "禁忌", "value": '不可以說「再見」[重要]｛注意｝'}],
                "supplement": "陣列符號 ] 出現在內文裡也不能被吃掉",
            },
            ensure_ascii=False,
        )
        rows, supplement, _ = services.parse_prompt_fill(raw)

        self.assertEqual(rows[0]["value"], '不可以說「再見」[重要]｛注意｝')
        self.assertEqual(supplement, "陣列符號 ] 出現在內文裡也不能被吃掉")

    def test_genuinely_empty_output_still_fails(self):
        """四層都撈不到東西才算失敗、退還點數——不能為了不失敗而編造內容。"""
        for raw in ("這不是 JSON", "", "{}", '{"fields": [], "supplement": ""}'):
            with self.subTest(raw=raw):
                with self.assertRaises(services.LlmError):
                    services.parse_prompt_fill(raw)


class BookOrderTests(TestCase):
    """我的書櫃的自訂排序。順序是作者個人書櫃的呈現，不影響公開書櫃。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="shelf-owner", password="Shelf-Order-Password-2026!",
        )
        # 建立順序即「最近更新」的反序：預設看到的是 丙、乙、甲
        self.first = Book.objects.create(owner=self.user, title="甲")
        self.second = Book.objects.create(owner=self.user, title="乙")
        self.third = Book.objects.create(owner=self.user, title="丙")
        self.client.force_login(self.user)

    def reorder(self, ids):
        """打一次書櫃換序。"""
        return self.client.put(
            reverse("api:book_order"),
            data=json.dumps({"ids": ids}),
            content_type="application/json",
        )

    def shelf_titles(self):
        """目前書櫃上由上到下的書名。"""
        response = self.client.get(reverse("books:my_books"))
        return [book.title for book in response.context["books"]]

    def test_untouched_shelves_keep_the_most_recent_first(self):
        """沒排過的書櫃照「最近更新在前」，不因為上線了排序功能就整櫃亂掉。"""
        # 沒排過的一律 sort_order=0，順序就跟上線前一樣照最近更新
        self.assertEqual(self.shelf_titles(), ["丙", "乙", "甲"])

    def test_dragging_rewrites_the_whole_shelf(self):
        """第一次拖動就把整櫃寫成 1..n，自訂順序從那一刻起接管。"""
        response = self.reorder([self.second.pk, self.third.pk, self.first.pk])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.shelf_titles(), ["乙", "丙", "甲"])
        self.assertEqual(
            [b.sort_order for b in Book.objects.filter(owner=self.user).order_by("sort_order")],
            [1, 2, 3],
        )

    def test_a_new_book_lands_at_the_top_of_an_arranged_shelf(self):
        """排過之後新增的書落在最上面（sort_order 預設 0）。"""
        self.reorder([self.second.pk, self.third.pk, self.first.pk])
        fresh = Book.objects.create(owner=self.user, title="丁")

        self.assertEqual(self.shelf_titles(), ["丁", "乙", "丙", "甲"])
        self.assertEqual(fresh.sort_order, 0)

    def test_a_partial_list_is_refused_whole(self):
        """只送一部分 id 的請求整批拒絕，不做局部換序。"""
        response = self.reorder([self.second.pk, self.first.pk])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_order")
        self.assertEqual(self.shelf_titles(), ["丙", "乙", "甲"])

    def test_another_members_book_cannot_be_smuggled_in(self):
        """別人的書號混進清單裡要被擋下來。"""
        stranger = User.objects.create_user(birth_date="1990-01-01", username="stranger", password="Stranger-2026!")
        theirs = Book.objects.create(owner=stranger, title="別人的書")

        response = self.reorder([self.first.pk, self.second.pk, self.third.pk, theirs.pk])

        self.assertEqual(response.status_code, 400)
        theirs.refresh_from_db()
        self.assertEqual(theirs.sort_order, 0)

    def test_malformed_ids_are_refused(self):
        """格式不對的 id（非數字、重複）一律拒絕。"""
        for payload in ("nope", [self.first.pk, self.first.pk], [{"id": 1}], [True]):
            with self.subTest(payload=payload):
                response = self.client.put(
                    reverse("api:book_order"),
                    data=json.dumps({"ids": payload}),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)

    def test_the_public_shelf_is_not_affected(self):
        """自訂順序只影響作者自己的書櫃，公開書櫃走它自己的排序。"""
        Book.objects.filter(owner=self.user).update(is_public=True)
        for book in (self.first, self.second, self.third):
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="公開正文"))
        self.reorder([self.second.pk, self.third.pk, self.first.pk])

        response = self.client.get(reverse("books:shelf"))
        # 公開書櫃走 Book.Meta.ordering（最近更新在前），與個人排序無關
        self.assertEqual([b.title for b in response.context["books"]], ["丙", "乙", "甲"])

    def test_visitors_who_are_not_logged_in_cannot_reorder(self):
        """沒登入就沒有書櫃可排。"""
        self.client.logout()
        self.assertEqual(self.reorder([self.first.pk]).status_code, 302)

    def test_the_shelf_page_ships_the_grip_and_script(self):
        """書櫃頁要送出拖動握把與對應的腳本。"""
        response = self.client.get(reverse("books:my_books"))

        self.assertContains(response, "data-book-grip")
        self.assertContains(response, f'data-book-item="{self.first.pk}"')
        self.assertContains(response, "js/sortable.js")
        self.assertContains(response, "js/library.js")


class CharacterAiNotesTests(TestCase):
    """角色專屬 AI 註記：作者可編輯、補完不動，章節成功後才增補。"""

    def setUp(self):
        """準備這一組測試共用的資料。"""
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="ai-notes-author",
            password="Ai-Notes-Password-2026!",
            credits=500,
        )
        self.model = LlmModel.objects.create(
            name="註記測試模型",
            vendor="Test",
            openrouter_id="test/ai-notes",
            rate_per_kchars=10,
            is_active=True,
        )
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.default_chapter_chars = 100
        config.save()
        self.book = Book.objects.create(
            owner=self.user,
            title="角色進程測試",
            default_model=self.model,
        )
        self.chapter = Chapter.objects.create(
            book=self.book,
            order=1,
            title="密函",
        )
        self.next_chapter = Chapter.objects.create(
            book=self.book,
            order=2,
            title="後續",
        )
        self.lead = Character.objects.create(
            book=self.book,
            role=Character.Role.LEAD,
            name="林莎",
            profile="冷靜的調查官。",
            ai_notes="作者手動留下的註記。",
        )
        self.side = Character.objects.create(
            book=self.book,
            role=Character.Role.MAIN,
            name="陳慧瑩",
            sort_order=1,
        )
        self.side.chapters.set([self.chapter])
        self.absent = Character.objects.create(
            book=self.book,
            role=Character.Role.MAIN,
            name="留在遠方的人",
            sort_order=2,
        )
        self.absent.chapters.set([self.next_chapter])
        self.client.force_login(self.user)

    @property
    def generation_url(self):
        """這一章的生成網址。"""
        return reverse("api:generations", args=[self.book.pk, self.chapter.pk])

    def consume_generation(self, ai_result, *, content="林莎把密函交給陳慧瑩。"):
        """把生成的 SSE 串流讀完，替身與結算才會真的跑到。"""
        complete = (
            ai_result
            if hasattr(ai_result, "__call__")
            else None
        )
        complete_patch = (
            patch("books.api.services.complete_chat", side_effect=complete)
            if complete is not None
            else patch("books.api.services.complete_chat", return_value=json.dumps(ai_result))
        )
        with patch("books.api.services.stream_chat", return_value=iter([content])), complete_patch as mocked:
            response = self.client.post(
                self.generation_url,
                data=json.dumps({}),
                content_type="application/json",
            )
            body = b"".join(response.streaming_content).decode("utf-8")
        return response, body, mocked

    def test_author_can_save_ai_notes_and_the_api_returns_the_latest_value(self):
        """AI 註記作者自己也能改，存完 API 回的是最新的值。"""
        value = "作者自己改的進程。"

        response = self.client.patch(
            reverse("api:character", args=[self.book.pk, self.lead.pk]),
            data=json.dumps({"ai_notes": value}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ai_notes"], value)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, value)

    def test_ai_notes_are_character_only_and_render_below_the_profile(self):
        """只有角色有 AI 註記，位置在補充內容下方；物件與全局都沒有這個欄位。"""
        page = self.client.get(
            reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]),
            {"tab": "characters"},
        ).content.decode("utf-8")
        forms = page.split("<div data-character-forms>", 1)[1].split("</section>", 1)[0]
        lead_form = forms.split(f'data-character-form="{self.lead.pk}"', 1)[1].split(
            "data-character-form=", 1,
        )[0]

        self.assertLess(
            lead_form.index('data-field="profile"'),
            lead_form.index('data-field="ai_notes"'),
        )
        self.assertIn(self.lead.ai_notes, lead_form)
        character_template = page.split('id="character-form-template"', 1)[1].split(
            'id="prop-item-template"', 1,
        )[0]
        prop_template = page.split('id="prop-form-template"', 1)[1].split(
            "studio-data", 1,
        )[0]
        self.assertIn('data-field="ai_notes"', character_template)
        self.assertNotIn('data-field="ai_notes"', prop_template)

    def test_ai_notes_are_in_later_generation_context(self):
        """註記會帶進後續章節的生成，這正是它存在的理由。"""
        prompt = self.lead.as_prompt()
        message = services.generation_messages(
            self.book, self.chapter, 100,
        )[-1]["content"]

        self.assertIn("【AI 註記・角色進程】", prompt)
        self.assertIn(self.lead.ai_notes, message)

    def test_ai_prompt_fill_never_changes_ai_notes_even_if_the_model_returns_one(self):
        """就算模型自作主張回了一個 ai_notes 欄位，補完也絕不寫進去。"""
        before = self.lead.ai_notes
        answer = {
            "fields": [{"label": "性格", "value": "更冷靜"}],
            "supplement": "新補充。",
            "ai_notes": "不應寫進來。",
        }

        with patch("books.services.complete_chat", return_value=json.dumps(answer)):
            response = self.client.post(
                reverse(
                    "api:character_profile_suggestions",
                    args=[self.book.pk, self.lead.pk],
                ),
                data=json.dumps(
                    {
                        "instruction": "補完角色設定",
                        "labels": ["性格"],
                        "values": [""],
                        "supplement": "",
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 201)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, before)
        self.assertNotIn("ai_notes", response.json())

    def test_successful_generation_updates_only_the_characters_in_this_chapter(self):
        """生成成功後只檢查這一章實際帶入的角色，沒出場的不動。"""
        before_balance = self.user.credits
        result = {
            "updates": [
                {"character_id": self.lead.pk, "note": "已把密函交給陳慧瑩。"},
                {"character_id": self.side.pk, "note": "已取得林莎交付的密函。"},
                {"character_id": self.absent.pk, "note": "不應更新。"},
                {"character_id": 999999, "note": "不明角色。"},
            ]
        }

        response, body, mocked = self.consume_generation(result)

        self.assertEqual(response.status_code, 200)
        self.assertIn('"ai_notes_updating": true', body)
        self.assertIn('"done": true', body)
        self.lead.refresh_from_db()
        self.side.refresh_from_db()
        self.absent.refresh_from_db()
        self.assertIn("作者手動留下的註記。", self.lead.ai_notes)
        self.assertIn("【第一章〈密函〉】", self.lead.ai_notes)
        self.assertIn("已把密函交給陳慧瑩。", self.lead.ai_notes)
        self.assertIn("已取得林莎交付的密函。", self.side.ai_notes)
        self.assertEqual(self.absent.ai_notes, "")

        sent = mocked.call_args.args[1][-1]["content"]
        self.assertIn(f"character_id: {self.lead.pk}", sent)
        self.assertIn(f"character_id: {self.side.pk}", sent)
        self.assertNotIn(f"character_id: {self.absent.pk}", sent)
        self.assertIn("林莎把密函交給陳慧瑩。", sent)

        # 正文與角色檢查各有一次模型呼叫，兩筆都由作品作者支付。
        self.user.refresh_from_db()
        self.assertEqual(self.user.transactions.count(), 2)
        self.assertEqual(before_balance - self.user.credits, 2)

        later = services.generation_messages(
            self.book, self.next_chapter, 100,
        )[-1]["content"]
        self.assertIn("已把密函交給陳慧瑩。", later)

    def test_no_new_facts_is_a_successful_no_op(self):
        """沒有新事實時就什麼都不改，而且這算成功不算失敗。"""
        before = self.lead.ai_notes

        _, body, _ = self.consume_generation({"updates": []})

        self.lead.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, before)
        self.assertIn('"character_ai_note_updates": []', body)
        self.assertIn('"ai_notes_warning": ""', body)

    def test_author_edits_made_during_generation_are_preserved_before_ai_append(self):
        """生成期間作者手改的註記要保住，AI 只在後面增補，不覆蓋。"""
        def complete(model_id, messages, config, **kwargs):
            """替身：模擬角色 AI 註記那一次呼叫，順便在中途改動資料庫。"""
            Character.objects.filter(pk=self.lead.pk).update(
                ai_notes="作者在生成期間改的文字。"
            )
            return json.dumps(
                {
                    "updates": [
                        {"character_id": self.lead.pk, "note": "已掌握密函的下落。"},
                    ]
                }
            )

        self.consume_generation(complete)

        self.lead.refresh_from_db()
        self.assertIn("作者在生成期間改的文字。", self.lead.ai_notes)
        self.assertIn("已掌握密函的下落。", self.lead.ai_notes)

    def test_ai_note_failure_does_not_undo_the_generated_chapter(self):
        """註記更新失敗不回滾已經生成好的正文，也不退正文的錢——那一章是真的寫出來了。"""
        before = self.lead.ai_notes

        _, body, _ = self.consume_generation(
            lambda *args, **kwargs: (_ for _ in ()).throw(services.LlmError("暫時失敗")),
            content="本章正文已完整生成。",
        )

        self.chapter.refresh_from_db()
        self.lead.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "本章正文已完整生成。")
        self.assertEqual(self.lead.ai_notes, before)
        self.assertIn('"done": true', body)
        self.assertIn("角色 AI 註記未能更新", body)
        self.assertIn("註記預扣已退回", body)
        self.assertTrue(
            ActivityLog.objects.filter(
                action="ai.character_ai_notes_update_failed",
                succeeded=False,
            ).exists()
        )

    def test_parser_accepts_empty_updates_and_filters_unknown_or_duplicate_ids(self):
        """空的 updates 是合法的；不認得的與重複的角色編號要濾掉。"""
        self.assertEqual(
            services.parse_character_ai_note_updates('{"updates": []}', {self.lead.pk}),
            {},
        )
        parsed = services.parse_character_ai_note_updates(
            json.dumps(
                {
                    "updates": [
                        {"character_id": self.lead.pk, "note": "第一筆"},
                        {"character_id": self.lead.pk, "note": "重複"},
                        {"character_id": 999999, "note": "越界"},
                    ]
                }
            ),
            {self.lead.pk},
        )
        self.assertEqual(parsed, {self.lead.pk: "第一筆"})
