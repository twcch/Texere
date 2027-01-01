"""工作台不同分頁的存檔、重送、排序與重新生成。"""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse

from .endpoints.props import prop_detail
from .field_versions import field_versions
from .models import Book, Chapter, Character, Prop
from .revisions import content_version


class StudioFieldVersionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(
            username="studio-author", birth_date="1990-01-01", credits=200,
        )
        cls.book = Book.objects.create(owner=cls.author, title="歸途", global_prompt="沙漠")
        cls.chapter = Chapter.objects.create(
            book=cls.book, order=1, title="回鄉", prompt="沙丘", content="原稿",
        )
        cls.second = Chapter.objects.create(book=cls.book, order=2)
        cls.character = Character.objects.create(book=cls.book, name="商人", ai_notes="出發")
        cls.prop = Prop.objects.create(book=cls.book, name="地圖", profile="捲軸")
        cls.prop.chapters.add(cls.chapter)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)
        studio = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])
        self.versions = self.client.get(studio).context["studio_cfg"]["fieldVersions"]

    def edit(self, resource, **data):
        endpoint = resource._meta.model_name
        args = [self.book.pk] if endpoint == "book" else [self.book.pk, resource.pk]
        return self.client.patch(reverse(f"api:{endpoint}", args=args), data, content_type="application/json")

    def conflict(self, response, code="field_conflict"):
        self.assertEqual(response.status_code, 409)
        error = response.json()["error"]
        self.assertEqual(error["code"], code)
        return error

    def test_title_revision_retry_and_independent_prompt_edit(self):
        versions = self.versions["chapter"]
        first = self.edit(self.chapter, title="踏上歸途", expected_versions=versions)
        updated = first.json()["field_versions"]
        self.assertEqual(set(updated), {"title"})
        self.assertNotEqual(updated["title"], versions["title"])
        self.chapter.refresh_from_db()
        timestamp = self.chapter.updated_at
        revisions = self.chapter.revisions.count()
        retry = self.edit(self.chapter, title="踏上歸途", expected_versions=versions)
        self.assertEqual(retry.json()["field_versions"], updated)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.updated_at, timestamp)
        self.assertEqual(self.chapter.revisions.count(), revisions)
        # 同一份舊畫面仍能安全寫入未變動的提示。
        other = self.edit(self.chapter, prompt="驛站", expected_versions=versions)
        self.assertEqual(set(other.json()["field_versions"]), {"prompt"})
        denied = self.edit(
            self.chapter, title="錯過", content="不應寫入", expected_versions=versions,
            expected_content_version=content_version(self.chapter),
        )
        error = self.conflict(denied)
        self.assertEqual(error["current_versions"], updated)
        self.assertEqual(error["current_values"], {"title": "踏上歸途"})
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.prompt, self.chapter.content), ("驛站", "原稿"))
        self.assertEqual(self.chapter.revisions.count(), revisions)
        accepted = self.edit(self.chapter, title="合併後", expected_versions=error["current_versions"])
        self.assertEqual(accepted.json()["title"], "合併後")

    def test_related_rows_and_scalar_values_are_one_patch_on_each_resource(self):
        rows = [{"label": "天氣", "value": "雨季"}, {"label": "地形", "value": ""}]
        for obj, field in (
            (self.book, "global_prompt"), (self.chapter, "prompt"),
            (self.character, "profile"), (self.prop, "profile"),
        ):
            with self.subTest(field=field, model=type(obj)):
                versions = self.versions[obj._meta.model_name]
                if field == "profile":
                    versions = versions[str(obj.pk)]
                initial = getattr(obj, field)
                result = self.edit(obj, prompt_details=rows, expected_versions=versions)
                token = result.json()["field_versions"]["prompt_details"]
                stored_ids = list(obj.prompt_details.values_list("pk", flat=True))
                retry = self.edit(obj, prompt_details=rows, expected_versions=versions)
                self.assertEqual(retry.json()["field_versions"]["prompt_details"], token)
                self.assertEqual(list(obj.prompt_details.values_list("pk", flat=True)), stored_ids)
                stale = self.edit(
                    obj, expected_versions=versions, prompt_details=[], **{field: "舊分頁輸入"},
                )
                error = self.conflict(stale)
                self.assertEqual(error["current_values"], {"prompt_details": rows})
                self.assertEqual(error["current_versions"], {"prompt_details": token})
                obj.refresh_from_db()
                self.assertEqual(getattr(obj, field), initial)
                self.assertEqual(list(obj.prompt_details.values_list("pk", flat=True)), stored_ids)

    def test_new_cards_have_versions_and_ai_changes_to_notes_are_detected(self):
        for endpoint in ("api:characters", "api:props"):
            url = reverse(endpoint, args=[self.book.pk])
            payload = self.client.post(url, {"name": "小白"}, content_type="application/json").json()
            self.assertEqual(set(payload["field_versions"]), set(payload) - {"id", "field_versions"})
        old = self.versions["character"][str(self.character.pk)]
        Character.objects.filter(pk=self.character.pk).update(ai_notes="抵達")
        denied = self.edit(self.character, ai_notes="尚未出發", expected_versions=old)
        self.assertEqual(self.conflict(denied)["current_values"], {"ai_notes": "抵達"})
        self.assertEqual(self.edit(self.character, name="旅人", expected_versions=old).status_code, 200)

    def test_chapter_membership_and_explicit_original_values(self):
        old = self.versions["prop"][str(self.prop.pk)]
        original = [self.chapter.pk]
        both = [self.second.pk, self.chapter.pk]
        ok = self.edit(self.prop, chapter_ids=both, expected_fields={"chapter_ids": original})
        token = ok.json()["field_versions"]
        error = self.conflict(self.edit(self.prop, chapter_ids=[], expected_versions=old))
        self.assertEqual(error["current_versions"], token)
        self.assertEqual(error["current_values"]["chapter_ids"], sorted(both))
        # 以不同排列提供相同集合仍可成功存檔。
        ok = self.edit(self.prop, chapter_ids=[], expected_fields={"chapter_ids": both})
        self.assertEqual(ok.json()["chapter_ids"], [])
        self.assertEqual(set(ok.json()["field_versions"]), {"chapter_ids"})

    def test_guard_requires_all_changed_fields_and_never_leaks_another_users_values(self):
        for versions in (None, {}, [], {"title": self.versions["book"]["title"]}):
            with self.subTest(versions=versions):
                denied = self.edit(self.book, title="更名", is_public=True, expected_versions=versions)
                self.conflict(denied)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "歸途")
        self.assertFalse(self.book.is_public)
        self.client.force_login(get_user_model().objects.create_user(
            username="other-author", birth_date="1990-01-01",
        ))
        for obj in (self.book, self.chapter, self.character, self.prop):
            denied = self.edit(obj, prompt_details=[], expected_versions={})
            self.assertEqual(denied.status_code, 404)
            self.assertNotIn(b"current_values", denied.content)

    def test_generation_from_stale_tab_is_blocked_before_planning_or_spending(self):
        url = reverse("api:generations", args=[self.book.pk, self.chapter.pk])
        versions = self.versions["chapter"]
        old_body = content_version(self.chapter)
        Chapter.objects.filter(pk=self.chapter.pk).update(content="已儲存", prompt="遠方")
        with patch("books.endpoints.generation.plan_generation") as plan:
            for data in ({"expected_content_version": old_body}, {"expected_content": "原稿"}):
                response = self.client.post(url, data, content_type="application/json")
                self.assertEqual(self.conflict(response, "content_conflict")["current_content"], "已儲存")
            data = {"expected_content": "已儲存", "expected_versions": versions}
            error = self.conflict(self.client.post(url, data, content_type="application/json"))
            self.assertEqual(error["current_values"], {"prompt": "遠方"})
            plan.assert_not_called()
        self.author.refresh_from_db()
        self.assertEqual(self.author.credits, 200)

    def test_volume_batch_rejects_stale_original_without_moving_unaffected_chapters(self):
        ids = [self.chapter.pk, self.second.pk]
        data = {"chapter_ids": ids, "volume": "中卷", "expected_volumes": {str(pk): "" for pk in ids}}
        url = reverse("api:chapter_volumes", args=[self.book.pk])
        Chapter.objects.filter(pk=ids[0]).update(volume="上卷")
        response = self.client.post(url, data, content_type="application/json")
        self.conflict(response, "volume_conflict")
        self.assertEqual(list(self.book.chapters.values_list("volume", flat=True)), ["上卷", ""])
        data["expected_volumes"][str(ids[0])] = "上卷"
        for _ in range(2):
            self.assertEqual(self.client.post(url, data, content_type="application/json").status_code, 200)
        self.assertEqual(list(self.book.chapters.values_list("volume", flat=True)), ["中卷", "中卷"])

    def test_stale_order_and_added_rows_cannot_replace_the_latest_order(self):
        Character.objects.create(book=self.book, name="客人")
        Prop.objects.create(book=self.book, name="指針")
        for kind in ("chapter", "character", "prop"):
            with self.subTest(kind=kind):
                url = reverse(f"api:{kind}_order", args=[self.book.pk])
                rows = getattr(self.book, kind + "s")
                initial = list(rows.values_list("pk", flat=True))
                newest = initial[::-1]
                ok = self.client.put(url, {"ids": newest, "expected_ids": initial}, content_type="application/json")
                self.assertEqual(ok.status_code, 200)
                for old in (initial, initial[:1]):
                    stale = self.client.put(url, {"ids": old, "expected_ids": old}, content_type="application/json")
                    self.assertEqual(self.conflict(stale, "order_conflict")["current_ids"], newest)
                self.assertEqual(list(rows.values_list("pk", flat=True)), newest)


