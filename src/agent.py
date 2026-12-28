"""
Agent for anonymous-chat bots (@anonrubot style), run from your own account.

Chat state machine, driven by the bot's service texts and partner messages:

    idle --/search--> searching --partner found--> connected
                                                       |
                       ended <--"собеседник закончил"--+
                         |
                         +--/search or /next--> searching ...

Service texts (menus, hints, ads, buttons) are ignored for replies. Partner
messages wake a single turn worker that writes the next message with GLM (or a
deterministic quick answer), waits for approval if MANUAL_APPROVAL is on,
types for a human-like delay, then sends. Everything is mirrored to the web UI
through ``emit``; key events also go to Saved Messages.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Callable, Optional

from telethon import events

import chatrules as rules
from ai import DONE, GLMClient
from config import Config
from memory import Memory
from userbot import UserBot

logger = logging.getLogger("tg_ai.agent")

CANCEL = object()  # sentinel: the pending proposal was dismissed

# "Typing" simulation before each message, in seconds.
TYPING_BASE = 1.2
TYPING_PER_CHAR = 0.05
TYPING_MAX = 6.0
TYPING_JITTER = (0.3, 1.5)
APPROVE_WORDS = {"go", "да", "ok", "okay", "yes", "y", "+", "отправь", "send", "👍", "✅"}
CANCEL_WORDS = {"stop", "no", "нет", "n", "cancel", "отмена", "❌"}

STATE_TITLES = {
    "idle": "ожидание",
    "searching": "поиск собеседника",
    "connected": "в чате",
    "ended": "собеседник ушёл",
}

HELP_TEXT = (
    "Команды (пиши сюда, в Избранное):\n"
    "/start — запустить агента\n"
    "/stop — остановить агента\n"
    "/search — найти собеседника (или /next, если уже в чате)\n"
    "/reply — ответить на последнее сообщение\n"
    "/reset — очистить историю текущего диалога\n"
    "/help — справка\n\n"
    "Пока висит предложение ответа: go — отправить, stop — отменить, "
    "или пришли свой текст."
)


class Agent:
    def __init__(
        self,
        cfg: Config,
        bot: UserBot,
        ai: GLMClient,
        memory: Memory,
        emit: Callable[..., None],
    ) -> None:
        self.cfg = cfg
        self.bot = bot
        self.ai = ai
        self.memory = memory
        self.emit = emit

        self.active = False
        self.chat_state = "idle"
        self.conv_no = 0  # id of the current conversation (used as memory session)
        self.conv_count = 0  # conversations seen since the agent was created
        self.my_replies = 0  # autonomous replies in the current conversation
        self.interests = ""
        self.busy = ""  # "" | "thinking" | "typing"
        self.started_at: Optional[float] = None
        self.me_id: Optional[int] = None

        self._manual_request = False
        self._turn_event = asyncio.Event()
        self._approval: Optional[asyncio.Future] = None
        self._pending_text = ""
        self._echo: list = []  # our own notifications, echoed back to Saved Messages
        self._handler = None
        self._worker: Optional[asyncio.Task] = None
        self._last_sent = 0.0

    # ---- derived state -----------------------------------------------------
    @property
    def session(self) -> str:
        return f"{self.cfg.target_bot_username}#{self.conv_no}"

    @property
    def approval_pending(self) -> bool:
        return self._approval is not None and not self._approval.done()

    @property
    def pending_text(self) -> str:
        return self._pending_text if self.approval_pending else ""

    # ---- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        await self.bot.resolve_target()
        if self.bot.me is None:
            await self.bot.load_me()
        self.me_id = self.bot.me.id
        if self._handler is None:
            self._handler = self._on_new_message
            self.bot.client.add_event_handler(self._handler, events.NewMessage())
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._turn_worker())
        self.active = True
        self.started_at = time.time()
        self._log(f"Агент запущен. Бот: @{self.cfg.target_bot_username}")
        if self.chat_state in ("idle", "ended"):
            await self.new_partner()

    async def stop(self) -> None:
        self.active = False
        self.started_at = None
        self._dismiss_approval("агент остановлен")
        if self._handler is not None:
            self.bot.client.remove_event_handler(self._handler)
            self._handler = None
        self._log("Агент остановлен.")

    # ---- incoming ----------------------------------------------------------
    async def _on_new_message(self, event) -> None:
        msg = event.message
        text = (msg.message or "").strip()
        if not text:
            return

        if event.chat_id == self.me_id:  # Saved Messages: control channel
            if text in self._echo:
                self._echo.remove(text)
                return
            await self._handle_control(text)
            return

        if not event.out and self.bot.is_target_sender(event.sender_id):
            await self._on_bot_message(text, has_buttons=bool(msg.reply_markup))

    async def _on_bot_message(self, text: str, has_buttons: bool) -> None:
        if rules.is_service(text, has_buttons):
            interests = rules.parse_interests(text)
            if interests:
                self.interests = interests
            event = rules.detect_event(text)
            if event:
                self._apply_event(event)
            else:
                logger.debug("Ignored service message: %s", text[:120])
            return

        # A real message from the partner.
        if self.chat_state != "connected":
            self._apply_event("connected")
        seq = self.memory.append(self.session, "partner", text)
        self.emit("chat", role="partner", text=text, seq=seq, conv=self.conv_no, ts=time.time())
        self._dismiss_approval("собеседник написал новое сообщение")
        if self.active:
            self._turn_event.set()

    def _apply_event(self, event: str) -> None:
        if event == "searching":
            self._dismiss_approval("идёт поиск")
            self._set_chat("searching")
            self.my_replies = 0
        elif event == "connected":
            if self.chat_state != "connected":
                self.conv_no = int(time.time() * 1000)
                self.conv_count += 1
                self.my_replies = 0
                self._set_chat("connected")
                if self.interests:
                    self._log(f"Собеседник найден. Общие интересы: {self.interests}")
                else:
                    self._log("Собеседник найден.")
        elif event == "ended":
            self._dismiss_approval("собеседник ушёл")
            self._manual_request = False
            if self.chat_state != "ended":
                self._set_chat("ended")
                self._log("Собеседник ушёл из чата.", "warn")
                if self.active:
                    self._spawn(self._notify("😞 Собеседник ушёл. /search — найти нового."))

    # ---- turn worker -------------------------------------------------------
    async def _turn_worker(self) -> None:
        while True:
            await self._turn_event.wait()
            self._turn_event.clear()
            try:
                await self._take_turn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Turn failed: %s", exc)
                self._log(f"Ошибка ответа: {exc}", "error")
            finally:
                self.busy = ""

    async def _take_turn(self) -> None:
        manual = self._manual_request
        self._manual_request = False
        if not self.active or self.chat_state != "connected":
            return
        if not self.cfg.auto_reply and not manual:
            return  # wait for an explicit "reply" from the user

        if self.my_replies >= self.cfg.max_autonomous_replies:
            msg = (
                f"Лимит ответов в этом диалоге ({self.cfg.max_autonomous_replies}) достигнут. "
                "Ответь вручную или начни новый диалог."
            )
            self._log(msg, "warn")
            await self._notify(f"⏸ {msg}")
            return

        text = rules.quick_reply(self._last_partner_text())
        if text is None:
            text = await self._generate()
        if not text:
            return

        if self.cfg.manual_approval:
            decision = await self._ask_approval(text)
            if decision is None:
                self._log("Ответ отменён.")
                return
            text = decision

        await self._deliver(text, humanize=True, counts=True)

    async def _generate(self) -> Optional[str]:
        self.busy = "thinking"
        history = [(r["role"], r["text"]) for r in self.memory.rows(self.session)]
        text = await asyncio.to_thread(
            self.ai.chat_reply,
            history=history,
            goal=self.cfg.goal,
            interests=self.interests,
            max_chars=self.cfg.chat_reply_max_chars,
            target=self.cfg.target_bot_username,
        )
        if text == DONE:
            self._log("GLM решил не отвечать (<<DONE>>).")
            return None
        if not text:
            self._log(
                "GLM вернул пустой ответ: часть токенов ушла на рассуждения. "
                "Увеличь MAX_RESPONSE_TOKENS в настройках.",
                "warn",
            )
            return None
        return text

    def _last_partner_text(self) -> str:
        for row in reversed(self.memory.rows(self.session)):
            if row["role"] == "partner":
                return row["text"]
        return ""

    # ---- approval ----------------------------------------------------------
    async def _ask_approval(self, text: str) -> Optional[str]:
        loop = asyncio.get_running_loop()
        self._approval = loop.create_future()
        self._pending_text = text
        self.emit("log", level="info", text="Жду подтверждения ответа.", ts=time.time())
        await self._notify(
            f"🤖 Предлагаю ответить:\n\n{text}\n\n"
            "go — отправить, stop — отменить, или пришли свой текст."
        )
        try:
            decision = await self._approval
        finally:
            self._approval = None
            self._pending_text = ""
        return None if decision is CANCEL else decision

    def resolve_approval(self, action: str, text: Optional[str] = None) -> None:
        if not self.approval_pending:
            raise RuntimeError("Сейчас нет ответа, который нужно подтвердить.")
        if action == "approve":
            replacement = (text or "").strip()
            self._approval.set_result(replacement or self._pending_text)
        else:
            self._approval.set_result(CANCEL)

    def _dismiss_approval(self, reason: str) -> None:
        if self.approval_pending:
            self._approval.set_result(CANCEL)
            self._log(f"Предложение отменено: {reason}.")

    # ---- sending -----------------------------------------------------------
    async def _deliver(self, text: str, *, humanize: bool, counts: bool) -> bool:
        if humanize:
            if self.chat_state != "connected":
                self._log("Собеседника уже нет. Сообщение не отправлено.", "warn")
                return False
            entity = await self.bot.resolve_target()
            delay = min(TYPING_MAX, TYPING_BASE + len(text) * TYPING_PER_CHAR)
            delay += random.uniform(*TYPING_JITTER)
            since_last = time.monotonic() - self._last_sent
            delay = max(delay, self.cfg.telegram_send_interval_seconds - since_last)
            self.busy = "typing"
            try:
                async with self.bot.client.action(entity, "typing"):
                    await asyncio.sleep(max(0.0, delay))
            finally:
                self.busy = ""
            if self.chat_state != "connected":
                self._log("Собеседник ушёл, пока я печатал. Сообщение не отправлено.", "warn")
                return False

        await self.bot.send_to(text)
        self._last_sent = time.monotonic()
        seq = self.memory.append(self.session, "me", text)
        if counts:
            self.my_replies += 1
        self.emit("chat", role="me", text=text, seq=seq, conv=self.conv_no, ts=time.time())
        return True

    async def new_partner(self) -> None:
        cmd = "/next" if self.chat_state == "connected" else "/search"
        self._dismiss_approval("ищем нового собеседника")
        await self.bot.send_to(cmd)
        self._set_chat("searching")
        self._log(f"Отправил {cmd}.")

    async def send_manual(self, text: str) -> None:
        body = (text or "").strip()
        if not body:
            raise RuntimeError("Пустое сообщение.")
        await self._deliver(body, humanize=False, counts=False)
        self._log("Отправлено вручную.")

    def request_reply(self) -> None:
        if not self.active:
            raise RuntimeError("Агент не запущен.")
        if self.chat_state != "connected":
            raise RuntimeError("Сейчас нет активного собеседника.")
        self._manual_request = True
        self._turn_event.set()

    def reset_conversation(self) -> None:
        self.memory.clear(self.session)
        self._log("История текущего диалога очищена.")

    # ---- Saved Messages control ----------------------------------------------
    async def _handle_control(self, text: str) -> None:
        low = text.strip().lower()
        if self.approval_pending:
            if low in APPROVE_WORDS:
                self.resolve_approval("approve")
            elif low in CANCEL_WORDS:
                self.resolve_approval("cancel")
            else:
                self.resolve_approval("approve", text)
            return
        try:
            if low == "/start":
                await self.start()
            elif low == "/stop":
                await self.stop()
            elif low in ("/search", "/next"):
                await self.new_partner()
            elif low == "/reply":
                self.request_reply()
            elif low == "/reset":
                self.reset_conversation()
            else:
                await self._notify(HELP_TEXT)
        except Exception as exc:
            await self._notify(f"⚠️ {exc}")

    # ---- helpers -----------------------------------------------------------
    def _set_chat(self, state: str) -> None:
        if state == self.chat_state:
            return
        self.chat_state = state
        self.emit("state", chat_state=state, conv=self.conv_no)

    def _log(self, text: str, level: str = "info") -> None:
        if level == "warn":
            logger.warning(text)
        elif level == "error":
            logger.error(text)
        else:
            logger.info(text)
        self.emit("log", level=level, text=text, ts=time.time())

    async def _notify(self, text: str) -> None:
        self._echo.append(text)
        if len(self._echo) > 50:
            self._echo.pop(0)
        try:
            await self.bot.send_to_me(text)
        except Exception as exc:
            logger.warning("Could not notify Saved Messages: %s", exc)

    def _spawn(self, coro) -> None:
        asyncio.create_task(coro)
