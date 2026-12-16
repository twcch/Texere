"""頁首與頁尾的導覽契約：主要導覽只放閱讀與創作，購買 credit 由錢包、帳號選單與頁尾進入。

這一組測試守的是全站共用 base.html 的畫面契約：

* 主要導覽：匿名是首頁 → 公開書櫃，會員再接上我的書櫃 → 閱讀書櫃；購買 credit 不在這裡；
* 錢包只有一顆 credit 餘額，連到 credit 禮包頁，沒有金幣；匿名訪客的帳號區是登入連結、沒有錢包；
* 帳號選單只列 credit 餘額與會員頁面，沒有金幣兌換或作品經營的入口；
* 頁尾「credit 儲值」欄只有「購買 credit」一個連結；
* 目前頁以 aria-current 標示：禮包頁只標錢包的 credit 與頁尾的購買 credit，其他頁不標這兩處。

文字一律用 site_text()、網址一律用 reverse()，HTML 結構以寬鬆的正則比對。
"""
import re
from urllib.parse import urlencode

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User

from .texts import site_text

# 已退役的金幣儲值、金幣兌換與作品經營入口；URL 名稱已不存在，只能比對舊路徑。
RETIRED_PATHS = ("/my/coins/", "/exchange/", "/my/insights/")


def nav_primary(page: str) -> str:
    """導覽列主群組（nav-primary）的 HTML 片段。"""
    match = re.search(r'<div class="nav-group nav-primary">(.*?)</div>', page, re.S)
    assert match, "頁面沒有 nav-primary 區塊"
    return match.group(1)


def nav_wallet(page: str) -> str:
    """頁首帳號區（nav-account）在帳號選單之前的片段：通知、錢包或登入註冊。"""
    match = re.search(r'<div class="nav-group nav-account">(.*?)<details', page, re.S)
    assert match, "頁面沒有 nav-account 區塊"
    return match.group(1)


def account_menu(page: str) -> str:
    """帳號選單面板（nav-menu-panel）的 HTML 片段。"""
    match = re.search(r'<span class="nav-menu-panel"[^>]*>(.*?)</details>', page, re.S)
    assert match, "頁面沒有帳號選單"
    return match.group(1)


def footer_nav(page: str) -> str:
    """頁尾導覽（footer-links）的 HTML 片段。"""
    match = re.search(r'<nav class="footer-links"[^>]*>(.*?)</nav>', page, re.S)
    assert match, "頁面沒有頁尾導覽"
    return match.group(1)


def footer_column(page: str, title: str) -> str:
    """頁尾導覽中標題為 title 的那一欄。"""
    match = re.search(
        rf'<span class="footer-col-title">{re.escape(title)}</span>(.*?)</div>', footer_nav(page), re.S,
    )
    assert match, f"頁尾沒有「{title}」欄"
    return match.group(1)


def nav_anchor(block: str, href: str) -> str:
    """片段裡指到 href 的 <a> 開頭標籤（含屬性）；class 可在 href 之前。"""
    match = re.search(rf'<a (?:class="[^"]*" )?href="{re.escape(href)}"[^>]*>', block)
    assert match, f"沒有指到 {href} 的連結"
    return match.group()


def hrefs(block: str) -> list[str]:
    """片段裡所有連結的 href，依出現順序。"""
    return re.findall(r'href="([^"]*)"', block)