class ConcurrentFieldTests(TransactionTestCase):
    def test_only_one_concurrent_patch_can_replace_a_profile_and_its_rows(self):
        cache.clear()
        self.addCleanup(cache.clear)
        user = get_user_model().objects.create_user(username="two-tabs", birth_date="1990-01-01")
        book = Book.objects.create(owner=user, title="地圖")
        prop = Prop.objects.create(book=book, name="指南針")
        versions = field_versions(prop)
        start = Barrier(2, timeout=10)

        def write(value):
            db = connections["default"]
            try:
                request = RequestFactory().patch("/", {
                    "profile": value, "prompt_details": [{"label": "方位", "value": value}],
                    "expected_versions": versions,
                }, content_type="application/json")
                request.user = get_user_model().objects.get(pk=user.pk)
                start.wait()
                response = prop_detail(request, book.pk, prop.pk)
                return response.status_code, json.loads(response.content)
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = sorted(workers.map(write, ("東", "西")), key=lambda item: item[0])
        self.assertEqual((first[0], second[0]), (200, 409))
        self.assertEqual(second[1]["error"]["current_versions"], first[1]["field_versions"])
        prop.refresh_from_db()
        self.assertEqual(prop.profile, first[1]["profile"])
        self.assertEqual(prop.prompt_details.get().value, prop.profile)
