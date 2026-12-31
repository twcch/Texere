"""依「對話節拍」分段生成：節拍解析、分組與字數、觸發條件，以及分段串流的計費、記錄與失敗處置。"""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase

from accounts.models import User
from audit.models import ActivityLog, AiCallLog
from books import services
from books.api import generations
from books.application.generation.writing import CONTINUATION_MAX_ROUNDS
from books.llm.beats import (
    BEAT_SEGMENT_MIN_BEATS,
    BEAT_SEGMENT_MIN_TARGET_CHARS,
    BeatSegment,
    beat_segment_plan,
    chapter_beats,
    parse_beats,
    segment_instruction,
    segment_plan,
)
from books.models import Book, Chapter, ChapterPromptDetail, Character, LlmModel
from books.test_generation_continuation import chunks, prose
from books.utils import count_chars
from core.models import SiteConfiguration
from core.testing import keep_database_connection

# 真實樣本：書 160 章 401（《家族奴隸 2》第一章）的「對話節拍」，2026-12-02 自開發資料庫唯讀複製。
REAL_BEATS = (
    "1. 父親在餐桌就座，短句叫「母豬雯」過來跪好，吩咐邊吃邊含，要她先自報身分再張嘴。\n"
    "2. 我應聲，改口「母豬雯在」，鑽進桌下跪穩，含住時喉間只能擠出破碎的「……是、是爸的……」；"
    "桌布垂著，只能聽見他刀叉聲與自己的水聲。\n"
    "3. 他邊吃邊用平穩語氣規定深度與節奏，問濕了沒、準不準發出聲音；我被頂到只能點頭或含糊應「濕了……不敢出聲」。\n"
    "4. 早餐見底，他尚未射精，忽然抽離，椅子後移，命令「出來。趴地板，屁股掘起來——要幹妳了」。\n"
    "5. 我腿軟爬出，立刻照做塌腰翹臀，回「……母豬趴好了」，心裡又羞又怕被看光的姿勢。\n"
    "6. 他握住腰無套整根沒入，邊頂邊比較「二十五公分還記得就夾緊」，要我邊被幹邊報備「誰的母狗、夾得夠不夠」。\n"
    "7. 我碎句求饒又自我貶低：「爸的……母豬雯的……比較乖、比較濕……」身體卻誠實發燙發軟。\n"
    "8. 他低吼著中出，精液灌入後抽離，腳尖點地示意「轉過來，吸乾淨，一滴都不准剩」。\n"
    "9. 我跪爬回他腿間舔淨柱身與餘精，抬頭應「吸完了……」；他只丟下一句「母豬記得吃藥」，"
    "穿戴整齊直接出門，留我跪在地板上收尾。"
)


def prototype_instruction(a, b, chars, last, first):
    """原型 scratch/texere_dialogue/test_round6_beats.py 的指令（已用真的 Grok 驗證），措辭以它為準。"""
    head = "先只寫" if first else "接著上文最後一句直接寫下去，不重複已寫的內容、不重新開頭，這一輪只寫"
    stop = "寫到本章結束點為止" if last else f"寫到第 {b} 拍結束就停，不要寫第 {b + 1} 拍以後的內容，也不要收尾"
    return (f"{head}「對話節拍」第 {a} 到第 {b} 拍，約 {chars} 字：每一拍都依順序逐步演出、寫足台詞與身體描寫，"
            f"不用摘要句帶過；{stop}。只輸出正文。")


def detail(label, value):
    return SimpleNamespace(label=label, value=value)


class BeatParsingTests(SimpleTestCase):
    def test_the_real_sample_has_nine_beats(self):
        beats = parse_beats(REAL_BEATS)
        self.assertEqual(len(beats), 9)
        self.assertTrue(beats[0].startswith("1. 父親在餐桌就座"))
        self.assertTrue(beats[3].startswith("4. 早餐見底"))
        self.assertTrue(beats[8].endswith("留我跪在地板上收尾。"))

    def test_number_formats(self):
        text = "1. 甲\n2、乙\n  3．丙\n4) 丁\n5）戊\n\t６．己\n10、庚"
        self.assertEqual(parse_beats(text), ["1. 甲", "2、乙", "3．丙", "4) 丁", "5）戊", "６．己", "10、庚"])

    def test_continuation_lines_belong_to_the_previous_beat(self):
        text = "以下是節拍：\n1. 他開門。\n   她沒抬頭。\n\n2. 她說話。\n補一句。"
        self.assertEqual(parse_beats(text), ["1. 他開門。\n她沒抬頭。", "2. 她說話。\n補一句。"])

    def test_a_number_followed_by_a_digit_is_not_a_beat(self):
        self.assertEqual(parse_beats("1. 甲\n1.5 倍的力道\n2. 乙"), ["1. 甲\n1.5 倍的力道", "2. 乙"])

    def test_text_without_numbers_has_no_beats(self):
        self.assertEqual(parse_beats("他開門，她說話，然後兩人吵起來。"), [])
        self.assertEqual(parse_beats(""), [])

    def test_only_fields_whose_label_mentions_beats_count(self):
        self.assertEqual(chapter_beats([detail("章節目標", "1. 甲\n2. 乙\n3. 丙\n4. 丁")]), ("", []))
        self.assertEqual(chapter_beats([]), ("", []))
        label, beats = chapter_beats([
            detail("場景", "1. 不是節拍"),
            detail("動作節拍", "沒有編號"),
            detail(" 對話節拍 ", REAL_BEATS),
        ])
        self.assertEqual((label, len(beats)), ("對話節拍", 9))


