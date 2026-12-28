"""
Entry point for the Telegram AI autopilot.

Loads configuration, validates it, then runs either:
  * TELEGRAM_MODE=user  -> user-mode autopilot (Telethon) talking to TARGET_BOT_USERNAME
  * TELEGRAM_MODE=bot   -> Bot API bot answering via GLM

Run with:  python src/main.py
"""
from __future__ import annotations

import asyncio
import sys

from config import load_config
from logger import setup_logging


async def _run_user_mode(cfg, ai, memory) -> None:
    """Run the Telethon autopilot and always disconnect on exit (same event loop)."""
    from agent import Agent
    from userbot import UserBot

    bot = UserBot(cfg)
    agent = Agent(cfg, bot, ai, memory)
    try:
        await agent.run()
    finally:
        try:
            await bot.stop()
        except Exception:
            pass


def main() -> int:
    cfg = load_config()
    logger = setup_logging(cfg.log_path)

    errors = cfg.validate()
    if errors:
        logger.error("Configuration problems found:")
        for e in errors:
            logger.error("  - %s", e)
        logger.error("Fix these in your .env file (see README.md) and try again.")
        return 2

    # Imports that depend on validated config / are heavy.
    from ai import GLMClient
    from memory import Memory

    memory = Memory(cfg.database_path, history_limit=cfg.history_limit)
    ai = GLMClient(
        api_key=cfg.openai_api_key,
        base_url=cfg.openai_base_url,
        model=cfg.openai_model,
        timeout=cfg.request_timeout_seconds,
        max_retries=cfg.api_max_retries,
        max_response_tokens=cfg.max_response_tokens,
        max_response_chars=cfg.max_response_chars,
    )

    if cfg.is_user_mode:
        from userbot import UserBot
        from agent import Agent

        logger.info("Starting in USER mode (target: @%s)", cfg.target_bot_username)
        try:
            asyncio.run(_run_user_mode(cfg, ai, memory))
        except KeyboardInterrupt:
            logger.info("Interrupted by user.")
    else:
        from botmode import run_bot

        logger.info("Starting in BOT mode.")
        try:
            asyncio.run(run_bot(cfg, ai, memory))
        except KeyboardInterrupt:
            logger.info("Interrupted by user.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
