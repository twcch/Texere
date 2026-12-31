"""AI 對話：記憶邊界、帶作品討論、計費與權限。

最要緊的一條是「記憶不跨對話」——那是使用者對這個功能的心智模型，
壞掉的話會把 A 對話的內容洩到 B 對話去，所以正反兩面都測。

帶作品討論同樣有一條邊界：只帶得動自己的書，而且帶的一定是**當下**的設定。
"""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.models import Book, Chapter, Character, LlmModel, Prop
from core.models import SiteConfiguration

from .models import MAX_CONTEXT_MESSAGES, Conversation, Message


def fake_stream(*chunks):
    """替身：把 books.services.stream_chat 換成固定吐幾段文字。"""
    def _stream(model_id, messages, config, record=None):
        """收下這一次送出的 messages 存證，然後把預先排好的段落吐出去。"""
        _stream.calls.append(messages)
        for chunk in chunks:
            yield chunk
    _stream.calls = []
    return _stream


class ChatTestCase(TestCase):
    """所有對話測試的共同起點：功能開著、有一顆可用的模型、會員有 500 credits。"""

    def setUp(self):
        """把全站設定調成「對話可用」，並建一個有餘額的會員登入進去。"""
        cache.clear()
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.chat_enabled = True
        config.chat_estimate_chars = 1000
        config.save()
        cache.delete("core.site_configuration")

        self.model = LlmModel.objects.create(
            name="測試模型", vendor="test", openrouter_id="test/model",
            rate_per_kchars=10, is_active=True,
        )
        self.user = get_user_model().objects.create_user("member", "m@example.com", "pw", birth_date="1990-01-01")
        self.user.credits = 500
        self.user.save(update_fields=["credits"])
        self.client.force_login(self.user)

    # ── 工具 ──────────────────────────────────────────────────────────
    def new_conversation(self, **extra):
        """走真正的 API 開一則對話；extra 可帶 book_id 之類的額外欄位。"""
        payload = {"model_id": self.model.pk}
        payload.update(extra)
        response = self.client.post(
            reverse("api:conversations"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        return Conversation.objects.get(pk=response.json()["conversation"]["id"])

    def say(self, conversation, text, stream=None, **extra):
        """送出一句話並把串流跑完，回傳（回應, SSE 事件, 用到的替身）。"""
        stream = stream or fake_stream("好的", "，我懂了。")
        payload = {"text": text, "model_id": self.model.pk}
        payload.update(extra)
        with patch("chat.responding.llm.stream_chat", stream):
            response = self.client.post(
                reverse("api:conversation_messages", args=[conversation.pk]),
                data=json.dumps(payload),
                content_type="application/json",
            )
            events = self.sse_events(response)
        return response, events, stream

    def sent_system(self, stream):
        """替身收到的 system 訊息——作品設定就附在這裡面。"""
        return stream.calls[0][0]["content"]

    def sse_events(self, response):
        """把 SSE 回應解析成事件清單；失敗時回的是 JSON，這時給空清單。

        呼叫這個方法同時也把串流真的跑完——不跑完，替身就收不到訊息、
        伺服器端的結算也不會發生。
        """
        if response.get("Content-Type", "").startswith("application/json"):
            return []
        body = b"".join(response.streaming_content).decode("utf-8")
        return [
            json.loads(line[len("data:"):].strip())
            for line in body.splitlines()
            if line.startswith("data:")
        ]


class ConversationMemoryTests(ChatTestCase):
    """同一則對話一路記得，跨對話什麼都不記得。"""

    def test_history_of_the_same_conversation_is_sent_back(self):
        """同一則對話裡，先前說過的話要跟著這一次一起送出去。"""
        conversation = self.new_conversation()
        self.say(conversation, "我在寫一本武俠小說")
        _, _, stream = self.say(conversation, "主角該叫什麼")

        sent = stream.calls[0]
        contents = [m["content"] for m in sent]
        self.assertIn("我在寫一本武俠小說", contents)
        self.assertIn("主角該叫什麼", contents)
        self.assertEqual(sent[0]["role"], "system")

    def test_other_conversations_are_invisible(self):
        """記憶不跨對話：A 對話說過的話，絕不能出現在 B 對話送出的內容裡。"""
        first = self.new_conversation()
        self.say(first, "這是第一則對話的秘密")

        second = self.new_conversation()
        _, _, stream = self.say(second, "你記得什麼")

        sent = "".join(m["content"] for m in stream.calls[0])
        self.assertNotIn("這是第一則對話的秘密", sent)
        self.assertIn("你記得什麼", sent)

    def test_context_is_capped_and_keeps_the_newest(self):
        """歷史有上限，超過就丟最舊的——最近的來回永遠留得住。"""
        conversation = self.new_conversation()
        for index in range(MAX_CONTEXT_MESSAGES + 6):
            Message.objects.create(
                conversation=conversation, role=Message.Role.USER, content=f"第{index}句",
            )
        context = conversation.build_context()

        self.assertLessEqual(len(context), MAX_CONTEXT_MESSAGES)
        self.assertEqual(context[-1]["content"], f"第{MAX_CONTEXT_MESSAGES + 5}句")
        self.assertNotIn("第0句", [m["content"] for m in context])

    def test_first_message_becomes_the_title(self):
        """標題取自第一句話，不另外呼叫模型（那要多收一次錢）。"""
        conversation = self.new_conversation()
        self.say(conversation, "幫我想一個開場")
        conversation.refresh_from_db()

        self.assertEqual(conversation.title, "幫我想一個開場")


class ChatBillingTests(ChatTestCase):
    """計費：預扣、結算、退還，以及「收到幾個字就收幾個字的錢」。"""

    def test_reply_is_saved_and_charged(self):
        """正常回覆：內容存下來、依實際字數扣點，事件裡的餘額與資料庫一致。"""
        conversation = self.new_conversation()
        _, events, _ = self.say(conversation, "嗨")

        done = events[-1]
        self.assertTrue(done["done"])
        self.assertEqual(done["message"]["content"], "好的，我懂了。")
        self.user.refresh_from_db()
        self.assertEqual(done["balance"], self.user.credits)
        self.assertEqual(self.user.credits, 500 - done["cost"])
        self.assertEqual(
            Message.objects.get(conversation=conversation, role="assistant").charged_credits,
            done["cost"],
        )

    def test_charge_never_exceeds_the_reserved_estimate(self):
        """模型寫爆了也只收到預扣為止，餘額不會因為單次回覆被扣成負數。"""
        conversation = self.new_conversation()
        estimate = self.model.estimate_cost(1000)
        _, events, _ = self.say(conversation, "嗨", fake_stream("字" * 50_000))

        self.assertEqual(events[-1]["cost"], estimate)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500 - estimate)

    def test_empty_reply_costs_nothing_and_hands_the_question_back(self):
        """一個字都沒回：全額退還，並把問題還給輸入框。"""
        conversation = self.new_conversation()
        _, events, _ = self.say(conversation, "嗨", fake_stream())

        self.assertEqual(events[-1]["restore"], "嗨")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        # 沒有回覆就不該留下一句沒人回的話，否則下一輪的上下文跟著髒掉
        self.assertEqual(conversation.messages.count(), 0)

    def test_insufficient_credits_is_refused_before_calling_the_model(self):
        """餘額不足要在呼叫模型之前就擋下來，不能先花了站方的額度再說。"""
        self.user.credits = 0
        self.user.save(update_fields=["credits"])
        conversation = self.new_conversation()

        called = fake_stream("不該被呼叫")
        with patch("chat.responding.llm.stream_chat", called):
            response = self.client.post(
                reverse("api:conversation_messages", args=[conversation.pk]),
                data=json.dumps({"text": "嗨"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 402)
        self.assertEqual(response.json()["error"]["code"], "insufficient_credits")
        self.assertEqual(called.calls, [])
        self.assertEqual(conversation.messages.count(), 0)

    def test_a_failed_call_refunds_and_keeps_nothing(self):
        """供應商掛掉：全額退還、不留下半句話，問題還給輸入框。"""
        conversation = self.new_conversation()

        def boom(model_id, messages, config, record=None):
            """替身：一被呼叫就擲出 LlmError。"""
            raise __import__("books.services", fromlist=["LlmError"]).LlmError("供應商掛了")
            yield  # pragma: no cover

        with patch("chat.responding.llm.stream_chat", boom):
            response = self.client.post(
                reverse("api:conversation_messages", args=[conversation.pk]),
                data=json.dumps({"text": "嗨"}),
                content_type="application/json",
            )
            events = self.sse_events(response)

        self.assertIn("供應商掛了", events[-1]["error"])
        self.assertEqual(events[-1]["restore"], "嗨")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertEqual(conversation.messages.count(), 0)


class ChatAccessTests(ChatTestCase):
    """權限與併發：別人的對話碰不到，同一則對話同時只回一個請求。"""

    def test_another_members_conversation_is_not_found(self):
        """非本人的對話一律 404，連「存不存在」都不洩漏。"""
        stranger = get_user_model().objects.create_user("other", "o@example.com", "pw", birth_date="1990-01-01")
        theirs = Conversation.objects.create(owner=stranger)

        self.assertEqual(
            self.client.get(reverse("api:conversation", args=[theirs.pk])).status_code, 404
        )
        response = self.client.post(
            reverse("api:conversation_messages", args=[theirs.pk]),
            data=json.dumps({"text": "嗨"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

    def test_anonymous_visitors_are_sent_to_login(self):
        """沒登入就沒有對話可言，導去登入頁。"""
        self.client.logout()
        response = self.client.get(reverse("api:chat_session"))
        self.assertEqual(response.status_code, 302)

    def test_a_conversation_answers_one_request_at_a_time(self):
        """回覆權已被搶走時要回 409：連點兩次送出不會扣兩次點。"""
        conversation = self.new_conversation()
        Conversation.claim_response(conversation.pk)

        response = self.client.post(
            reverse("api:conversation_messages", args=[conversation.pk]),
            data=json.dumps({"text": "嗨"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "conversation_busy")

    def test_the_claim_is_released_after_a_reply(self):
        """回覆結束就要放掉回覆權，否則這則對話從此再也送不出話。"""
        conversation = self.new_conversation()
        self.say(conversation, "嗨")
        conversation.refresh_from_db()

        self.assertIsNone(conversation.responding_at)

    def test_turning_the_feature_off_closes_the_api(self):
        """後台關掉功能後，API 也要一起關——不能只是把按鈕藏起來。"""
        conversation = self.new_conversation()
        config = SiteConfiguration.get()
        config.chat_enabled = False
        config.save()
        cache.delete("core.site_configuration")

        response = self.client.post(
            reverse("api:conversation_messages", args=[conversation.pk]),
            data=json.dumps({"text": "嗨"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "chat_disabled")

    def test_deleting_a_conversation_takes_its_messages(self):
        """刪對話要連訊息一起帶走，不留孤兒資料。"""
        conversation = self.new_conversation()
        self.say(conversation, "嗨")

        self.client.delete(reverse("api:conversation", args=[conversation.pk]))

        self.assertFalse(Conversation.objects.filter(pk=conversation.pk).exists())
        self.assertEqual(Message.objects.filter(conversation_id=conversation.pk).count(), 0)


class BookInChatTests(ChatTestCase):
    """帶一本作品進對話：設定要真的送到模型，而且只帶得動自己的書。"""

    def setUp(self):
        """準備一本設定齊全的作品：全局設定、主角、物件與一章提示都有。"""
        super().setUp()
        self.book = Book.objects.create(
            owner=self.user, title="黑暗聖經", blurb="一部關於旅途的長篇。",
            global_prompt="全書以第一人稱敘事，語氣冷冽。",
        )
        self.character = Character.objects.create(
            book=self.book, role="lead", name="沈墨", summary="沉默寡言的旅人",
            profile="左手有一道舊疤。",
        )
        self.prop = Prop.objects.create(
            book=self.book, name="銅鑰匙", summary="開得了旅館所有房間",
        )
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="汽車旅館的激情",
            prompt="沈墨在雨夜投宿，遇見持有另一把鑰匙的人。",
        )

    def test_the_whole_book_setup_reaches_the_model(self):
        """書名、簡介、全局設定、角色、物件、章名與本章提示都要送到模型手上。"""
        conversation = self.new_conversation(book_id=self.book.pk)

        _, _, stream = self.say(conversation, "你覺得沈墨接下來會怎麼做？")

        system = self.sent_system(stream)
        self.assertIn("黑暗聖經", system)
        self.assertIn("一部關於旅途的長篇。", system)
        self.assertIn("全書以第一人稱敘事，語氣冷冽。", system)
        self.assertIn("沈墨", system)
        self.assertIn("左手有一道舊疤。", system)
        self.assertIn("銅鑰匙", system)
        self.assertIn("汽車旅館的激情", system)
        self.assertIn("沈墨在雨夜投宿", system)

    def test_no_book_means_no_book_context(self):
        """沒帶作品就真的什麼都不帶，不會偷偷附上最近那一本。"""
        conversation = self.new_conversation()

        _, _, stream = self.say(conversation, "隨便聊聊")

        self.assertNotIn("黑暗聖經", self.sent_system(stream))

    def test_the_setup_is_read_fresh_on_every_send(self):
        """工作台剛改完的設定，切回對話就算數——不是存下來的快照。"""
        conversation = self.new_conversation(book_id=self.book.pk)
        self.say(conversation, "先聊一句")

        self.character.name = "沈硯"
        self.character.save(update_fields=["name"])
        _, _, stream = self.say(conversation, "再聊一句")

        self.assertIn("沈硯", self.sent_system(stream))

    def test_generated_chapter_text_is_not_sent(self):
        """只帶設定，不帶內文：一部長篇的內文塞不進上下文視窗。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(
            content="雨水順著霓虹燈管流下來。", status=Chapter.Status.DONE, word_count=12,
        )
        conversation = self.new_conversation(book_id=self.book.pk)

        _, _, stream = self.say(conversation, "這章寫得怎麼樣")

        self.assertNotIn("雨水順著霓虹燈管流下來。", self.sent_system(stream))

    def test_the_choice_sticks_to_the_conversation(self):
        """選過的書記在對話上，下次打開選單停在同一本。"""
        conversation = self.new_conversation(book_id=self.book.pk)
        self.say(conversation, "嗨")
        conversation.refresh_from_db()
        self.assertEqual(conversation.book_id, self.book.pk)

        data = self.client.get(
            reverse("api:conversation", args=[conversation.pk])
        ).json()
        self.assertEqual(data["conversation"]["book_id"], self.book.pk)
        self.assertEqual(data["conversation"]["book_title"], "黑暗聖經")

    def test_switching_books_mid_conversation_switches_the_context(self):
        """中途換書：新的那本要進來，舊的那本要完全退出。"""
        other = Book.objects.create(owner=self.user, title="另一本", blurb="完全不同的故事。")
        conversation = self.new_conversation(book_id=self.book.pk)
        self.say(conversation, "先聊這本")

        _, _, stream = self.say(conversation, "換一本聊", book_id=other.pk)

        system = self.sent_system(stream)
        self.assertIn("另一本", system)
        self.assertNotIn("左手有一道舊疤。", system)
        conversation.refresh_from_db()
        self.assertEqual(conversation.book_id, other.pk)

    def test_dropping_the_book_leaves_the_conversation_bare(self):
        """明確送 0 就是不帶作品，設定要從這一次起完全消失。"""
        conversation = self.new_conversation(book_id=self.book.pk)
        self.say(conversation, "先聊這本")

        _, _, stream = self.say(conversation, "先不聊書了", book_id=0)

        self.assertNotIn("黑暗聖經", self.sent_system(stream))
        conversation.refresh_from_db()
        self.assertIsNone(conversation.book_id)

    def test_not_sending_the_field_keeps_the_book(self):
        """舊版前端（或任何沒帶這個欄位的請求）不該把作品弄丟。"""
        conversation = self.new_conversation(book_id=self.book.pk)

        stream = fake_stream("好")
        with patch("chat.responding.llm.stream_chat", stream):
            response = self.client.post(
                reverse("api:conversation_messages", args=[conversation.pk]),
                data=json.dumps({"text": "只送文字"}),
                content_type="application/json",
            )
            self.sse_events(response)      # 串流要真的跑完，替身才收得到訊息
        self.assertIn("黑暗聖經", self.sent_system(stream))
        conversation.refresh_from_db()
        self.assertEqual(conversation.book_id, self.book.pk)

    def test_someone_elses_book_cannot_be_attached(self):
        """別人的書帶不動，而且要在呼叫模型之前就擋下來，一點都不能扣。"""
        stranger = get_user_model().objects.create_user("other", "o@example.com", "pw", birth_date="1990-01-01")
        secret = Book.objects.create(owner=stranger, title="別人的書", blurb="不該被看到。")
        conversation = self.new_conversation()

        response, _, stream = self.say(conversation, "偷看一下", book_id=secret.pk)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "book_not_found")
        self.assertEqual(stream.calls, [])          # 連模型都沒呼叫
        self.assertEqual(conversation.messages.count(), 0)

    def test_a_deleted_book_lets_the_conversation_live_on(self):
        """作品刪了，對話與往來留著，只是從此少了那本書的設定。"""
        conversation = self.new_conversation(book_id=self.book.pk)
        self.say(conversation, "聊過這本")

        self.book.delete()

        conversation.refresh_from_db()
        self.assertIsNone(conversation.book_id)
        self.assertEqual(conversation.messages.count(), 2)
        _, _, stream = self.say(conversation, "書刪了還聊得下去嗎")
        self.assertNotIn("黑暗聖經", self.sent_system(stream))

    def test_the_session_endpoint_lists_only_my_books(self):
        """作品選單只列自己的書，別人的書連書名都看不到。"""
        stranger = get_user_model().objects.create_user("other2", "o2@example.com", "pw", birth_date="1990-01-01")
        Book.objects.create(owner=stranger, title="別人的書")

        data = self.client.get(reverse("api:chat_session")).json()

        self.assertEqual([b["title"] for b in data["books"]], ["黑暗聖經"])


class ChatWidgetTests(ChatTestCase):
    """視窗本身：誰看得到那顆按鈕，以及打開時選單的預設狀態。"""

    def test_the_launcher_is_on_every_page_for_members(self):
        """登入的會員在任何一頁都叫得出對話視窗。"""
        response = self.client.get(reverse("books:home"))
        self.assertContains(response, "data-chat-launcher")
        self.assertContains(response, "chat.js")

    def test_visitors_who_are_not_logged_in_do_not_see_it(self):
        """沒登入的訪客連按鈕都不該看到。"""
        self.client.logout()
        response = self.client.get(reverse("books:home"))
        self.assertNotContains(response, "data-chat-launcher")

    def test_turning_the_feature_off_hides_it(self):
        """後台關掉功能，按鈕就整個不渲染。"""
        config = SiteConfiguration.get()
        config.chat_enabled = False
        config.save()
        cache.delete("core.site_configuration")

        response = self.client.get(reverse("books:home"))
        self.assertNotContains(response, "data-chat-launcher")

    def test_the_book_picker_starts_on_the_book_you_are_editing(self):
        """在自己作品的工作台打開視窗，作品選單預設就停在這一本。"""
        book = Book.objects.create(owner=self.user, title="正在寫的書")
        Chapter.objects.create(book=book, order=1, title="第一章")

        response = self.client.get(reverse("books:studio", args=[book.pk]), follow=True)

        self.assertContains(response, f'data-chat-book-hint="{book.pk}"')

    def test_the_picker_gives_no_hint_on_someone_elses_book(self):
        """讀別人的書時不給預設值——那本書本來就不該被帶進對話。"""
        stranger = get_user_model().objects.create_user("other3", "o3@example.com", "pw", birth_date="1990-01-01")
        book = Book.objects.create(owner=stranger, title="別人的書", is_public=True)
        Chapter.objects.create(
            book=book, order=1, title="第一章", content="有字", status=Chapter.Status.DONE,
        )

        response = self.client.get(reverse("books:reader", args=[book.pk]))

        self.assertContains(response, 'data-chat-book-hint=""')

    def test_the_session_endpoint_lists_active_models_only(self):
        """模型選單只列後台啟用的那幾顆，下架的不該還能選。"""
        LlmModel.objects.create(
            name="停用的", vendor="test", openrouter_id="test/off", is_active=False,
        )
        data = self.client.get(reverse("api:chat_session")).json()

        self.assertEqual([m["name"] for m in data["models"]], ["測試模型"])
        self.assertEqual(data["balance"], 500)
        self.assertTrue(data["enabled"])
