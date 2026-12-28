"""
Offline tests for the anonymous-chat agent.

Telegram and GLM are replaced by fakes, so these run without network access:

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_module  # noqa: E402
import chatrules as rules  # noqa: E402
from agent import Agent  # noqa: E402
from ai import DONE, GLMClient  # noqa: E402
from config import Config  # noqa: E402
from memory import Memory  # noqa: E402

# No artificial typing delay in tests.
agent_module.TYPING_BASE = 0
agent_module.TYPING_PER_CHAR = 0
agent_module.TYPING_JITTER = (0, 0)

SEARCHING = "Ищем собеседника с общими интересами:\nИгры"
CONNECTED = "*Общие интересы:* Игры\n\n/next — *искать нового собеседника*\n/stop — *закончить диалог*"
ENDED = "*Собеседник закончил с вами связь 😞*\n*Напишите /search чтобы найти следующего*"
GREETING = "🚀 Начать диалог"


def make_memory() -> Memory:
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.remove(path)
    return Memory(path, history_limit=30)


def make_cfg(**overrides) -> Config:
    base = dict(
        telegram_mode="user",
        target_bot_username="anonrubot",
        auto_reply=False,
        manual_approval=False,
        max_autonomous_replies=8,
        history_limit=30,
        chat_reply_max_chars=160,
        telegram_send_interval_seconds=0,
        goal="Общайся по-человечески.",
    )
    base.update(overrides)
    return Config(**base)


class FakeAI:
    """Synchronous like the real GLMClient; returns scripted replies."""

    def __init__(self, replies=()):
        self.replies = list(replies)
        self.calls = 0

    def chat_reply(self, *, history, goal, interests, max_chars, target):
        self.calls += 1
        if self.replies:
            return self.replies.pop(0)
        return DONE


class FakeClient:
    def __init__(self):
        self.handlers = []

    def add_event_handler(self, callback, event):
        self.handlers.append(callback)

    def remove_event_handler(self, callback, event=None):
        self.handlers = [h for h in self.handlers if h is not callback]

    @asynccontextmanager
    async def action(self, entity, what):
        yield


class FakeBot:
    TARGET_ID = 999
    OWN_ID = 111

    def __init__(self):
        self.me = SimpleNamespace(id=self.OWN_ID, first_name="Me", last_name="", username="me", phone="")
        self.target_id = self.TARGET_ID
        self.client = FakeClient()
        self.sent = []  # texts sent to the target bot
        self.notes = []  # texts sent to Saved Messages

    async def resolve_target(self):
        return "target-entity"

    async def load_me(self):
        return self.me

    def forget_target(self):
        pass

    def is_target_sender(self, sender_id):
        return sender_id == self.TARGET_ID

    async def send_to(self, text):
        self.sent.append(text)

    async def send_to_me(self, text):
        self.notes.append(text)
        return SimpleNamespace(id=len(self.notes))


def bot_event(text, *, buttons=False, sender=FakeBot.TARGET_ID, chat=None, out=False):
    """Build an event like Telethon's NewMessage for a message from the target bot."""
    msg = SimpleNamespace(message=text, reply_markup=object() if buttons else None)
    return SimpleNamespace(
        message=msg,
        chat_id=chat if chat is not None else sender,
        sender_id=sender,
        out=out,
    )


