"""
User-mode Telegram client (MTProto via Telethon).

Logs into YOUR account using the api_id / api_hash / phone from .env and keeps
a persistent *.session file so you only log in once. The agent layer registers
message handlers on ``UserBot.client``.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Optional

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError, SessionPasswordNeededError

from config import Config

logger = logging.getLogger("tg_ai.userbot")


class UserBot:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        Path(cfg.session_path).parent.mkdir(parents=True, exist_ok=True)
        self.client = TelegramClient(
            str(cfg.session_path),
            int(cfg.telegram_api_id) if cfg.telegram_api_id.isdigit() else 0,
            cfg.telegram_api_hash,
        )
        self.me = None
        self.target_entity = None  # input entity, used for sending
        self.target_id: Optional[int] = None  # integer id, used for filtering

    # ---- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        await self.client.start(
            phone=self.cfg.telegram_phone or None,
            code_callback=self._ask_code,
            password_callback=self._ask_password,
        )
        self.me = await self.client.get_me()
        logger.info("Logged in as %s (id=%s)", self.me.username or self.me.first_name, self.me.id)

    @staticmethod
    def _ask_code() -> str:
        return input("📱 Enter the login code Telegram sent you: ").strip()

    @staticmethod
    def _ask_password() -> str:
        import getpass

        return getpass.getpass("🔐 Enter your 2FA password: ")

    async def stop(self) -> None:
        await self.client.disconnect()

    async def resolve_target(self):
        if self.target_entity is None:
            entity = await self.client.get_entity(self.cfg.target_bot_username)
            self.target_id = getattr(entity, "id", None)
            self.target_entity = await self.client.get_input_entity(
                self.cfg.target_bot_username
            )
        return self.target_entity

    async def send_to(self, entity, text: str) -> None:
        try:
            await self.client.send_message(entity, text)
        except FloodWaitError as e:  # pragma: no cover - network dependent
            logger.warning("FloodWait: sleeping %s seconds", e.seconds)
            await asyncio.sleep(e.seconds)
            await self.client.send_message(entity, text)

    async def send_to_me(self, text: str):
        return await self.client.send_message("me", text)

    # ---- helpers used by the agent ---------------------------------------
    def is_control_sender(self, sender_id: int) -> bool:
        if self.me is not None and sender_id == self.me.id:
            return True
        return str(sender_id) in self.cfg.approved_user_ids

    def is_target_sender(self, sender_id: int) -> bool:
        return self.target_id is not None and self.target_id == sender_id
