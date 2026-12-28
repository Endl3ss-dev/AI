"""
Optional Bot API mode (TELEGRAM_MODE=bot).

Runs a real Telegram bot identified by TELEGRAM_BOT_TOKEN. Every incoming text
message is answered by GLM (via OpenRouter), with per-chat history in SQLite.
This is secondary to user mode; the project's primary use case is user mode.
"""
from __future__ import annotations

import asyncio
import logging
from typing import List

from ai import GLMClient
from config import Config
from memory import Memory

logger = logging.getLogger("tg_ai.botmode")

SYSTEM_PROMPT = (
    "You are a helpful Telegram assistant powered by GLM via OpenRouter. "
    "Reply concisely and naturally. Avoid markdown code fences unless asked."
)


def _build_messages(history, user_text: str) -> List[dict]:
    messages: List[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for role, content in history:
        messages.append(
            {"role": "assistant" if role == "bot" else "user", "content": content}
        )
    messages.append({"role": "user", "content": user_text})
    return messages


async def run_bot(cfg: Config, ai: GLMClient, memory: Memory) -> None:
    from telegram import Update
    from telegram.ext import (
        Application,
        CommandHandler,
        ContextTypes,
        MessageHandler,
        filters,
    )

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            "🤖 Привет! Я GLM через OpenRouter. Пиши мне что-нибудь."
        )

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("/reset — очистить историю\n/help — справка")

    async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        memory.clear(str(update.effective_chat.id))
        await update.message.reply_text("🧹 История очищена.")

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = str(update.effective_chat.id)
        user_text = update.message.text or ""
        history = memory.history(chat_id)
        messages = _build_messages(history, user_text)
        memory.append(chat_id, "user", user_text)
        await update.message.chat.send_action("typing")
        reply = await asyncio.to_thread(ai.respond, messages)
        if not reply:
            reply = "(GLM не вернул ответ)"
        memory.append(chat_id, "bot", reply)
        await update.message.reply_text(reply)

    app = Application.builder().token(cfg.telegram_bot_token).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("reset", reset_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    logger.info("Bot mode: polling started.")
    await app.run_polling()