async def until(predicate, timeout=3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


class AgentTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.emitted = []
        self.memory = make_memory()

    def build(self, replies=(), **cfg):
        # Tests that need "wait for the user" pass auto_reply=False explicitly.
        cfg.setdefault("auto_reply", True)
        self.bot = FakeBot()
        self.ai = FakeAI(replies)
        self.cfg = make_cfg(**cfg)
        self.agent = Agent(self.cfg, self.bot, self.ai, self.memory, self.emit)
        self.agent.me_id = FakeBot.OWN_ID  # set by start() in the real flow
        return self.agent

    def activate(self):
        """Same effect as start() for the turn machinery, without the /search send."""
        self.agent.active = True
        self.agent._worker = asyncio.create_task(self.agent._turn_worker())

    def emit(self, kind, **data):
        self.emitted.append((kind, data))

    async def send_bot(self, text, **kw):
        await self.agent._on_new_message(bot_event(text, **kw))

    async def send_control(self, text):
        await self.agent._on_new_message(bot_event(text, sender=FakeBot.OWN_ID, chat=FakeBot.OWN_ID))

    async def connect_partner(self):
        await self.send_bot(SEARCHING, buttons=False)
        await self.send_bot(CONNECTED, buttons=True)


class ChatRulesTest(unittest.TestCase):
    def test_service_messages_are_recognised(self):
        self.assertTrue(rules.is_service("Напишите /search чтобы искать собеседника"))
        self.assertTrue(rules.is_service(ENDED))
        self.assertTrue(rules.is_service(CONNECTED))
        self.assertTrue(rules.is_service(GREETING))
        self.assertTrue(rules.is_service("Хотите больше собеседников?\nИщите их во втором Анонимном чате"))
        self.assertTrue(rules.is_service("просто текст", has_buttons=True))

    def test_partner_messages_are_not_service(self):
        for text in ("привет", "как дела?", "мд?", "в какие игры играешь?", "ок, давай"):
            self.assertFalse(rules.is_service(text), text)

    def test_state_events(self):
        self.assertEqual(rules.detect_event(ENDED), "ended")
        self.assertEqual(rules.detect_event(SEARCHING), "searching")
        self.assertEqual(rules.detect_event(CONNECTED), "connected")
        self.assertIsNone(rules.detect_event("Напишите /search"))

    def test_interests_parsed(self):
        self.assertEqual(rules.parse_interests(CONNECTED), "Игры")
        self.assertIsNone(rules.parse_interests("привет"))

    def test_gender_question_answers_d(self):
        for text in ("мд?", "м д?", "М/Д", "это мальчик или девушка", "Мальчик или девушка?"):
            self.assertEqual(rules.quick_reply(text), "д", text)
        self.assertIsNone(rules.quick_reply("я мальчик, а ты кто?"))
        self.assertIsNone(rules.quick_reply("привет"))

    def test_clamp_keeps_replies_short(self):
        long = "слово " * 80
        out = rules.clamp_reply(long, 40)
        self.assertLessEqual(len(out), 40)
        self.assertFalse(out.endswith(" "))
        self.assertEqual(rules.clamp_reply("Ответ: привет\n\n\nкак дела\nещё строка", 160), "привет\nкак дела")
        self.assertEqual(rules.clamp_reply('"привет"', 160), "привет")


class GLMClientTest(unittest.TestCase):
    def make(self, text):
        client = GLMClient("test-key", "https://openrouter.ai/api/v1", "z-ai/glm-5.3")
        self.captured = {}

        def fake_complete(messages, max_tokens):
            self.captured["messages"] = messages
            self.captured["max_tokens"] = max_tokens
            return text

        client._complete = fake_complete
        return client

    def ask(self, client):
        return client.chat_reply(
            history=[("partner", "привет"), ("me", "привет!")],
            goal="знакомься",
            interests="Игры",
            max_chars=120,
            target="anonrubot",
        )

    def test_empty_reply_retries_with_bigger_budget(self):
        client = GLMClient("test-key", "https://openrouter.ai/api/v1", "z-ai/glm-5.3", max_response_tokens=500)
        calls = []

        class Msg:
            def __init__(self, content):
                self.content = content

        class Choice:
            def __init__(self, content):
                self.message = Msg(content)

        class Resp:
            def __init__(self, content):
                self.choices = [Choice(content)]

        replies = iter(["", "привет"])

        def create(**kwargs):
            calls.append(kwargs["max_tokens"])
            return Resp(next(replies))

        client.client = type("C", (), {"chat": type("Ch", (), {"completions": type("Co", (), {"create": staticmethod(create)})})})()
        out = client._complete([{"role": "user", "content": "hi"}], 500)
        self.assertEqual(out, "привет")
        self.assertEqual(calls, [500, 2048])

    def test_done_marker(self):
        self.assertEqual(self.ask(self.make("<<DONE>>")), DONE)
        self.assertEqual(self.ask(self.make("")), "")

    def test_reply_is_clamped_and_prompt_has_limits(self):
        client = self.make("ответ " * 60)
        reply = self.ask(client)
        self.assertLessEqual(len(reply), 120)
        system = self.captured["messages"][0]["content"]
        self.assertIn("Не больше 120 символов", system)
        self.assertIn("Игры", system)
        roles = [m["role"] for m in self.captured["messages"][1:]]
        self.assertEqual(roles, ["user", "assistant", "user"])
        self.assertEqual(self.captured["max_tokens"], 500)


class AgentFlowTest(AgentTestBase):
    async def test_service_text_is_ignored_and_not_stored(self):
        self.build()
        await self.send_bot("Напишите /search чтобы искать собеседника")
        await self.send_bot("Хотите больше собеседников? Ищите их во втором Анонимном чате")
        self.assertEqual(self.memory.rows(self.agent.session), [])
        self.assertEqual(self.agent.chat_state, "idle")
        self.assertEqual(self.ai.calls, 0)

    async def test_start_sends_search_and_connects(self):
        self.build()
        await self.agent.start()
        self.assertEqual(self.bot.sent, ["/search"])
        self.assertEqual(self.agent.chat_state, "searching")
        await self.connect_partner()
        self.assertEqual(self.agent.chat_state, "connected")
        self.assertEqual(self.agent.interests, "Игры")
        self.assertEqual(self.agent.conv_count, 1)
        await self.agent.stop()
        self.assertFalse(self.agent.active)
        self.assertEqual(self.bot.client.handlers, [])

    async def test_manual_approval_with_replacement(self):
        self.build(replies=["привет, я Аня"], manual_approval=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        await until(lambda: self.agent.approval_pending)
        self.assertEqual(self.agent.pending_text, "привет, я Аня")
        self.assertEqual(self.bot.sent, [])
        self.agent.resolve_approval("approve", "привет! я Аня")
        await until(lambda: self.bot.sent)
        self.assertEqual(self.bot.sent, ["привет! я Аня"])
        rows = self.memory.rows(self.agent.session)
        self.assertEqual([r["role"] for r in rows], ["partner", "me"])
        self.assertEqual(self.agent.my_replies, 1)

    async def test_manual_approval_cancel_sends_nothing(self):
        self.build(replies=["привет"], manual_approval=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        await until(lambda: self.agent.approval_pending)
        self.agent.resolve_approval("cancel")
        await asyncio.sleep(0.05)
        self.assertEqual(self.bot.sent, [])
        self.assertEqual(self.agent.my_replies, 0)

    async def test_gender_question_is_answered_without_glm(self):
        self.build(replies=["не должно использоваться"], manual_approval=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("мд?")
        await until(lambda: self.agent.approval_pending)
        self.assertEqual(self.agent.pending_text, "д")
        self.assertEqual(self.ai.calls, 0)
        self.agent.resolve_approval("approve")
        await until(lambda: self.bot.sent)
        self.assertEqual(self.bot.sent, ["д"])

    async def test_auto_reply_respects_limit(self):
        self.build(replies=["один", "два", "три"], auto_reply=True, max_autonomous_replies=2)
        self.activate()
        await self.connect_partner()
        for text in ("а", "б", "в"):
            await self.send_bot(text)
            await asyncio.sleep(0.05)
        await until(lambda: len(self.bot.sent) == 2)
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.sent, ["один", "два"])
        self.assertEqual(self.agent.my_replies, 2)
        self.assertTrue(any("Лимит ответов" in n for n in self.bot.notes))

    async def test_auto_reply_off_waits_for_request(self):
        self.build(replies=["привет!"], auto_reply=False)
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.sent, [])
        self.agent.request_reply()
        await until(lambda: self.bot.sent)
        self.assertEqual(self.bot.sent, ["привет!"])

    async def test_done_marker_means_no_message(self):
        self.build(replies=[DONE], auto_reply=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("пока")
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.sent, [])

    async def test_partner_leaving_cancels_pending_reply(self):
        self.build(replies=["привет"], manual_approval=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        await until(lambda: self.agent.approval_pending)
        await self.send_bot(ENDED, buttons=True)
        await asyncio.sleep(0.05)
        self.assertEqual(self.agent.chat_state, "ended")
        self.assertFalse(self.agent.approval_pending)
        self.assertEqual(self.bot.sent, [])
        self.assertTrue(any("Собеседник ушёл" in n for n in self.bot.notes))

    async def test_new_partner_message_supersedes_proposal(self):
        self.build(replies=["старый ответ", "новый ответ"], manual_approval=True)
        self.activate()
        await self.connect_partner()
        await self.send_bot("первое")
        await until(lambda: self.agent.approval_pending)
        await self.send_bot("второе")
        await until(lambda: self.agent.approval_pending and self.agent.pending_text == "новый ответ")
        self.agent.resolve_approval("approve")
        await until(lambda: self.bot.sent)
        self.assertEqual(self.bot.sent, ["новый ответ"])

    async def test_conversations_have_separate_memory(self):
        self.build()
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        first = self.agent.session
        await self.send_bot(ENDED, buttons=True)
        await self.send_bot(SEARCHING)
        await self.send_bot(CONNECTED, buttons=True)
        self.assertNotEqual(self.agent.session, first)
        self.assertEqual(self.memory.rows(self.agent.session), [])
        self.assertEqual(len(self.memory.rows(first)), 1)

    async def test_manual_send_is_not_counted(self):
        self.build()
        self.activate()
        await self.connect_partner()
        await self.agent.send_manual("сам написал")
        self.assertEqual(self.bot.sent, ["сам написал"])
        self.assertEqual(self.agent.my_replies, 0)

    async def test_saved_messages_control(self):
        self.build(manual_approval=True, replies=["ок"])
        await self.agent._on_new_message(bot_event("/help", sender=FakeBot.OWN_ID, chat=FakeBot.OWN_ID))
        self.assertTrue(any("Команды" in n for n in self.bot.notes))
        self.activate()
        await self.connect_partner()
        await self.send_bot("привет")
        await until(lambda: self.agent.approval_pending)
        await self.send_control("go")
        await until(lambda: self.bot.sent)
        self.assertEqual(self.bot.sent, ["ок"])

    async def test_echo_of_own_notification_is_ignored(self):
        self.build()
        await self.agent._notify("тестовое уведомление")
        await self.agent._on_new_message(
            bot_event("тестовое уведомление", sender=FakeBot.OWN_ID, chat=FakeBot.OWN_ID)
        )
        self.assertEqual(self.agent._echo, [])
        self.assertEqual(self.bot.sent, [])


if __name__ == "__main__":
    unittest.main()