class SegmentPlanTests(SimpleTestCase):
    def test_nine_beats_for_8005_chars_are_three_by_three(self):
        self.assertEqual(segment_plan(9, 8005), [
            BeatSegment(1, 3, 2700), BeatSegment(4, 6, 2700), BeatSegment(7, 9, 2700),
        ])

    def test_extra_beats_go_to_the_front_groups(self):
        self.assertEqual(segment_plan(7, 9000), [
            BeatSegment(1, 3, 3900), BeatSegment(4, 5, 2600), BeatSegment(6, 7, 2600),
        ])
        self.assertEqual(segment_plan(5, 5001), [BeatSegment(1, 3, 3000), BeatSegment(4, 5, 2000)])

    def test_each_segment_has_at_least_two_beats(self):
        self.assertEqual(segment_plan(4, 8005), [BeatSegment(1, 2, 4000), BeatSegment(3, 4, 4000)])
        self.assertEqual(len(segment_plan(5, 12000)), 2)

    def test_segment_count_is_clamped(self):
        self.assertEqual(len(segment_plan(20, 5001)), 2)       # 1.67 → 2
        self.assertEqual(len(segment_plan(20, 7500)), 3)       # 2.5 四捨五入 → 3
        self.assertEqual(len(segment_plan(20, 7400)), 2)
        self.assertEqual(len(segment_plan(20, 30000)), 4)      # 10 → 最多 4 段
        self.assertEqual(segment_plan(20, 15000), [
            BeatSegment(1, 5, 3800), BeatSegment(6, 10, 3800), BeatSegment(11, 15, 3800), BeatSegment(16, 20, 3800),
        ])

    def test_trigger_conditions(self):
        four = [detail("對話節拍", "1. 甲\n2. 乙\n3. 丙\n4. 丁")]
        three = [detail("對話節拍", "1. 甲\n2. 乙\n3. 丙")]
        self.assertEqual((BEAT_SEGMENT_MIN_BEATS, BEAT_SEGMENT_MIN_TARGET_CHARS), (4, 5000))
        self.assertEqual(beat_segment_plan(four, "rewrite", 5001), ("對話節拍", segment_plan(4, 5001)))
        self.assertIsNone(beat_segment_plan(three, "rewrite", 8005))
        self.assertIsNone(beat_segment_plan(four, "rewrite", 5000))
        self.assertIsNone(beat_segment_plan(four, "expand", 8005))
        self.assertIsNone(beat_segment_plan([detail("寫作要點", REAL_BEATS)], "rewrite", 8005))

    def test_instructions_match_the_verified_prototype(self):
        plan = segment_plan(9, 8005)
        for index, segment in enumerate(plan):
            first, last = index == 0, index == len(plan) - 1
            self.assertEqual(
                segment_instruction("對話節拍", segment, first=first, last=last),
                prototype_instruction(segment.start, segment.end, segment.chars, last, first),
            )
        self.assertIn("寫到第 3 拍結束就停，不要寫第 4 拍以後的內容，也不要收尾", segment_instruction(
            "對話節拍", plan[0], first=True, last=False,
        ))


