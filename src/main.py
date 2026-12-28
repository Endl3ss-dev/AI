"""
Entry point for the Telegram AI autopilot.

    python src/main.py          web UI (account login, settings, live chat)
    python src/main.py --bot    Bot API mode (TELEGRAM_MODE=bot), console only
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import load_config  # noqa: E402
from logger import setup_logging  # noqa: E402


def run_ui(cfg) -> int:
    import uvicorn

    from runtime import Runtime
    from web import create_app

    runtime = Runtime()
    app = create_app(runtime)
    port = runtime.cfg.ui_port
    print(f"\n  Telegram AI Autopilot  →  http://localhost:{port}\n", flush=True)
    uvicorn.run(app, host=runtime.cfg.ui_host, port=port, log_level="warning", access_log=False)
    return 0


def run_bot_mode(cfg) -> int:
    errors = [e for e in cfg.validate() if "TELEGRAM_BOT_TOKEN" in e or "OPENAI" in e]
    if errors:
        for e in errors:
            print(f"config: {e}", file=sys.stderr)
        return 2

    from ai import GLMClient
    from botmode import run_bot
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
    try:
        asyncio.run(run_bot(cfg, ai, memory))
    except KeyboardInterrupt:
        pass
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Telegram AI autopilot")
    parser.add_argument("--bot", action="store_true", help="run the Bot API mode instead of the UI")
    args = parser.parse_args(argv)

    cfg = load_config()
    setup_logging(cfg.log_path)
    if args.bot:
        return run_bot_mode(cfg)
    return run_ui(cfg)


if __name__ == "__main__":
    sys.exit(main())
