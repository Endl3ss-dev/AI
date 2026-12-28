"""
Background runtime shared by the web UI.

Telethon and the agent live on one asyncio loop in a dedicated thread. The web
layer (uvicorn) calls ``Runtime.call(coro)`` to run work on that loop, and reads
``status()`` / ``events_since()`` directly, which is safe for these simple reads.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any, Dict, List, Optional

import settings as settings_store
from agent import Agent
from ai import GLMClient
from config import load_config
from memory import Memory
from userbot import AuthError, UserBot, humanize

logger = logging.getLogger("tg_ai.runtime")


def _is_placeholder(value: str) -> bool:
    return not value or set(value) <= {"#"}


class Runtime:
    def __init__(self) -> None:
        self.cfg = load_config()
        settings_store.apply_to_config(self.cfg)
        self.memory = Memory(self.cfg.database_path, self.cfg.history_limit)
        self.ai = self._build_ai()
        self.bot: Optional[UserBot] = None
        self.agent: Optional[Agent] = None
        self._creds: tuple = ()

        self._events: deque = deque(maxlen=500)
        self._seq = 0
        self._lock = threading.Lock()

        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="agent-loop", daemon=True)
        self._thread.start()

    # ---- loop plumbing -------------------------------------------------------
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def call(self, coro) -> Any:
        """Await a coroutine on the agent loop from any other loop/thread."""
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self.loop))

    def emit(self, kind: str, **data: Any) -> None:
        with self._lock:
            self._seq += 1
            self._events.append({"seq": self._seq, "kind": kind, **data})

    def events_since(self, since: int) -> List[dict]:
        with self._lock:
            return [e for e in self._events if e["seq"] > since]

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def _build_ai(self) -> GLMClient:
        return GLMClient(
            api_key=self.cfg.openai_api_key or "missing",
            base_url=self.cfg.openai_base_url,
            model=self.cfg.openai_model,
            timeout=self.cfg.request_timeout_seconds,
            max_retries=self.cfg.api_max_retries,
            max_response_tokens=self.cfg.max_response_tokens,
            max_response_chars=self.cfg.max_response_chars,
        )

    # ---- configuration checks ---------------------------------------------------
    def _creds_ok(self) -> bool:
        return self.cfg.telegram_api_id.isdigit() and not _is_placeholder(
            self.cfg.telegram_api_hash
        )

    def _creds_now(self) -> tuple:
        return (self.cfg.telegram_api_id, self.cfg.telegram_api_hash)

    def missing_fields(self) -> List[str]:
        missing = []
        if not self.cfg.telegram_api_id.isdigit():
            missing.append("API ID")
        if _is_placeholder(self.cfg.telegram_api_hash):
            missing.append("API Hash")
        if not self.cfg.telegram_phone:
            missing.append("номер телефона")
        if not self.cfg.target_bot_username:
            missing.append("username бота")
        if not self.cfg.openai_api_key:
            missing.append("ключ OpenRouter")
        return missing

    def _ensure_bot(self) -> UserBot:
        if self.bot is None or self._creds != self._creds_now():
            self.bot = UserBot(self.cfg)
            self._creds = self._creds_now()
        return self.bot

    async def _drop_bot(self) -> None:
        if self.agent is not None:
            await self.agent.stop()
            self.agent = None
        if self.bot is not None:
            await self.bot.disconnect()
            self.bot = None

    # ---- account -------------------------------------------------------------
    def account_snapshot(self) -> Dict[str, Any]:
        if not self._creds_ok():
            return {"state": "no_credentials", "me": None, "phone": self.cfg.telegram_phone}
        bot = self.bot
        me = None
        if bot is not None and bot.me is not None:
            me = {
                "id": bot.me.id,
                "name": " ".join(p for p in (bot.me.first_name, bot.me.last_name) if p),
                "username": bot.me.username or "",
                "phone": bot.me.phone or "",
            }
        return {
            "state": bot.login_state if bot is not None else "idle",
            "me": me,
            "phone": self.cfg.telegram_phone,
        }

    async def account_refresh(self) -> Dict[str, Any]:
        if not self._creds_ok():
            return self.account_snapshot()
        bot = self._ensure_bot()
        try:
            authorized = await asyncio.wait_for(bot.is_authorized(), 25)
        except Exception as exc:
            msg = humanize(exc)
            self.emit("log", level="error", text=f"Не удалось проверить аккаунт: {msg}", ts=time.time())
            return {**self.account_snapshot(), "error": msg}
        if authorized:
            if bot.me is None:
                await bot.load_me()
        elif bot.login_state == "authorized":
            bot.login_state = "idle"
        return self.account_snapshot()

    async def request_code(self) -> Dict[str, Any]:
        if not self._creds_ok():
            raise AuthError("Сначала введи API ID и API Hash и сохрани настройки.")
        if not self.cfg.telegram_phone:
            raise AuthError("Укажи номер телефона в формате +77001234567.")
        bot = self._ensure_bot()
        await bot.request_code(self.cfg.telegram_phone)
        self.emit("log", level="info", text="Код входа отправлен в Telegram.", ts=time.time())
        return self.account_snapshot()

    async def sign_in_code(self, code: str) -> Dict[str, Any]:
        if not code or not code.strip():
            raise AuthError("Введи код из Telegram.")
        bot = self._ensure_bot()
        ok = await bot.sign_in_code(self.cfg.telegram_phone, code)
        if ok:
            self.emit("log", level="info", text="Аккаунт подключён.", ts=time.time())
        return self.account_snapshot()

    async def sign_in_password(self, password: str) -> Dict[str, Any]:
        if not password:
            raise AuthError("Введи пароль двухфакторной защиты.")
        bot = self._ensure_bot()
        await bot.sign_in_password(password)
        self.emit("log", level="info", text="Аккаунт подключён (с 2FA).", ts=time.time())
        return self.account_snapshot()

    async def logout(self) -> Dict[str, Any]:
        await self._drop_bot()
        self.emit("log", level="warn", text="Аккаунт отключён, сессия удалена.", ts=time.time())
        return self.account_snapshot()

    # ---- settings ------------------------------------------------------------
    async def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        old_creds = self._creds_now()
        old_target = self.cfg.target_bot_username
        old_ai = (self.cfg.openai_api_key, self.cfg.openai_base_url, self.cfg.openai_model)

        settings_store.save_overrides(patch)
        settings_store.apply_to_config(self.cfg)
        self.memory.history_limit = self.cfg.history_limit

        if (self.cfg.openai_api_key, self.cfg.openai_base_url, self.cfg.openai_model) != old_ai:
            self.ai = self._build_ai()
            if self.agent is not None:
                self.agent.ai = self.ai

        if self._creds_now() != old_creds:
            await self._drop_bot()
            self.emit("log", level="warn", text="API-ключи изменены. Нужен повторный вход.", ts=time.time())
        elif self.cfg.target_bot_username != old_target:
            if self.agent is not None and self.agent.active:
                await self.agent.stop()
            if self.bot is not None:
                self.bot.forget_target()
            self.emit("log", level="info", text=f"Целевой бот: @{self.cfg.target_bot_username}", ts=time.time())
        return {"values": settings_store.view(self.cfg), "status": self.status()}

    def settings_view(self) -> Dict[str, Any]:
        return settings_store.view(self.cfg)

    # ---- agent control -------------------------------------------------------
    async def start_agent(self) -> Dict[str, Any]:
        if not self._creds_ok():
            raise AuthError("Сначала подключи аккаунт: введи API ID и API Hash.")
        if not self.cfg.openai_api_key:
            raise AuthError("Нет ключа OpenRouter. Заполни его в настройках.")
        if not self.cfg.target_bot_username:
            raise AuthError("Укажи username бота в настройках.")
        bot = self._ensure_bot()
        if not await bot.is_authorized():
            raise AuthError("Аккаунт не подключён. Открой вкладку «Аккаунт».")
        if bot.me is None:
            await bot.load_me()
        if self.agent is None or self.agent.bot is not bot:
            self.agent = Agent(self.cfg, bot, self.ai, self.memory, self.emit)
        await self.agent.start()
        return self.status()

    async def stop_agent(self) -> Dict[str, Any]:
        if self.agent is not None:
            await self.agent.stop()
        return self.status()

    def _require_agent(self, need_active: bool = True) -> Agent:
        if self.agent is None:
            raise AuthError("Агент ещё не запускался. Нажми «Запустить».")
        if need_active and not self.agent.active:
            raise AuthError("Агент выключен. Нажми «Запустить».")
        return self.agent

    async def new_partner(self) -> Dict[str, Any]:
        await self._require_agent().new_partner()
        return self.status()

    async def request_reply(self) -> Dict[str, Any]:
        self._require_agent().request_reply()
        return self.status()

    async def send_manual(self, text: str) -> Dict[str, Any]:
        agent = self._require_agent(need_active=False)
        await agent.send_manual(text)
        return self.status()

    async def approval(self, action: str, text: Optional[str]) -> Dict[str, Any]:
        if action not in ("approve", "cancel"):
            raise AuthError("Неизвестное действие подтверждения.")
        self._require_agent().resolve_approval(action, text)
        return self.status()

    async def reset(self) -> Dict[str, Any]:
        self._require_agent(need_active=False).reset_conversation()
        return self.status()

    def conversation(self) -> Dict[str, Any]:
        agent = self.agent
        conv = agent.conv_no if agent else 0
        session = agent.session if agent else f"{self.cfg.target_bot_username}#0"
        return {"session": session, "conv": conv, "messages": self.memory.rows(session)}

    # ---- snapshot --------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        a = self.agent
        return {
            "account": self.account_snapshot(),
            "target": self.cfg.target_bot_username,
            "model": self.cfg.openai_model,
            "missing": self.missing_fields(),
            "agent": {
                "running": bool(a and a.active),
                "chat_state": a.chat_state if a else "idle",
                "conv": a.conv_no if a else 0,
                "conv_count": a.conv_count if a else 0,
                "my_replies": a.my_replies if a else 0,
                "max_replies": self.cfg.max_autonomous_replies,
                "interests": a.interests if a else "",
                "busy": a.busy if a else "",
                "approval": a.pending_text if a else "",
                "started_at": a.started_at if a else None,
                "auto_reply": self.cfg.auto_reply,
                "manual_approval": self.cfg.manual_approval,
            },
            "last_seq": self.last_seq(),
        }

    async def shutdown(self) -> None:
        await self._drop_bot()
