"""未達字數自動續寫：只用於重寫本章，續寫的字接在同一個串流後面，照實計費且不超過預扣。"""
import json
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import ActivityLog, AiCallLog
from books import services
from books.api import generations
from books.application.generation import writing
from books.application.generation.writing import (
    CONTINUATION_DONE_SENTINEL,
    CONTINUATION_MAX_ROUNDS,
    CONTINUATION_MIN_ADDED_CHARS,
    CONTINUATION_THRESHOLD,
    _continuation_seam,
    _sentinel_state,
)
from books.llm.repetition import loop_period
from books.models import Book, Chapter, Character, LlmModel, cn_number
from books.utils import count_chars
from core.models import SiteConfiguration
from core.testing import keep_database_connection

VERBS = ("推開", "望著", "收起", "想起", "放下", "摸到", "聽見", "拉緊", "繞過", "擦掉", "藏好")
THINGS = ("那扇木門", "窗外的雨", "桌上的信", "冰冷的鑰匙", "褪色的照片", "遠處的燈", "濕透的外套")


def prose(chars: int, who: str = "林夏") -> str:
    """不會被重複偵測誤判的敘述，非空白字數至少 chars，以句號收尾。"""
    sentences, index = [], 0
    while count_chars("".join(sentences)) < chars:
        index += 1
        sentences.append(f"{who}第{cn_number(index)}次{VERBS[index % len(VERBS)]}{THINGS[index % len(THINGS)]}。")
    text = "".join(sentences)
    assert loop_period(text) is None
    return text


def chunks(text: str, size: int = 40) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)]


class SeamAndSentinelTests(SimpleTestCase):
    def test_constants(self):
        self.assertEqual((CONTINUATION_THRESHOLD, CONTINUATION_MAX_ROUNDS, CONTINUATION_MIN_ADDED_CHARS), (0.8, 2, 200))
        self.assertIn(CONTINUATION_DONE_SENTINEL, writing.CONTINUATION_PROMPT.format(
            written=1, target=2, sentinel=CONTINUATION_DONE_SENTINEL,
        ))

    def test_sentinel_state_needs_enough_characters_to_decide(self):
        self.assertEqual(_sentinel_state(""), "pending")
        self.assertEqual(_sentinel_state("\n（本"), "pending")
        self.assertEqual(_sentinel_state("（本章已完）"), "done")
        self.assertEqual(_sentinel_state(" (本章已完)\n"), "done")
        self.assertEqual(_sentinel_state("本章已完"), "done")
        self.assertEqual(_sentinel_state("「你來了。」"), "text")
        self.assertEqual(_sentinel_state("本來"), "text")

    def test_paragraphs_never_stick_together(self):
        self.assertEqual(_continuation_seam("她笑了。", "「走吧。」"), "\n\n「走吧。」")
        self.assertEqual(_continuation_seam("她笑了。」", "他說"), "\n\n他說")
        self.assertEqual(_continuation_seam("她笑了。\n", "「走吧。」"), "\n「走吧。」")
        self.assertEqual(_continuation_seam("她笑了。\n\n", "\n\n「走吧。」"), "「走吧。」")
        self.assertEqual(_continuation_seam("她笑了", "\n「走吧。」"), "\n\n「走吧。」")
        # 停在句子中間才直接接上。
        self.assertEqual(_continuation_seam("她慢慢地", "轉過身。"), "轉過身。")


