"""
Rules for anonymous-chat bots (the @anonrubot style).

Three jobs:
  * decide whether a bot message is SERVICE text (menus, hints, ads, buttons)
    that must be ignored, or a real message from the partner;
  * read the chat state from service texts (searching / connected / ended);
  * keep replies short and human (clamping) and answer a few shorthand
    questions deterministically.
"""
from __future__ import annotations

import re
from typing import Optional

# Phrases that only appear in the bot's own texts, never in a partner's message.
_SERVICE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"/search", r"/next", r"/stop", r"/call", r"/games", r"/interests",
        r"напишите\s+/", r"ищем\s+собеседника", r"ищите\s+их",
        r"анонимн\w*\s+чат", r"anonrubot", r"оставьте\s+мнение",
        r"неадекватно", r"закончил[аи]?\s+с\s+вами\s+связь",
        r"хотите\s+больше\s+собеседников", r"начать\s+диалог",
        r"общие\s+интересы", r"изменить\s+интересы", r"звонок\s+и\s+видеозвонок",
        r"сыграть\s+в\s+игры", r"искать\s+нового", r"закончить\s+диалог",
        r"собеседник\s+(закончил|вышел|покинул)",
    )
]

_ENDED = re.compile(
    r"закончил[аи]?\s+с\s+вами\s+связь|собеседник\s+(закончил|вышел|покинул)",
    re.IGNORECASE,
)
_SEARCHING = re.compile(r"ищем\s+собеседника", re.IGNORECASE)
_CONNECTED = re.compile(r"общие\s+интересы\s*:", re.IGNORECASE)
_INTERESTS = re.compile(r"общие\s+интересы\s*:\s*[*_]*\s*([^\n*_]+)", re.IGNORECASE)

# "мд?", "м д?", "м/д", "это мальчик или девушка?" -> "д"
_GENDER_SHORT = re.compile(r"м\s*[/\\]?\s*д")
_GENDER_LONG = re.compile(r"(это\s+)?(мальчик|парень|пацан|м)\s*(или|/)\s*(девушка|девочка|д)")


def is_service(text: str, has_buttons: bool = False) -> bool:
    """True when the bot message is service text that the agent must ignore."""
    if has_buttons:
        return True
    body = text or ""
    return any(p.search(body) for p in _SERVICE_PATTERNS)


def detect_event(text: str) -> Optional[str]:
    """Map a service message to a chat-state event: ended / searching / connected."""
    body = text or ""
    if _ENDED.search(body):
        return "ended"
    if _SEARCHING.search(body):
        return "searching"
    if _CONNECTED.search(body):
        return "connected"
    return None


def parse_interests(text: str) -> Optional[str]:
    """Extract the interests line, e.g. 'Общие интересы: Игры' -> 'Игры'."""
    m = _INTERESTS.search(text or "")
    return m.group(1).strip() if m else None


def quick_reply(partner_text: str) -> Optional[str]:
    """Deterministic answers to shorthand questions. None means: ask GLM."""
    text = (partner_text or "").lower().replace("ё", "е").strip(" ?!.,")
    if _GENDER_SHORT.fullmatch(text) or _GENDER_LONG.fullmatch(text):
        return "д"
    return None


_LABEL = re.compile(r"^(ответ|сообщение|message|reply)\s*[:：]\s*", re.IGNORECASE)


def clamp_reply(text: str, max_chars: int) -> str:
    """Make a reply look like a short chat message: no labels, quotes or essays."""
    body = (text or "").strip().strip("\"'«»“”").strip()
    body = _LABEL.sub("", body).strip()
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    body = "\n".join(lines[:2])
    if max_chars and len(body) > max_chars:
        cut = body[:max_chars]
        space = cut.rfind(" ")
        body = (cut[:space] if space > max_chars * 0.5 else cut).rstrip(" ,;:-")
    return body