class BeatSegmentedGenerationTests(TestCase):
    TARGET = 8005   # 費率 10/千字 → 正文預扣 81；9 拍分 3 段（1–3、4–6、7–9），每段約 2,700 字

    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = True
        config.default_chapter_chars = self.TARGET
        config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="beats-author", credits=1000)
        self.model = LlmModel.objects.create(name="節拍模型", vendor="Test", openrouter_id="test/beats", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="節拍測試", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="早餐")
        self.beats = ChapterPromptDetail.objects.create(chapter=self.chapter, label="對話節拍", value=REAL_BEATS)
        self.estimate = self.model.estimate_cost(self.TARGET)
        self.calls = []

    def scripted(self, *responses):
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
        return events, "".join(event.get("delta", "") for event in events)

    def parts(self, chars=800):
        return [prose(chars), prose(chars, who="周遠"), prose(chars, who="阿青")]

    def completed(self):
        return ActivityLog.objects.get(action="ai.chapter_generation_completed").details

    def test_message_shapes(self):
        base = services.generation_messages(self.book, self.chapter, self.TARGET)
        parts = self.parts()
        self.generate(*parts)
        self.assertEqual(len(self.calls), 3)
        first, second, third = self.calls
        self.assertEqual(first[0], base[0])
        self.assertEqual(first[1], {
            "role": "user", "content": base[1]["content"] + "\n\n" + prototype_instruction(1, 3, 2700, False, True),
        })
        self.assertEqual(len(first), 2)
        self.assertEqual(second, [
            *base,
            {"role": "assistant", "content": parts[0]},
            {"role": "user", "content": prototype_instruction(4, 6, 2700, False, False)},
        ])
        self.assertEqual(third[: len(base)], base)
        self.assertEqual(third[-2], {"role": "assistant", "content": parts[0] + "\n\n" + parts[1]})
        self.assertEqual(third[-1]["content"], prototype_instruction(7, 9, 2700, True, False))
        # 節拍內容只經由本章提示送出一次，指令不重複貼。
        self.assertEqual(first[1]["content"].count("父親在餐桌就座"), 1)

    def test_segments_stream_seamlessly_into_one_chapter(self):
        parts = self.parts()
        events, streamed = self.generate(*parts)
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(sum(1 for event in events if event.get("done")), 1)
        self.assertNotIn("content", done)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "\n\n".join(parts))
        self.assertEqual(streamed, self.chapter.content)
        self.assertEqual((self.chapter.status, done["words"]), (Chapter.Status.DONE, count_chars("".join(parts))))

    def test_no_auto_continuation_when_segmented(self):
        self.assertGreater(CONTINUATION_MAX_ROUNDS, 0)
        parts = self.parts(300)   # 900 字遠低於續寫門檻，照樣不續寫
        events, streamed = self.generate(*parts, prose(500, who="老陳"))
        self.assertEqual(len(self.calls), 3)
        self.assertNotIn("老陳", streamed)
        self.assertNotIn("本章已完", json.dumps(self.calls, ensure_ascii=False))
        details = self.completed()
        self.assertEqual((details["continuation_rounds"], details["beat_segments"], details["beat_segments_run"]), (0, 3, 3))
        self.assertIsNone(details["beat_segment_issue"])

    def test_a_short_segment_still_moves_on(self):
        first, little, last = prose(800), prose(60, who="周遠"), prose(800, who="阿青")
        events, _ = self.generate(first, little, last)
        self.assertEqual(len(self.calls), 3)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "\n\n".join([first, little, last]))

    def test_every_segment_has_its_own_ai_record(self):
        parts = self.parts()
        events, _ = self.generate(*parts)
        logs = list(AiCallLog.objects.order_by("pk"))
        self.assertEqual(len(logs), 3)
        self.assertEqual({log.purpose for log in logs}, {AiCallLog.Purpose.CHAPTER_GENERATION})
        self.assertEqual({log.status for log in logs}, {AiCallLog.Status.SUCCEEDED})
        self.assertIn("分段 1/3，第 1–3 拍", logs[0].target_repr)
        self.assertIn("分段 2/3，第 4–6 拍", logs[1].target_repr)
        self.assertIn("分段 3/3，第 7–9 拍", logs[2].target_repr)
        self.assertNotIn("續寫", "".join(log.target_repr for log in logs))
        meta = [log.response_meta for log in logs]
        self.assertEqual([m["beat_segment"] for m in meta], [1, 2, 3])
        self.assertEqual([(m["beat_start"], m["beat_end"]) for m in meta], [(1, 3), (4, 6), (7, 9)])
        self.assertEqual({m["beat_segments"] for m in meta}, {3})
        self.assertEqual([log.response_text for log in logs], parts)
        self.assertEqual(logs[1].request_messages[-2]["role"], "assistant")
        self.assertEqual(sum(log.charged_credits for log in logs), events[-1]["chapter_cost"])
        self.assertEqual(meta[-1]["result_chars"], events[-1]["words"])

    def test_billing_counts_every_segment(self):
        parts = self.parts(1000)
        events, _ = self.generate(*parts)
        cost = self.model.cost_for_chars(count_chars("".join(parts)))
        self.assertLess(cost, self.estimate)
        self.assertGreater(cost, self.model.cost_for_chars(count_chars(parts[0] + parts[1])))
        self.assertEqual((events[-1]["cost"], events[-1]["chapter_cost"]), (cost, cost))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost])

    def test_billing_never_exceeds_the_reservation(self):
        parts = self.parts(3500)
        self.assertGreater(self.model.cost_for_chars(count_chars("".join(parts))), self.estimate)
        events, _ = self.generate(*parts)
        self.assertEqual(events[-1]["chapter_cost"], self.estimate)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - self.estimate)
        self.assertEqual(sum(AiCallLog.objects.values_list("charged_credits", flat=True)), self.estimate)

    def test_user_stop_during_a_later_segment_bills_what_was_delivered(self):
        first, more = prose(1000), chunks(prose(800, who="周遠"))
        with patch("books.services.stream_chat", side_effect=self.scripted(first, more, prose(800, who="阿青"))):
            response = self.response()
            stream = iter(response.streaming_content)
            delivered = ""
            while "周遠" not in delivered:
                delivered += json.loads(next(stream).decode().removeprefix("data: ")).get("delta", "")
            response.close()
        self.assertEqual(len(self.calls), 2)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DRAFT, delivered.strip()))
        cost = min(self.model.cost_for_chars(count_chars(delivered)), self.estimate)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        first_log, second_log = AiCallLog.objects.order_by("pk")
        self.assertEqual((first_log.status, second_log.status), (AiCallLog.Status.SUCCEEDED, AiCallLog.Status.DISCONNECTED))
        self.assertEqual(first_log.charged_credits + second_log.charged_credits, cost)

    def test_a_first_segment_failure_takes_the_old_failure_path(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="完成的舊稿。", word_count=6, status=Chapter.Status.DONE)
        events, _ = self.generate([prose(300), services.LlmError("模型中斷")], prose(800, who="周遠"))
        self.assertIn("error", events[-1])
        self.assertFalse(any(event.get("done") for event in events))
        self.assertEqual(len(self.calls), 1)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, "完成的舊稿。"))
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.FAILED)
        self.assertTrue(ActivityLog.objects.filter(action="ai.chapter_generation_failed").exists())

    def test_an_empty_first_segment_takes_the_old_empty_path(self):
        events, _ = self.generate("", prose(800, who="周遠"))
        self.assertIn("error", events[-1])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(AiCallLog.objects.get().error_type, "EmptyResponse")

    def test_a_loop_in_the_first_segment_takes_the_old_loop_path(self):
        events, _ = self.generate(["「不要。」"] + ["嗯啊"] * 5000, prose(800, who="周遠"))
        self.assertIn("error", events[-1])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(AiCallLog.objects.get().error_type, "RepetitionLoop")
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)

    def test_a_later_segment_failure_keeps_the_earlier_text(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="完成的舊稿。", word_count=6, status=Chapter.Status.DONE)
        first, partial = prose(1000), prose(100, who="周遠")
        events, streamed = self.generate(first, [partial, services.LlmError("模型中斷")], prose(800, who="阿青"))
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(len(self.calls), 2)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, streamed.strip()))
        self.assertTrue(self.chapter.content.startswith(first))
        self.assertEqual(done["content"], self.chapter.content)
        cost = self.model.cost_for_chars(count_chars(streamed))
        self.assertEqual(done["chapter_cost"], cost)
        first_log, second_log = AiCallLog.objects.order_by("pk")
        self.assertEqual((first_log.status, second_log.status), (AiCallLog.Status.SUCCEEDED, AiCallLog.Status.FAILED))
        self.assertEqual(first_log.charged_credits + second_log.charged_credits, cost)
        details = self.completed()
        self.assertEqual((details["beat_segments"], details["beat_segments_run"]), (3, 2))
        self.assertEqual(details["beat_segment_issue"], "llm_error")
        self.assertIsNone(details["continuation_issue"])

    def test_a_loop_in_a_later_segment_keeps_the_text_before_the_loop(self):
        first = prose(1000)
        events, _ = self.generate(first, ["「不要。」"] + ["嗯啊"] * 5000, prose(800, who="阿青"))
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(len(self.calls), 2)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertTrue(self.chapter.content.startswith(first + "\n\n「不要。」"))
        self.assertNotIn("嗯啊嗯啊", self.chapter.content)
        self.assertEqual((done["content"], done["words"]), (self.chapter.content, count_chars(self.chapter.content)))
        last = AiCallLog.objects.order_by("-pk").first()
        self.assertEqual((last.status, last.error_type), (AiCallLog.Status.FAILED, "RepetitionLoop"))
        self.assertIn("分段生成", last.error_message)
        self.assertEqual(
            sum(AiCallLog.objects.values_list("charged_credits", flat=True)),
            self.model.cost_for_chars(count_chars(self.chapter.content)),
        )
        self.assertEqual(self.completed()["beat_segment_issue"], "repetition_loop")

    def test_an_empty_segment_is_skipped(self):
        for empty in ("", ["\n", "\n  "]):
            with self.subTest(empty=empty):
                Chapter.objects.filter(pk=self.chapter.pk).update(content="", status=Chapter.Status.DRAFT)
                AiCallLog.objects.all().delete()
                self.calls = []
                first, last = prose(1000), prose(800, who="阿青")
                events, streamed = self.generate(first, empty, last)
                self.assertTrue(events[-1]["done"])
                self.assertEqual(len(self.calls), 3)
                self.assertEqual(self.calls[2][-2]["content"], first)
                self.chapter.refresh_from_db()
                self.assertEqual(self.chapter.content, first + "\n\n" + last)
                self.assertEqual(streamed, self.chapter.content)
                logs = list(AiCallLog.objects.order_by("pk"))
                self.assertTrue(logs[1].response_meta["empty_segment"])
                self.assertEqual(logs[1].charged_credits, 0)

    def test_character_notes_see_the_final_text(self):
        Character.objects.create(book=self.book, name="林夏", role=Character.Role.LEAD)
        parts = self.parts()
        with patch("books.services.stream_chat", side_effect=self.scripted(*parts)), patch(
            "books.services.complete_chat", return_value='{"updates": []}',
        ) as notes:
            events = self.events(self.response())
        self.assertTrue(events[-1]["done"])
        notes.assert_called_once()
        self.assertIn(parts[-1][-30:], json.dumps(notes.call_args, default=str, ensure_ascii=False))

    def test_the_generation_slot_is_held_through_every_segment(self):
        from core import concurrency

        slots = concurrency.GenerationSlots(global_limit=5, per_user_limit=1)
        seen = []
        script = self.scripted(*self.parts())

        def stream(*args, **kwargs):
            seen.append(slots.active(self.user.pk))
            yield from script(*args, **kwargs)

        with patch.object(concurrency, "slots", slots), patch("books.services.stream_chat", side_effect=stream):
            response = self.response()
            list(response.streaming_content)
            response.close()
        self.assertEqual(seen, [1, 1, 1])
        self.assertEqual(slots.active(), 0)

    def test_too_few_beats_fall_back_to_auto_continuation(self):
        self.beats.value = "1. 甲\n2. 乙\n3. 丙"
        self.beats.save()
        events, _ = self.generate(prose(1000), prose(800, who="周遠"))
        self.assertEqual(len(self.calls), 1 + CONTINUATION_MAX_ROUNDS)   # 1,800 字仍不到門檻，兩輪都續寫
        self.assertIn("本章已完", self.calls[1][-1]["content"])
        self.assertNotIn("「對話節拍」第 1 到", self.calls[0][-1]["content"])
        self.assertIn("自動續寫第 1 輪", AiCallLog.objects.order_by("pk")[1].target_repr)
        self.assertEqual(self.completed()["beat_segments"], 0)

    def test_a_small_target_falls_back_to_auto_continuation(self):
        config = SiteConfiguration.get()
        config.default_chapter_chars = BEAT_SEGMENT_MIN_TARGET_CHARS
        config.save()
        events, _ = self.generate(prose(1000), prose(800, who="周遠"))
        self.assertEqual(len(self.calls), 1 + CONTINUATION_MAX_ROUNDS)   # 1,800 字仍不到門檻，兩輪都續寫
        self.assertIn("本章已完", self.calls[1][-1]["content"])

    def test_expand_is_never_segmented(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原稿。", word_count=3, status=Chapter.Status.DONE)
        events, _ = self.generate(prose(300), prose(800, who="周遠"), body={"mode": "expand"})
        self.assertTrue(events[-1]["done"])
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("「對話節拍」第 1 到", self.calls[0][-1]["content"])
        log = AiCallLog.objects.get()
        self.assertEqual(log.purpose, AiCallLog.Purpose.CHAPTER_EXPANSION)
        self.assertNotIn("分段", log.target_repr)
