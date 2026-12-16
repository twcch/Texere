"""core：系統提示詞與關站維護。

系統提示詞的重點是「後台改的內容要真的送到模型，而且任何情況下都不送出空的
system 訊息」——空的 system 訊息會讓模型失去身分與輸出格式的約束，整章的品質當場走樣。
關站維護的重點是「擋得夠乾淨，但別把自己鎖在門外」。
"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from core import prompt_defaults
from core.models import SiteConfiguration, SystemPrompt
from core.prompts import system_prompt


class SystemPromptModelTests(TestCase):
    """讀取那條路：資料庫、快取與內建預設之間的優先順序。"""

    def setUp(self):
        """快取是 process 級的，每一則測試前後都清乾淨。"""
        cache.clear()
        self.addCleanup(cache.clear)   # 快取是 process 級的，別把改過的提示詞留給下一個測試

    def test_migration_seeds_every_key_in_the_code(self):
        """程式碼裡宣告的每一個 key，migration 都要種進資料庫，一個不漏。"""
        self.assertEqual(
            set(SystemPrompt.objects.values_list("key", flat=True)),
            set(prompt_defaults.DEFAULT_SYSTEM_PROMPTS),
        )

    def test_seeded_text_matches_the_built_in_default(self):
        """全新的資料庫拿到的，就是程式碼裡那一份預設內容。"""
        for key, (_, _, text) in prompt_defaults.DEFAULT_SYSTEM_PROMPTS.items():
            self.assertEqual(system_prompt(key), text, key)

    def test_the_backend_text_wins(self):
        """後台寫了內容就以後台為準——這是整個功能存在的理由。"""
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_EXPAND).update(
            text="你是一位嚴謹的改稿編輯。"
        )
        cache.delete("core.system_prompts")

        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_EXPAND), "你是一位嚴謹的改稿編輯。")

    def test_a_blank_prompt_falls_back_to_the_default(self):
        """清空欄位＝還原成內建那一則，不是「這次不要送 system 訊息」。"""
        # 清空欄位不是「不要 system 訊息」，而是「還原成內建的那一則」
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE)
        prompt.text = "   \n  "
        prompt.save()

        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_GENERATE), prompt_defaults.GENERATE_TEXT)

    def test_an_unknown_key_never_raises(self):
        """key 打錯不該炸掉整次生成，回空字串讓呼叫端自己決定怎麼辦。"""
        self.assertEqual(system_prompt("chapter.does_not_exist"), "")

    def test_saving_invalidates_the_cache(self):
        """存檔要當場生效；漏了失效快取，營運端會以為自己改的沒作用。"""
        system_prompt(prompt_defaults.PROMPT_FILL)          # 先讓快取有東西
        prompt = SystemPrompt.objects.get(key=prompt_defaults.PROMPT_FILL)
        prompt.text = "改過的補完提示。"
        prompt.save()

        self.assertEqual(system_prompt(prompt_defaults.PROMPT_FILL), "改過的補完提示。")

    def test_customised_flag_only_counts_real_changes(self):
        """後台清單上的「已改寫」標記，只有內容真的和預設不同時才亮。"""
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_EXPAND)
        self.assertFalse(prompt.is_customised)

        prompt.text = ""
        self.assertFalse(prompt.is_customised)             # 留空＝沿用預設

        prompt.text = "另一段提示"
        self.assertTrue(prompt.is_customised)

    def test_sync_defaults_never_overwrites_the_backend_text(self):
        """同步預設值時，內容是營運端的資產不能動；名稱與說明則跟著程式碼刷新。"""
        SystemPrompt.objects.filter(key=prompt_defaults.CHAPTER_GENERATE).update(
            text="營運自己寫的", name="舊名稱"
        )

        self.assertEqual(SystemPrompt.sync_defaults(), 0)
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE)
        self.assertEqual(prompt.text, "營運自己寫的")     # 內容是營運端的資產
        self.assertEqual(prompt.name, "章節生成")         # 名稱／說明跟著程式碼刷新

    def test_sync_defaults_adds_keys_that_are_missing(self):
        """程式碼新增的 key（或不小心被刪掉的），bootstrap 一跑就補回來。"""
        SystemPrompt.objects.filter(key=prompt_defaults.PROMPT_FILL).delete()

        self.assertEqual(SystemPrompt.sync_defaults(), 1)
        self.assertEqual(system_prompt(prompt_defaults.PROMPT_FILL), prompt_defaults.FILL_TEXT)


class SystemPromptAdminTests(TestCase):
    """後台就是唯一的維護入口，頁面本身要開得起來、也要擋住新增與刪除。"""

    @classmethod
    def setUpTestData(cls):
        """整個測試類別共用一個管理員，不必每一則都重建。"""
        cls.admin = get_user_model().objects.create_superuser(
            "prompt_admin", "prompt_admin@example.com", "pw"
        , birth_date="1990-01-01")

    def setUp(self):
        """每一則測試都以管理員身分登入，並清乾淨提示詞快取。"""
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.admin)

    def test_the_list_page_opens(self):
        """清單頁開得起來，而且看得到提示詞的名稱。"""
        response = self.client.get(reverse("admin:core_systemprompt_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "整章擴寫")

    def test_editing_a_prompt_changes_what_the_model_receives(self):
        """從後台實際存一次檔，送給模型的內容就要跟著換——整條路都串起來測。"""
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_EXPAND)
        response = self.client.post(
            reverse("admin:core_systemprompt_change", args=[prompt.pk]),
            data={"text": "只補細節，不動情節。"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_EXPAND), "只補細節，不動情節。")

    def test_keys_cannot_be_added_or_deleted_from_the_backend(self):
        """key 是程式碼的 contract：新增與刪除的頁面都必須擋成 403。"""
        prompt = SystemPrompt.objects.first()

        self.assertEqual(self.client.get(reverse("admin:core_systemprompt_add")).status_code, 403)
        self.assertEqual(
            self.client.get(
                reverse("admin:core_systemprompt_delete", args=[prompt.pk])
            ).status_code,
            403,
        )

    def test_restoring_defaults_puts_the_built_in_text_back(self):
        """改壞了的救命按鈕：勾選後執行動作，內容回到內建的那一份。"""
        prompt = SystemPrompt.objects.get(key=prompt_defaults.CHAPTER_GENERATE)
        prompt.text = "被改壞的提示"
        prompt.save()

        self.client.post(
            reverse("admin:core_systemprompt_changelist"),
            data={"action": "restore_defaults", "_selected_action": [str(prompt.pk)]},
            follow=True,
        )

        self.assertEqual(system_prompt(prompt_defaults.CHAPTER_GENERATE), prompt_defaults.GENERATE_TEXT)


class MaintenanceModeTests(TestCase):
    """關站維護：非 staff 看到 503 維護頁，staff 照常使用，後台與登入頁不受影響。"""

    def setUp(self):
        """每一則測試都從「維護模式開著」開始。"""
        config = SiteConfiguration.get()
        config.maintenance_mode = True
        config.save()

    def tearDown(self):
        """關回去：全站設定是單例，開著會影響同一個 process 裡的其他測試。"""
        config = SiteConfiguration.get()
        config.maintenance_mode = False
        config.save()

    def test_anonymous_visitor_sees_maintenance_page(self):
        """訪客看到的是維護頁，而且頁面上要有登入的出口。"""
        response = self.client.get(reverse("books:home"))
        self.assertEqual(response.status_code, 503)
        self.assertTemplateUsed(response, "maintenance.html")
        self.assertContains(response, "網站維護中", status_code=503)
        self.assertContains(response, reverse("accounts:login"), status_code=503)

    def test_login_and_admin_remain_reachable(self):
        """登入頁與後台一定要進得去，否則 staff 沒辦法把維護模式關掉。"""
        self.assertEqual(self.client.get(reverse("accounts:login")).status_code, 200)
        self.assertIn(self.client.get(reverse("admin:index")).status_code, (200, 302))

    def test_api_returns_json_503(self):
        """API 要回 JSON 而不是整頁 HTML，前端才解析得了。"""
        response = self.client.get("/api/anything/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "maintenance")

    def test_regular_member_is_blocked_but_can_log_out(self):
        """一般會員被擋下，但登出這條路要留著——他才換得成有權限的帳號。"""
        user = get_user_model().objects.create_user("member", "m@example.com", "pw", birth_date="1990-01-01")
        self.client.force_login(user)
        response = self.client.get(reverse("books:my_books"))
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "沒有管理權限", status_code=503)
        self.assertEqual(self.client.post(reverse("accounts:logout")).status_code, 302)

    def test_staff_uses_site_normally(self):
        """staff 完全不受影響，維護中照樣驗收全站。"""
        staff = get_user_model().objects.create_user(
            "staff", "s@example.com", "pw", birth_date="1990-01-01", is_staff=True
        )
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("books:home")).status_code, 200)

    def test_switch_off_restores_site(self):
        """關掉開關就立刻恢復，不必重啟也不必等快取過期。"""
        config = SiteConfiguration.get()
        config.maintenance_mode = False
        config.save()
        self.assertEqual(self.client.get(reverse("books:home")).status_code, 200)