class GenerationContinuationTests(TestCase):
    TARGET = 2000   # 費率 10/千字 → 正文預扣 20；續寫門檻 1,600 字

    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = True
        config.default_chapter_chars = self.TARGET
        config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="continuation-author", credits=1000)
        self.model = LlmModel.objects.create(name="續寫模型", vendor="Test", openrouter_id="test/cont", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="續寫測試", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="雨夜")
        self.estimate = self.model.estimate_cost(self.TARGET)
        self.calls = []

    def scripted(self, *responses):
        """依序回應每一次 stream_chat；像真正的傳輸層一樣把送出與收到的內容交給記錄鏈。"""
        queue = [list(r) if isinstance(r, (list, tuple)) else chunks(r) for r in responses]

        def stream(model_id, messages, config, record=None, **kwargs):
            self.calls.append(messages)
            parts = queue.pop(0) if queue else []
            if record is not None:
                record.request_sent(endpoint="https://example.test", payload={"messages": messages}, streaming=True)
            for part in parts:
                if isinstance(part, Exception):
                    raise part
                if record is not None:
                    record.append_delta(part)
                yield part

        return stream

    def response(self, body=None):
        request = RequestFactory().post("/api/generate/", data=json.dumps(body or {}), content_type="application/json")
        request.user = self.user
        return generations(request, self.book.pk, self.chapter.pk)

    @staticmethod
    def events(response):
        return [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]

    def generate(self, *responses, body=None):
        with patch("books.services.stream_chat", side_effect=self.scripted(*responses)), patch(
            "books.services.complete_chat", return_value='{"updates": []}',
        ):
            events = self.events(self.response(body))
        streamed = "".join(event.get("delta", "") for event in events)
        return events, streamed

    def test_opening_the_studio_does_not_take_back_a_generation_that_is_still_writing(self):
        """續寫、分段或較慢的模型都可能寫超過 10 分鐘；別的分頁打開工作台時，不能把還在收字的章節當成中斷收回。"""
        real_now, minutes, seen = timezone.now, [0], []

        def call(steps):
            for minute, name, studio_opened in steps:
                minutes[0] = minute
                if studio_opened:
                    client = Client()
                    client.force_login(self.user)
                    client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]))
                    seen.append(Chapter.objects.get(pk=self.chapter.pk).status)
                yield from chunks(prose(420, name))

        for label, calls in {
            "一次呼叫寫了 12 分鐘": [[(0, "林昭", False), (4, "周晴", False), (8, "阿凱", False), (12, "沈青", True)]],
            "續寫後超過 10 分鐘": [[(0, "林昭", False), (7, "周晴", False)], [(8, "阿凱", False), (11, "沈青", True)]],
        }.items():
            with self.subTest(label), patch(
                "django.utils.timezone.now", side_effect=lambda: real_now() + timedelta(minutes=minutes[0]),
            ), patch("books.services.stream_chat", side_effect=[call(steps) for steps in calls]), patch(
                "books.services.complete_chat", return_value='{"updates": []}',
            ):
                minutes[0] = 0
                self.chapter = Chapter.objects.create(book=self.book, order=Chapter.objects.count() + 1, title=label)
                events = self.events(self.response())
                self.chapter.refresh_from_db()
                self.assertEqual(seen.pop(), Chapter.Status.GENERATING)
                self.assertTrue(events[-1].get("done"), events[-1])
                self.assertEqual(self.chapter.status, Chapter.Status.DONE)
                self.assertGreaterEqual(self.chapter.word_count, 1600)

    def test_a_short_draft_is_continued_and_streamed_seamlessly(self):
        first, more = prose(1000), prose(800, who="周遠")
        events, streamed = self.generate(first, more)
        self.assertEqual(len(self.calls), 2)
        original, continuation = self.calls
        self.assertEqual(continuation[: len(original)], original)
        self.assertEqual(continuation[len(original)], {"role": "assistant", "content": first})
        instruction = continuation[-1]
        self.assertEqual(instruction["role"], "user")
        self.assertIn(f"目前約 {count_chars(first)} 字，本章至少 {self.TARGET} 字", instruction["content"])
        self.assertIn(CONTINUATION_DONE_SENTINEL, instruction["content"])
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(sum(1 for event in events if event.get("done")), 1)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, first + "\n\n" + more)
        self.assertEqual(streamed, self.chapter.content)
        self.assertEqual(done["words"], count_chars(first + more))
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_a_draft_reaching_the_threshold_is_not_continued(self):
        text = prose(int(self.TARGET * CONTINUATION_THRESHOLD))
        events, _ = self.generate(text, prose(500, who="周遠"))
        self.assertEqual(len(self.calls), 1)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, text)
        self.assertEqual(AiCallLog.objects.count(), 1)

    def test_at_most_two_rounds(self):
        parts = [prose(400), prose(300, who="周遠"), prose(300, who="阿青"), prose(300, who="老陳")]
        events, streamed = self.generate(*parts)
        self.assertEqual(len(self.calls), 1 + CONTINUATION_MAX_ROUNDS)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "\n\n".join(parts[:3]))
        self.assertNotIn("老陳", streamed)
        self.assertEqual(AiCallLog.objects.count(), 3)
        # 第二輪續寫拿到的是含第一輪續寫的全文。
        self.assertEqual(self.calls[2][-2]["content"], "\n\n".join(parts[:2]))

    def test_a_round_adding_too_little_stops_but_keeps_its_text(self):
        first, little = prose(500), prose(CONTINUATION_MIN_ADDED_CHARS - 50, who="周遠")
        events, _ = self.generate(first, little, prose(800, who="阿青"))
        self.assertEqual(len(self.calls), 2)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, first + "\n\n" + little)

    def test_the_sentinel_round_is_discarded_and_never_streamed(self):
        for reply in (["（本", "章已", "完）"], ["\n（本章已完）\n\n他又補了一句不該出現的話。"]):
            with self.subTest(reply=reply):
                Chapter.objects.filter(pk=self.chapter.pk).update(content="", status=Chapter.Status.DRAFT)
                self.chapter.refresh_from_db()
                self.calls = []
                first = prose(1000)
                events, streamed = self.generate(first, reply, prose(800, who="周遠"))
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(streamed, first)
                self.assertNotIn("本章已完", json.dumps(events, ensure_ascii=False))
                self.chapter.refresh_from_db()
                self.assertEqual(self.chapter.content, first)
                last = AiCallLog.objects.order_by("-pk").first()
                self.assertTrue(last.response_meta["discarded_sentinel"])
                self.assertEqual(last.charged_credits, 0)

    def test_user_stop_never_starts_a_continuation(self):
        with patch("books.services.stream_chat", side_effect=self.scripted(chunks(prose(600)))), patch(
            "books.services.complete_chat",
        ) as notes:
            response = self.response()
            stream = iter(response.streaming_content)
            next(stream)
            response.close()
        notes.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.DISCONNECTED)

    def test_user_stop_during_a_continuation_bills_what_was_delivered(self):
        first = prose(1000)
        more = chunks(prose(800, who="周遠"))
        with patch("books.services.stream_chat", side_effect=self.scripted(first, more)):
            response = self.response()
            stream = iter(response.streaming_content)
            delivered = ""
            while "周遠" not in delivered:
                delivered += json.loads(next(stream).decode().removeprefix("data: ")).get("delta", "")
            response.close()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.content, delivered.strip())
        cost = min(self.model.cost_for_chars(count_chars(delivered)), self.estimate)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        main, cont = AiCallLog.objects.order_by("pk")
        self.assertEqual(main.status, AiCallLog.Status.SUCCEEDED)
        self.assertEqual(cont.status, AiCallLog.Status.DISCONNECTED)
        self.assertEqual(main.charged_credits + cont.charged_credits, cost)

    def test_expand_mode_is_never_continued(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原稿。", word_count=3, status=Chapter.Status.DONE)
        events, _ = self.generate(prose(300), prose(800, who="周遠"), body={"mode": "expand"})
        self.assertTrue(events[-1]["done"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(AiCallLog.objects.get().purpose, AiCallLog.Purpose.CHAPTER_EXPANSION)

    def test_billing_counts_every_round(self):
        first, more = prose(1000), prose(700, who="周遠")
        events, _ = self.generate(first, more)
        cost = self.model.cost_for_chars(count_chars(first + more))
        self.assertLess(cost, self.estimate)
        self.assertGreater(cost, self.model.cost_for_chars(count_chars(first)))
        done = events[-1]
        self.assertEqual((done["cost"], done["chapter_cost"]), (cost, cost))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost])

    def test_billing_never_exceeds_the_reservation(self):
        first, more = prose(1500), prose(1500, who="周遠")
        self.assertGreater(self.model.cost_for_chars(count_chars(first + more)), self.estimate)
        events, _ = self.generate(first, more)
        self.assertEqual(events[-1]["chapter_cost"], self.estimate)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - self.estimate)
        self.assertEqual(sum(AiCallLog.objects.values_list("charged_credits", flat=True)), self.estimate)

    def test_every_round_has_its_own_ai_record(self):
        parts = [prose(400), prose(300, who="周遠"), prose(300, who="阿青")]
        events, _ = self.generate(*parts)
        logs = list(AiCallLog.objects.order_by("pk"))
        self.assertEqual(len(logs), 3)
        self.assertEqual({log.purpose for log in logs}, {AiCallLog.Purpose.CHAPTER_GENERATION})
        self.assertEqual({log.status for log in logs}, {AiCallLog.Status.SUCCEEDED})
        self.assertNotIn("續寫", logs[0].target_repr)
        self.assertIn("自動續寫第 1 輪", logs[1].target_repr)
        self.assertIn("自動續寫第 2 輪", logs[2].target_repr)
        self.assertEqual([log.response_meta.get("continuation_round") for log in logs[1:]], [1, 2])
        self.assertEqual([log.response_text for log in logs], parts)
        self.assertEqual(logs[1].request_messages[-2]["role"], "assistant")
        self.assertEqual(sum(log.charged_credits for log in logs), events[-1]["chapter_cost"])
        self.assertEqual(logs[-1].response_meta["result_chars"], events[-1]["words"])
        event = ActivityLog.objects.get(action="ai.chapter_generation_completed")
        self.assertEqual(event.details["continuation_rounds"], 2)

    def test_a_failed_continuation_keeps_the_new_text_and_bills_delivered_text(self):
        # 續寫只是加分：續寫那一輪失敗時，主回合寫好的正文照常保存成新稿，不還原舊稿。
        Chapter.objects.filter(pk=self.chapter.pk).update(content="完成的舊稿。", word_count=6, status=Chapter.Status.DONE)
        first, partial = prose(1000), prose(100, who="周遠")
        events, streamed = self.generate(first, [partial, services.LlmError("模型中斷")])
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertNotIn("error", done)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, streamed.strip())
        self.assertEqual(done["content"], self.chapter.content)
        cost = self.model.cost_for_chars(count_chars(streamed))
        self.assertEqual(done["chapter_cost"], cost)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        main, cont = AiCallLog.objects.order_by("pk")
        self.assertEqual((main.status, cont.status), (AiCallLog.Status.SUCCEEDED, AiCallLog.Status.FAILED))
        self.assertEqual(main.charged_credits + cont.charged_credits, cost)
        event = ActivityLog.objects.get(action="ai.chapter_generation_completed")
        self.assertEqual(event.details["continuation_issue"], "llm_error")

    def test_a_failure_before_any_continuation_text_keeps_the_main_draft(self):
        first = prose(1000)
        events, streamed = self.generate(first, [services.LlmError("流量限制")])
        self.assertTrue(events[-1]["done"])
        self.assertEqual(streamed, first)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, first))

    def test_a_loop_inside_a_continuation_stops_it_and_keeps_the_text_before_the_loop(self):
        first = prose(1000)
        events, _ = self.generate(first, ["「不要。」"] + ["嗯啊"] * 5000, prose(800, who="阿青"))
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(len(self.calls), 2)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertTrue(self.chapter.content.startswith(first + "\n\n「不要。」"))
        self.assertNotIn("嗯啊嗯啊", self.chapter.content)
        self.assertEqual(done["content"], self.chapter.content)
        self.assertEqual(done["words"], count_chars(self.chapter.content))
        last = AiCallLog.objects.order_by("-pk").first()
        self.assertEqual((last.status, last.error_type), (AiCallLog.Status.FAILED, "RepetitionLoop"))
        self.assertEqual(
            sum(AiCallLog.objects.values_list("charged_credits", flat=True)),
            self.model.cost_for_chars(count_chars(self.chapter.content)),
        )

    def test_a_clean_run_sends_no_content_in_the_done_event(self):
        events, _ = self.generate(prose(1000), prose(800, who="周遠"))
        self.assertNotIn("content", events[-1])

    def test_character_notes_see_the_final_text(self):
        Character.objects.create(book=self.book, name="林夏", role=Character.Role.LEAD)
        first, more = prose(1000), prose(800, who="周遠")
        with patch("books.services.stream_chat", side_effect=self.scripted(first, more)), patch(
            "books.services.complete_chat", return_value='{"updates": []}',
        ) as notes:
            events = self.events(self.response())
        self.assertTrue(events[-1]["done"])
        notes.assert_called_once()
        sent = json.dumps(notes.call_args, default=str, ensure_ascii=False)
        self.assertIn(more[-30:], sent)

    def test_the_generation_slot_is_held_through_the_continuation(self):
        from core import concurrency

        slots = concurrency.GenerationSlots(global_limit=5, per_user_limit=1)
        seen = []
        script = self.scripted(prose(1000), prose(800, who="周遠"))

        def stream(*args, **kwargs):
            seen.append(slots.active(self.user.pk))
            yield from script(*args, **kwargs)

        with patch.object(concurrency, "slots", slots), patch("books.services.stream_chat", side_effect=stream):
            response = self.response()
            list(response.streaming_content)
            response.close()
        self.assertEqual(seen, [1, 1])
        self.assertEqual(slots.active(), 0)
