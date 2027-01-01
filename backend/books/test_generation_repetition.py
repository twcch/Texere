"""串流重複迴圈：偵測短單位重複、自動停止，只保留迴圈前的內容並依保留字數結算。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase

from accounts.models import User
from audit.models import ActivityLog, AiCallLog
from books.api import generations
from books.llm.repetition import (
    CHECK_EVERY_CHARS,
    LOOP_MAX_PERIOD,
    LOOP_MIN_CHARS,
    LOOP_MIN_REPEATS,
    RepetitionGuard,
    kept_before_loop,
    loop_cut,
    loop_period,
)
from books.models import Book, Chapter, Character, LlmModel
from books.utils import count_chars
from core.models import SiteConfiguration

# 一段沒有連續重複的正常敘述，用來確認偵測不會誤判。
PROSE = (
    "林夏把傘收進門邊的鐵桶，雨水順著傘骨滴成一條細線。"
    "客廳裡的電視還開著，新聞主播正在說明天的颱風路徑，沒有人在看。"
    "她在玄關脫下濕透的鞋子，聽見廚房傳來碗盤碰撞的聲音。"
    "「回來了？」母親的聲音從水聲後面傳出來，帶著一點疲倦。"
    "她應了一聲，把背包放在沙發扶手上，才發現手機在口袋裡震個不停。"
    "螢幕上是一個陌生的號碼，訊息只有短短一句：明天早上七點，老地方見。"
    "她盯著那行字看了很久，久到電視裡的主播換成了天氣預報的配樂。"
)
# 長度超過 LOOP_MIN_CHARS / LOOP_MIN_REPEATS，三次完整重複才達到門檻。
SENTENCE = (
    "他把那封寫了一半的信折好塞進抽屜，轉身對著鏡子練習明天要說的話，"
    "卻怎麼也想不起第一句該用什麼語氣開口，才不會顯得太刻意又不至於冷淡。他嘆了口氣。"
)


class LoopDetectionTests(SimpleTestCase):
    def test_candidate_scan_keeps_the_shortest_period_at_every_boundary(self):
        # 每個單位只有一個星號，其他末字雖然相同，不能誤認為更短的週期。
        for period in (2, 3, 66, 67, 68, LOOP_MAX_PERIOD - 1, LOOP_MAX_PERIOD, LOOP_MAX_PERIOD + 1):
            unit = "海" * (period - 2) + "🌟海"
            span = max(LOOP_MIN_CHARS, period * LOOP_MIN_REPEATS)
            tail = (unit * (span // period + 1))[-span:]
            with self.subTest(period=period):
                self.assertEqual(loop_period(tail), period if period <= LOOP_MAX_PERIOD else None)
                self.assertIsNone(loop_period(tail[1:]))

    def test_guard_checks_the_same_suffix_across_tiny_empty_and_oversized_chunks(self):
        guard = RepetitionGuard()
        self.assertIsNone(guard.feed(PROSE * 10 + "聲" * (LOOP_MIN_CHARS - CHECK_EVERY_CHARS)))
        for _ in range(CHECK_EVERY_CHARS - 1):
            self.assertIsNone(guard.feed(""))
            self.assertIsNone(guard.feed("聲"))
        self.assertEqual(guard.feed("聲"), 1)

    def test_a_short_unit_counts_as_a_loop_only_after_it_fills_the_minimum_span(self):
        opening = "她推開窗，夜風把燭火吹得一晃。"
        self.assertIsNone(loop_period(opening + "嗯啊" * (LOOP_MIN_CHARS // 2 - 1)))
        self.assertEqual(loop_period(opening + "嗯啊" * (LOOP_MIN_CHARS // 2)), 2)
        self.assertEqual(loop_period(opening + "啊" * LOOP_MIN_CHARS), 1)

    def test_a_repeated_sentence_needs_three_full_repeats(self):
        self.assertGreater(len(SENTENCE) * LOOP_MIN_REPEATS, LOOP_MIN_CHARS)
        self.assertEqual(loop_period(PROSE + SENTENCE * 3), len(SENTENCE))
        self.assertIsNone(loop_period(PROSE + SENTENCE * 2 + SENTENCE[: len(SENTENCE) // 2]))

    def test_ordinary_prose_with_brief_repetition_is_never_flagged(self):
        text = (
            PROSE + "「哈哈哈哈哈哈！」他笑得直不起腰。" + "……" * 6 + "不、不、不、不。\n\n＊＊＊\n\n"
            + SENTENCE + PROSE + SENTENCE
        )
        guard = RepetitionGuard()
        for index in range(0, len(text), 7):
            self.assertIsNone(guard.feed(text[index:index + 7]))
        self.assertIsNone(loop_period(text))

    def test_the_cut_keeps_one_occurrence_and_drops_every_repeat(self):
        text = "她咬著牙說：" + "我恨你" * 120
        period = loop_period(text)
        self.assertEqual(period, 3)
        self.assertEqual(loop_cut(text, period), len("她咬著牙說：我恨你"))
        self.assertEqual(kept_before_loop(text, period), "她咬著牙說：我恨你")

    def test_a_loop_from_the_first_character_keeps_nothing(self):
        text = "啊" * 500
        self.assertEqual(kept_before_loop(text, loop_period(text)), "")
        spaced = "\n\n" + "嗯啊" * 300
        self.assertEqual(kept_before_loop(spaced, loop_period(spaced)), "")

    def test_the_guard_reports_within_one_check_interval_of_the_threshold(self):
        guard = RepetitionGuard()
        self.assertIsNone(guard.feed(PROSE))
        fed, period = 0, None
        while period is None and fed < 10_000:
            fed += 2
            period = guard.feed("嗯啊")
        self.assertEqual(period, 2)
        self.assertLessEqual(fed, LOOP_MIN_CHARS + CHECK_EVERY_CHARS + 2)


class RepetitionStopTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = True
        config.default_chapter_chars = 2000
        config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="loop-author", credits=1000)
        self.model = LlmModel.objects.create(name="迴圈模型", vendor="Test", openrouter_id="test/loop", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="迴圈測試", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        # 有帶入角色時，成功的生成會接著跑角色註記；迴圈停止後不該再呼叫模型。
        Character.objects.create(book=self.book, name="林夏", role=Character.Role.LEAD)
        self.consumed, self.closed = [], []

    def looping_stream(self, before, unit="嗯啊", repeats=50_000):
        def stream(*args, **kwargs):
            try:
                if before:
                    self.consumed.append(before)
                    yield before
                for _ in range(repeats):
                    self.consumed.append(unit)
                    yield unit
            finally:
                self.closed.append(True)

        return stream

    def generate(self):
        request = RequestFactory().post("/api/generate/", data="{}", content_type="application/json")
        request.user = self.user
        response = generations(request, self.book.pk, self.chapter.pk)
        return [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]

    def test_a_looping_draft_stops_by_itself_keeps_the_text_before_the_loop_and_bills_only_that(self):
        before = "林夏推開門，屋裡的燈還亮著。\n\n她屏住呼吸："
        with patch("books.services.stream_chat", side_effect=self.looping_stream(before)), patch(
            "books.services.complete_chat",
        ) as notes:
            events = self.generate()
        kept = before + "嗯啊"
        # 沒有等上游把五萬次重複寫完：偵測到就關閉串流。
        self.assertEqual(self.closed, [True])
        self.assertLess(sum(len(part) for part in self.consumed), 1_000)
        final = events[-1]
        self.assertIn("重複", final["error"])
        self.assertEqual(final["status"], Chapter.Status.DRAFT)
        self.assertEqual(final["content"], kept)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DRAFT, kept))
        cost = self.model.cost_for_chars(count_chars(kept))
        self.assertEqual((final["cost"], final["chapter_cost"], final["character_ai_notes_cost"]), (cost, cost, 0))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(final["balance"], 1000 - cost)
        notes.assert_not_called()
        log = AiCallLog.objects.get()
        self.assertEqual((log.status, log.error_type, log.charged_credits), (AiCallLog.Status.FAILED, "RepetitionLoop", cost))
        self.assertEqual(log.response_meta["loop_period"], 2)
        self.assertEqual(log.response_meta["kept_chars"], count_chars(kept))
        event = ActivityLog.objects.get(action="ai.chapter_generation_failed")
        self.assertEqual(event.details["reason"], "repetition_loop")
        self.assertEqual(event.details["charged_credits"], cost)
        self.assertNotIn("嗯啊嗯啊", str(event.details))

    def test_a_looping_rewrite_restores_the_finished_chapter_and_sends_no_draft(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="完成的原稿。", word_count=5, status=Chapter.Status.DONE)
        before = "新的開頭寫得還不錯。"
        with patch("books.services.stream_chat", side_effect=self.looping_stream(before)), patch(
            "books.services.complete_chat",
        ) as notes:
            events = self.generate()
        final = events[-1]
        self.assertIn("重複", final["error"])
        self.assertEqual(final["status"], Chapter.Status.DONE)
        self.assertNotIn("content", final)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, "完成的原稿。"))
        cost = self.model.cost_for_chars(count_chars(before + "嗯啊"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        notes.assert_not_called()

    def test_a_loop_from_the_first_character_keeps_the_old_draft_and_refunds_everything(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="作者先寫的草稿", word_count=7)
        with patch("books.services.stream_chat", side_effect=self.looping_stream("", unit="啊")):
            events = self.generate()
        final = events[-1]
        self.assertEqual(final["cost"], 0)
        self.assertEqual(final["content"], "作者先寫的草稿")
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DRAFT, "作者先寫的草稿"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(AiCallLog.objects.get().charged_credits, 0)

    def test_prose_with_brief_repetition_still_completes_normally(self):
        text = PROSE + "「哈哈哈哈哈哈！」" + "……" * 6 + PROSE
        deltas = [text[index:index + 5] for index in range(0, len(text), 5)]
        with patch("books.services.stream_chat", return_value=iter(deltas)), patch(
            "books.services.complete_chat", return_value='{"updates": []}',
        ):
            events = self.generate()
        self.assertTrue(events[-1]["done"])
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, text))