@override_settings(ECPAY_ENABLED=False)
class NavigationTests(TestCase):
    """頁首與頁尾：主要導覽只放閱讀與創作；購買 credit 改由錢包、帳號選單與頁尾進入。"""

    def setUp(self):
        """清快取；建立會員（不預先登入，讓各測試自己決定身分）。"""
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("nav-member", birth_date="1990-01-01", credits=20)
        self.packs = reverse("books:support_packs")

    def assert_in_order(self, block: str, *expected: str):
        """expected 的網址在片段內依序出現，且都只出現一次。"""
        positions = [block.find(f'href="{href}"') for href in expected]
        self.assertTrue(all(position >= 0 for position in positions), (expected, positions))
        self.assertEqual(positions, sorted(positions))
        for href in expected:
            self.assertEqual(block.count(f'href="{href}"'), 1, href)

    def assert_no_retired_entry(self, block: str):
        """片段裡沒有任何指向已退役功能的連結，也沒有金幣餘額。"""
        for href in hrefs(block):
            for path in RETIRED_PATHS:
                self.assertNotIn(path, href)
        self.assertNotIn("data-coin-balance", block)
        self.assertNotIn("coin-chip", block)

    def test_anonymous_primary_navigation_lists_reading_destinations_only(self):
        """匿名訪客：首頁 → 公開書櫃；購買 credit 只在頁尾，帳號區是登入連結，沒有錢包。"""
        response = self.client.get(reverse("books:shelf"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        block = nav_primary(page)
        self.assert_in_order(block, reverse("books:home"), reverse("books:shelf"))
        for href in (reverse("books:my_books"), reverse("books:reading_library"), self.packs):
            self.assertNotIn(f'href="{href}"', block)
        wallet_column = footer_column(page, site_text("footer.col_wallet"))
        self.assertEqual(hrefs(wallet_column), [self.packs])
        self.assertIn(site_text("nav.plans"), wallet_column)
        login_url = reverse("accounts:login") + "?" + urlencode({"next": reverse("books:shelf")})
        self.assertIn(f'href="{login_url}"', nav_wallet(page))
        self.assertNotIn("data-credit-balance", page)
        self.assert_no_retired_entry(page)

    def test_member_navigation_adds_both_libraries_and_keeps_only_the_credit_wallet(self):
        """會員：主要導覽多了我的書櫃與閱讀書櫃；錢包與帳號選單各只有一個 credit 餘額連到禮包頁。"""
        self.client.force_login(self.user)
        response = self.client.get(reverse("books:home"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        primary = nav_primary(page)
        self.assert_in_order(
            primary,
            reverse("books:home"), reverse("books:shelf"),
            reverse("books:my_books"), reverse("books:reading_library"),
        )
        self.assertNotIn(f'href="{self.packs}"', primary)
        wallet = nav_wallet(page)
        self.assertEqual(re.findall(r'<a class="credit-chip[^"]*"', wallet), ['<a class="credit-chip"'])
        self.assert_in_order(wallet, self.packs)
        self.assertEqual(wallet.count("data-credit-balance"), 1)
        self.assertIn(f'<span class="sr-only">{site_text("nav.plans")}：</span>', wallet)
        menu = account_menu(page)
        self.assertEqual(hrefs(menu).count(self.packs), 1)
        self.assertEqual(menu.count("data-credit-balance"), 1)
        self.assertIn(f'href="{reverse("accounts:account")}"', menu)
        self.assertEqual(hrefs(footer_column(page, site_text("footer.col_wallet"))), [self.packs])
        self.assert_no_retired_entry(page)

    def test_plans_page_only_marks_the_plans_links(self):
        """credit 禮包頁：只有錢包的 credit 與頁尾的購買 credit 是目前頁，主要導覽與帳號選單都不標。"""
        self.client.force_login(self.user)
        response = self.client.get(self.packs)
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        wallet = nav_wallet(page)
        self.assertIn('aria-current="page"', nav_anchor(wallet, self.packs))
        self.assertEqual(wallet.count("aria-current"), 1)
        footer = footer_nav(page)
        self.assertIn('aria-current="page"', nav_anchor(footer, self.packs))
        self.assertEqual(footer.count("aria-current"), 1)
        self.assertNotIn("aria-current", nav_primary(page))
        self.assertNotIn("aria-current", account_menu(page))

    def test_other_member_pages_do_not_mark_the_plans_links(self):
        """其他頁面：aria-current 留給該頁自己的導覽項目，錢包與頁尾的購買 credit 都不標。"""
        self.client.force_login(self.user)
        for name, section in (("books:home", nav_primary), ("books:my_books", nav_primary), ("accounts:account", account_menu)):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                page = response.content.decode()
                self.assertIn('aria-current="page"', nav_anchor(section(page), reverse(name)))
                self.assertNotIn("aria-current", nav_anchor(nav_wallet(page), self.packs))
                self.assertNotIn("aria-current", nav_anchor(footer_nav(page), self.packs))
