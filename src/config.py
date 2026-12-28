"""
Configuration loading for the Telegram AI autopilot.

Reads environment variables from a .env file (via python-dotenv) and exposes
them through a single :class:`Config` object. Values are sanitized so that the
markdown-link formatting sometimes produced when copying config
(e.g. ``[https://x](https://x)``) is converted to the bare URL, and surrounding
quotes/whitespace are stripped.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv is a hard dependency
    load_dotenv = None


DEFAULT_GOAL = (
    "Ты общаешься в анонимном чате с незнакомцем. Знакомься, поддерживай живой "
    "разговор, будь дружелюбным и естественным."
)

_MD_LINK = re.compile(r"^\[(?P<text>.*?)\]\((?P<url>.*?)\)$", re.DOTALL)


def _sanitize(raw: str) -> str:
    """Strip quotes/whitespace and unwrap a markdown link if present."""
    if raw is None:
        return ""
    value = str(raw).strip()
    # Remove surrounding quotes that sometimes sneak in.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    # Unwrap [label](url) -> url  (or label if it is the more url-like part).
    m = _MD_LINK.match(value)
    if m:
        url = m.group("url").strip()
        text = m.group("text").strip()
        if url and (url.startswith("http") or url.startswith("tg://")):
            return url
        if text and (text.startswith("http") or text.startswith("tg://")):
            return text
        return url or text
    return value


def _as_bool(raw: str, default: bool = False) -> bool:
    if raw is None:
        return default
    s = str(raw).strip().lower()
    if s in ("", "0", "false", "no", "off", "none"):
        return False
    if s in ("1", "true", "yes", "on"):
        return True
    return default


def _as_int(raw: str, default: int) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _as_list(raw: str) -> List[str]:
    if not raw:
        return []
    out = []
    for part in str(raw).split(","):
        p = part.strip()
        if p:
            out.append(p)
    return out


@dataclass
class Config:
    # Telegram
    telegram_mode: str = "user"
    telegram_bot_token: str = ""
    telegram_api_id: str = ""
    telegram_api_hash: str = ""
    telegram_phone: str = ""
    target_bot_username: str = ""
    approved_user_ids: List[str] = field(default_factory=list)
    goal: str = DEFAULT_GOAL

    # AI
    openai_api_key: str = ""
    openai_model: str = "z-ai/glm-5.3"
    openai_base_url: str = "https://openrouter.ai/api/v1"

    # Behaviour
    auto_reply: bool = False
    manual_approval: bool = False
    max_autonomous_replies: int = 8

    # Limits
    history_limit: int = 30
    max_response_tokens: int = 500
    max_response_chars: int = 1800
    chat_reply_max_chars: int = 160
    request_timeout_seconds: int = 45
    api_max_retries: int = 2
    telegram_send_interval_seconds: float = 1.0
    bot_reply_timeout_seconds: int = 180

    # Storage
    database_path: str = "data/memory.sqlite3"
    log_path: str = "logs/app.log"
    session_path: str = "data/telegram_user.session"

    # Web UI
    ui_host: str = "0.0.0.0"
    ui_port: int = 8000
    ui_password: str = ""

    @property
    def is_user_mode(self) -> bool:
        return self.telegram_mode.strip().lower() == "user"

    def validate(self) -> List[str]:
        """Return a list of human-readable configuration problems."""
        errors: List[str] = []
        if not self.openai_api_key:
            errors.append("OPENAI_API_KEY is empty (needed for GLM via OpenRouter).")
        if not self.openai_base_url:
            errors.append("OPENAI_BASE_URL is empty.")
        if not self.openai_model:
            errors.append("OPENAI_MODEL is empty.")

        if self.is_user_mode:
            if not self.telegram_api_id or self.telegram_api_id == "########":
                errors.append(
                    "TELEGRAM_API_ID is missing. Create an app at "
                    "https://my.telegram.org/apps to get it."
                )
            if not self.telegram_api_hash or self.telegram_api_hash == "########":
                errors.append("TELEGRAM_API_HASH is missing.")
            if not self.telegram_phone:
                errors.append("TELEGRAM_PHONE is missing (e.g. +77001234567).")
            if not self.target_bot_username:
                errors.append("TARGET_BOT_USERNAME is missing.")
        else:
            if not self.telegram_bot_token:
                errors.append(
                    "TELEGRAM_BOT_TOKEN is required for TELEGRAM_MODE=bot."
                )
        return errors


def load_config(env_file: Optional[str] = None) -> Config:
    """Load configuration from a .env file and the process environment."""
    if load_dotenv is not None:
        # Load the explicit file if given, otherwise look for .env in CWD / parents.
        candidates = []
        if env_file:
            candidates.append(env_file)
        candidates.append(".env")
        candidates.append(str(Path.cwd() / ".env"))
        for cand in candidates:
            if cand and Path(cand).is_file():
                load_dotenv(cand, override=False)
                break

    def get(name: str, default: str = "") -> str:
        return _sanitize(os.getenv(name, default))

    cfg = Config(
        telegram_mode=get("TELEGRAM_MODE", "user"),
        telegram_bot_token=get("TELEGRAM_BOT_TOKEN"),
        telegram_api_id=get("TELEGRAM_API_ID"),
        telegram_api_hash=get("TELEGRAM_API_HASH"),
        telegram_phone=get("TELEGRAM_PHONE"),
        target_bot_username=get("TARGET_BOT_USERNAME").lstrip("@"),
        approved_user_ids=_as_list(os.getenv("APPROVED_TELEGRAM_USER_IDS", "")),
        goal=get("AGENT_GOAL", DEFAULT_GOAL) or DEFAULT_GOAL,
        openai_api_key=get("OPENAI_API_KEY"),
        openai_model=get("OPENAI_MODEL", "z-ai/glm-5.3"),
        openai_base_url=get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1"),
        auto_reply=_as_bool(os.getenv("AUTO_REPLY"), False),
        manual_approval=_as_bool(os.getenv("MANUAL_APPROVAL"), False),
        max_autonomous_replies=_as_int(os.getenv("MAX_AUTONOMOUS_REPLIES"), 8),
        history_limit=_as_int(os.getenv("HISTORY_LIMIT"), 30),
        max_response_tokens=_as_int(os.getenv("MAX_RESPONSE_TOKENS"), 500),
        max_response_chars=_as_int(os.getenv("MAX_RESPONSE_CHARS"), 1800),
        chat_reply_max_chars=_as_int(os.getenv("CHAT_REPLY_MAX_CHARS"), 160),
        request_timeout_seconds=_as_int(os.getenv("REQUEST_TIMEOUT_SECONDS"), 45),
        api_max_retries=_as_int(os.getenv("API_MAX_RETRIES"), 2),
        telegram_send_interval_seconds=_as_int(
            os.getenv("TELEGRAM_SEND_INTERVAL_SECONDS"), 1
        ),
        bot_reply_timeout_seconds=_as_int(
            os.getenv("BOT_REPLY_TIMEOUT_SECONDS"), 180
        ),
        database_path=get("DATABASE_PATH", "data/memory.sqlite3"),
        log_path=get("LOG_PATH", "logs/app.log"),
        session_path=get("SESSION_PATH", "data/telegram_user.session"),
        ui_host=get("UI_HOST", "0.0.0.0") or "0.0.0.0",
        ui_port=_as_int(os.getenv("UI_PORT"), 8000),
        ui_password=get("UI_PASSWORD"),
    )
    return cfg
