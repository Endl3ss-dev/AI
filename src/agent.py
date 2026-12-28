"""
Agent orchestration for user-mode Telegram autopilot.

The agent connects the GLM brain to your Telegram account: it reads commands
from your Saved Messages (the control channel), drives a conversation with the
target bot, asks for your approval when MANUAL_APPROVAL is on, and reports
back. Conversation history is persisted via :class:`Memory`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from telethon import events

from ai import GLMClient
from config import Config
from memory import Memory
from userbot import UserBot

logger = logging.getLogger("tg_ai.agent")

GO_WORDS = {"go", "да", "ok", "okay", "yes", "👍", "✅", "отправь", "send", "y"}
STOP_WORDS = {"stop", "no", "нет", "❌", "отмена", "cancel", "n", "quit", "exit"}
CANCEL_TOKEN = "__cancel__"


class Agent:
    def __init__(self, cfg: Config, bot: UserBot, ai: GLMClient, memory: Memory) -> None:
        self.cfg = cfg
        self.bot = bot
        self.ai = ai
        self.memory = memory

        self.session = cfg.target_bot_username  # memory key
        self.target = cfg.target_bot_username
        self.me_id: Optional[int] = None

        self.goal = ""
        self.session_active = False
        self.stop_requested = False

        self.control_queue: asyncio.Queue = asyncio.Queue()
        self.target_queue: asyncio.Queue = asyncio.Queue()

        self._approval_future: Optional[asyncio.Future] = None
        self._pending_proposal: str = ""
        self._echo_texts: list = []  # texts we sent to Saved Messages; used to ignore echoes
        self._auto_pending = False

    # ---- entry point ------------------------------------------------------
    async def run(self) -> None:
        await self.bot.start()
        await self.bot.resolve_target()
        self.me_id = self.bot.me.id
        self._register_handlers()
        # Send welcome exactly once and remember its id so we ignore our own echo.
        await self._notify(self._welcome())

        while True:
            text = await self.control_queue.get()
            try:
                await self._handle_control(text)
            except Exception as exc:  # keep the loop alive
                logger.exception("Control handler error: %s", exc)
                await self._notify(f"⚠️ Ошибка обработки команды: {exc}")

    # ---- message routing --------------------------------------------------
    def _register_handlers(self) -> None:
        @self.bot.client.on(events.NewMessage)
        async def _on_message(event):
            msg = event.message
            text = (msg.message or "").strip()
            if not text:
                return
            sender = await event.get_sender()
            sender_id = sender.id if sender else None
            chat_id = event.chat_id

            # Ignore our own notifications echoed back into Saved Messages.
            if sender_id == self.me_id and text in self._echo_texts:
                self._echo_texts.remove(text)
                return

            if chat_id == self.me_id and self.bot.is_control_sender(sender_id):
                await self.control_queue.put(text)
            elif self.bot.is_target_sender(sender_id):
                await self.target_queue.put(text)
                if self.cfg.auto_reply and not self.session_active and not self._auto_pending:
                    self._auto_pending = True
                    asyncio.create_task(self._auto_reply_session())

    # ---- control commands -------------------------------------------------
    async def _handle_control(self, text: str) -> None:
        t = text.strip()
        low = t.lower()

        # While waiting for approval, the next message decides it.
        if self._approval_future is not None and not self._approval_future.done():
            if t.startswith("/"):
                if low in ("/stop", "/cancel", "/quit", "/exit"):
                    self.stop_requested = True
                    self._approval_future.set_result(CANCEL_TOKEN)
                    await self._notify("🛑 Сессия остановлена.")
                    return
                # Other commands: discard the pending proposal, then handle cmd.
                self._approval_future.set_result(CANCEL_TOKEN)
            else:
                if low in GO_WORDS:
                    self._approval_future.set_result(self._pending_proposal)
                elif low in STOP_WORDS:
                    self._approval_future.set_result(CANCEL_TOKEN)
                else:
                    self._approval_future.set_result(t)  # replacement text
                return

        if t.startswith("/"):
            parts = t.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""
            await self._command(cmd, arg)
        else:
            if self.session_active:
                self.goal = f"{self.goal}\n(дополнительно: {t})"
                await self._notify("📥 Доп. инструкция добавлена в цель.")
            else:
                self._start_session(t)

    async def _command(self, cmd: str, arg: str) -> None:
        if cmd == "/start":
            goal = arg or self.goal or "Помоги с задачей у бота."
            self._start_session(goal)
        elif cmd == "/goal":
            if arg:
                self.goal = arg
                await self._notify(f"🎯 Цель обновлена:\n{arg}")
            else:
                await self._notify("Укажи цель: /goal <текст>")
        elif cmd == "/reset":
            self.memory.clear(self.session)
            await self._notify("🧹 Память сессии очищена.")
        elif cmd == "/stop":
            self.stop_requested = True
            await self._notify("🛑 Остановка сессии запрошена.")
        elif cmd == "/history":
            await self._show_history()
        elif cmd == "/help":
            await self._notify(self._help())
        else:
            await self._notify(f"Неизвестная команда: {cmd}\n{self._help()}")

    def _start_session(self, goal: str) -> None:
        if self.session_active:
            self.goal = goal
            asyncio.create_task(
                self._notify("🎯 Новая цель установлена для текущей сессии.")
            )
            return
        self.goal = goal
        self.stop_requested = False
        asyncio.create_task(self._run_session(goal))

    # ---- session loop -----------------------------------------------------
    async def _auto_reply_session(self) -> None:
        if self.session_active:
            return
        # Consume the triggering message as the bot's opening turn.
        try:
            initial = await asyncio.wait_for(self.target_queue.get(), timeout=5)
        except asyncio.TimeoutError:
            initial = None
        finally:
            self._auto_pending = False
        await self._run_session(
            "Ответь на входящее сообщение от бота уместно и по делу.", initial
        )

    async def _run_session(self, goal: str, initial: Optional[str] = None) -> None:
        self.session_active = True
        self.stop_requested = False
        await self._notify(f"🚀 Сессия с @{self.target} начата.\nЦель: {goal}")
        if initial:
            self.memory.append(self.session, "bot", initial)

        rounds = 0
        while self.session_active and rounds < self.cfg.max_autonomous_replies:
            ok = await self._step()
            if not ok:
                break
            rounds += 1

        hist = self.memory.render(self.session, self.target)
        if hist.strip():
            try:
                summary = await asyncio.to_thread(self.ai.summarize, hist, self.target)
            except Exception as exc:
                summary = f"(не удалось составить итог: {exc})"
            await self._notify(
                f"📝 Итог сессии (раундов: {rounds}):\n{summary}"
            )
        else:
            await self._notify(f"📝 Сессия завершена (раундов: {rounds}).")
        self.session_active = False

    async def _step(self) -> bool:
        """One conversation turn. Returns False when the session should stop."""
        if self.stop_requested:
            return False
        history = self.memory.render(self.session, self.target)
        nxt = await asyncio.to_thread(self.ai.next_message, self.goal, history, self.target)
        if nxt == "<<DONE>>":
            await self._notify("🏁 GLM считает цель достигнутой.")
            return False
        if not nxt:
            await self._notify(
                "⚠️ GLM вернул пустой ответ (часть токенов ушла на рассуждения). "
                "Попробуй увеличить MAX_RESPONSE_TOKENS или повтори /start."
            )
            return False

        if self.cfg.manual_approval:
            decision = await self._request_approval(nxt)
            if decision is None:
                await self._notify("⛔ Отправка отменена.")
                return False
            nxt = decision

        await self.bot.send_to(self.bot.target_entity, nxt)
        self.memory.append(self.session, "user", nxt)
        await asyncio.sleep(self.cfg.telegram_send_interval_seconds)

        reply = await self._wait_for_bot_reply()
        if reply is None:
            await self._notify("⏱ Бот не ответил вовремя — сессия завершена.")
            return False
        self.memory.append(self.session, "bot", reply)
        return True

    async def _request_approval(self, text: str) -> Optional[str]:
        loop = asyncio.get_event_loop()
        self._approval_future = loop.create_future()
        self._pending_proposal = text
        proposal = (
            f"🤖 Предлагаю отправить @{self.target}:\n\n{text}\n\n"
            "Напиши 'go' — отправить, 'stop' — отменить, "
            "или пришли свой текст (он заменит предложенный)."
        )
        await self._notify(proposal)
        try:
            decision = await self._approval_future
        finally:
            self._approval_future = None
            self._pending_proposal = ""
        if decision == CANCEL_TOKEN:
            return None
        return decision

    async def _wait_for_bot_reply(self) -> Optional[str]:
        try:
            return await asyncio.wait_for(
                self.target_queue.get(), timeout=self.cfg.bot_reply_timeout_seconds
            )
        except asyncio.TimeoutError:
            return None

    # ---- helpers ----------------------------------------------------------
    async def _notify(self, text: str):
        """Send a notification to Saved Messages and remember it for echo filtering."""
        self._echo_texts.append(text)
        if len(self._echo_texts) > 100:
            self._echo_texts.pop(0)
        return await self.bot.send_to_me(text)

    async def _show_history(self) -> None:
        hist = self.memory.render(self.session, self.target)
        if not hist.strip():
            await self._notify("История пуста.")
            return
        await self._notify(f"📜 История (@{self.target}):\n{hist}")

    def _welcome(self) -> str:
        mode = "ручное подтверждение" if self.cfg.manual_approval else "авто-отправка"
        return (
            "🤖 Telegram AI autopilot запущен.\n"
            f"Цель: @{self.target}\n"
            f"Режим отправки: {mode}\n"
            f"Макс. автономных раундов: {self.cfg.max_autonomous_replies}\n\n"
            "Команды (пиши сюда, в Избранное):\n"
            "/start <цель> — начать сессию с ботом\n"
            "/goal <текст> — сменить цель\n"
            "/stop — остановить сессию\n"
            "/reset — очистить память\n"
            "/history — показать историю\n"
            "/help — справка\n\n"
            "Просто напиши цель текстом — начнётся сессия."
        )

    def _help(self) -> str:
        return (
            "Команды:\n"
            "/start <цель> — начать сессию\n"
            "/goal <текст> — сменить цель\n"
            "/stop — остановить сессию\n"
            "/reset — очистить память диалога\n"
            "/history — показать историю\n"
            "/help — справка"
        )
