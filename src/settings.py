"""
Settings edited from the web UI, persisted to ``data/settings.json``.

Precedence: values saved from the UI override ``.env``. Secrets (API hash,
OpenRouter key) are never sent back to the browser in full: they are masked,
and a masked value sent back unchanged is ignored.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

SETTINGS_PATH = Path("data/settings.json")

# key -> (type, is_secret)
FIELDS: Dict[str, tuple] = {
    "telegram_api_id": ("str", False),
    "telegram_api_hash": ("str", True),
    "telegram_phone": ("str", False),
    "target_bot_username": ("str", False),
    "openai_api_key": ("str", True),
    "openai_model": ("str", False),
    "openai_base_url": ("str", False),
    "auto_reply": ("bool", False),
    "manual_approval": ("bool", False),
    "max_autonomous_replies": ("int", False),
    "history_limit": ("int", False),
    "chat_reply_max_chars": ("int", False),
    "max_response_tokens": ("int", False),
    "goal": ("str", False),
}

# key -> (min, max) for integer fields
INT_LIMITS = {
    "max_autonomous_replies": (1, 200),
    "history_limit": (4, 200),
    "chat_reply_max_chars": (40, 500),
    "max_response_tokens": (100, 4000),
}

MASK_CHAR = "•"


def mask(value: str) -> str:
    if not value:
        return ""
    return MASK_CHAR * max(4, len(value) - 4) + value[-4:]


def load_overrides() -> Dict[str, Any]:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _coerce(key: str, raw: Any) -> Any:
    typ, _ = FIELDS[key]
    if typ == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if typ == "int":
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key}: нужно целое число")
        low, high = INT_LIMITS[key]
        return max(low, min(high, value))
    value = "" if raw is None else str(raw).strip()
    if key == "target_bot_username":
        value = value.lstrip("@")
    return value


def save_overrides(patch: Dict[str, Any]) -> Dict[str, Any]:
    current = load_overrides()
    for key, raw in patch.items():
        if key not in FIELDS:
            continue
        _, secret = FIELDS[key]
        if secret and isinstance(raw, str) and raw.startswith(MASK_CHAR):
            continue  # masked placeholder: keep the stored value
        current[key] = _coerce(key, raw)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    try:
        os.chmod(SETTINGS_PATH, 0o600)
    except OSError:
        pass
    return current


def apply_to_config(cfg) -> None:
    """Copy saved overrides onto a Config instance."""
    for key, value in load_overrides().items():
        if key in FIELDS and hasattr(cfg, key):
            setattr(cfg, key, _coerce(key, value))


def _placeholder(value: str) -> bool:
    """Values like '########' from .env.example are shown as empty fields."""
    return not value or set(value) <= {"#"}


def view(cfg) -> Dict[str, Any]:
    """Settings as the browser should see them (secrets masked)."""
    out: Dict[str, Any] = {}
    for key, (_, secret) in FIELDS.items():
        raw = getattr(cfg, key, "")
        if not isinstance(raw, str):
            out[key] = raw  # bool / int stay typed
            continue
        value = "" if _placeholder(raw) else raw
        out[key] = mask(value) if secret else value
    out["ui_password_set"] = bool(cfg.ui_password)
    return out
