"""
User-mode Telegram client (MTProto via Telethon).

Logs into YOUR account with api_id / api_hash / phone, in steps driven by the
web UI: request a code, submit it, then (if 2FA is on) submit the cloud
password. The session is stored in a *.session file, so login is one-off.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)

from config import Config

logger = logging.getLogger("tg_ai.userbot")


class AuthError(Exception):
    """An error with a message that is safe to show in the UI."""


def humanize(exc: Exception) -> str:
    if isinstance(exc, PhoneCodeInvalidError):
        return "Неверный код. Проверь сообщение от Telegram и попробуй ещё раз."
    if isinstance(exc, PhoneCodeExpiredError):
        return "Код истёк. Запроси новый."
    if isinstance(exc, PasswordHashInvalidError):
        return "Неверный пароль двухфакторной защиты."
    if isinstance(exc, PhoneNumberInvalidError):
        return "Некорректный номер. Используй формат +77001234567."
    if isinstance(exc, FloodWaitError):
        return f"Слишком много попыток. Подожди {exc.seconds} сек."
    return str(exc) or exc.__class__.__name__


class UserBot:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        Path(cfg.session_path).parent.mkdir(parents=True, exist_ok=True)
        api_id = int(cfg.telegram_api_id) if cfg.telegram_api_id.isdigit() else 0
        self.client = TelegramClient(str(cfg.session_path), api_id, cfg.telegram_api_hash)
        self.me = None
        self.target_entity = None  # input entity, used for sending
        self.target_id: Optional[int] = None  # integer id, used for filtering
        self.login_state = "idle"  # idle | code_sent | need_password | authorized
        self._phone_code_hash: Optional[str] = None

    # ---- connection / auth ----------------------------------------------
    async def connect(self) -> None:
        if self.client.is_connected():
            return
        try:
            await self.client.connect()
        except (OSError, EOFError, asyncio.TimeoutError) as exc:
            raise AuthError(
                "Не удалось связаться с Telegram. Проверь интернет или прокси."
            ) from exc

    async def is_authorized(self) -> bool:
        await self.connect()
        authorized = await self.client.is_user_authorized()
        if authorized:
            self.login_state = "authorized"
        return authorized

    async def load_me(self):
        self.me = await self.client.get_me()
        self.login_state = "authorized"
        return self.me

    async def request_code(self, phone: str) -> None:
        await self.connect()
        try:
            sent = await self.client.send_code_request(phone)
        except Exception as exc:
            raise AuthError(humanize(exc)) from exc
        self._phone_code_hash = sent.phone_code_hash
        self.login_state = "code_sent"

    async def sign_in_code(self, phone: str, code: str) -> bool:
        """Returns True when logged in, False when a 2FA password is needed."""
        if not self._phone_code_hash:
            raise AuthError("Сначала запроси код.")
        try:
            await self.client.sign_in(
                phone=phone, code=code.strip(), phone_code_hash=self._phone_code_hash
            )
        except SessionPasswordNeededError:
            self.login_state = "need_password"
            return False
        except Exception as exc:
            raise AuthError(humanize(exc)) from exc
        await self.load_me()
        return True

    async def sign_in_password(self, password: str) -> None:
        try:
            await self.client.sign_in(password=password)
        except Exception as exc:
            raise AuthError(humanize(exc)) from exc
        await self.load_me()

    async def logout(self) -> None:
        try:
            await self.client.log_out()
        except Exception as exc:  # the session may already be dead
            logger.warning("log_out failed: %s", exc)
        await self.disconnect()
        self.me = None
        self.login_state = "idle"

    async def disconnect(self) -> None:
        try:
            await self.client.disconnect()
        except Exception:
            pass

    # ---- target and messages --------------------------------------------
    async def resolve_target(self):
        if not self.cfg.target_bot_username:
            raise AuthError("Не указан целевой бот (TARGET_BOT_USERNAME).")
        if self.target_entity is None:
            entity = await self.client.get_entity(self.cfg.target_bot_username)
            self.target_id = getattr(entity, "id", None)
            self.target_entity = await self.client.get_input_entity(entity)
        return self.target_entity

    def forget_target(self) -> None:
        self.target_entity = None
        self.target_id = None

    async def send_to(self, text: str) -> None:
        """Send text to the target bot, waiting out FloodWait once."""
        entity = await self.resolve_target()
        try:
            await self.client.send_message(entity, text)
        except FloodWaitError as e:  # pragma: no cover - network dependent
            logger.warning("FloodWait: sleeping %s seconds", e.seconds)
            await asyncio.sleep(e.seconds)
            await self.client.send_message(entity, text)

    async def send_to_me(self, text: str):
        return await self.client.send_message("me", text)

    def is_control_sender(self, sender_id: int) -> bool:
        if self.me is not None and sender_id == self.me.id:
            return True
        return str(sender_id) in self.cfg.approved_user_ids

    def is_target_sender(self, sender_id: int) -> bool:
        return self.target_id is not None and self.target_id == sender_id
