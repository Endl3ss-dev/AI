"""
Web UI: a FastAPI app that serves ``web/`` and a small JSON API for the page.

Every API call that touches Telegram or GLM runs on the agent loop through
``Runtime.call``. Errors come back as HTTP 400 with a readable ``detail``.
"""
from __future__ import annotations

import asyncio
import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from runtime import Runtime
from userbot import humanize

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CALL_TIMEOUT = 60  # seconds for one request that talks to Telegram


class CodeIn(BaseModel):
    code: str = ""


class PasswordIn(BaseModel):
    password: str = ""


class SendIn(BaseModel):
    text: str = ""


class ApprovalIn(BaseModel):
    action: str
    text: Optional[str] = None


def create_app(rt: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        try:
            await rt.call(rt.shutdown())
        except Exception:
            pass

    app = FastAPI(
        title="Telegram AI Autopilot",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def password_guard(request: Request, call_next):
        pw = rt.cfg.ui_password
        path = request.url.path
        if pw and path.startswith("/api/") and path != "/api/ping":
            given = request.headers.get("authorization", "")
            if not hmac.compare_digest(given, f"Bearer {pw}"):
                return JSONResponse({"detail": "Нужен пароль UI"}, status_code=401)
        return await call_next(request)

    async def run(coro):
        try:
            return await asyncio.wait_for(rt.call(coro), timeout=CALL_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail="Telegram или OpenRouter не ответили за минуту. Проверь сеть и попробуй снова.",
            ) from exc
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=humanize(exc)) from exc

    # ---- read-only -------------------------------------------------------
    @app.get("/api/ping")
    async def ping():
        return {"ok": True, "auth_required": bool(rt.cfg.ui_password)}

    @app.get("/api/state")
    async def state(since: int = 0):
        return {"status": rt.status(), "events": rt.events_since(since)}

    @app.get("/api/conversation")
    async def conversation():
        return rt.conversation()

    @app.get("/api/settings")
    async def get_settings():
        return rt.settings_view()

    @app.get("/api/account")
    async def account(refresh: int = 0):
        if refresh:
            return await run(rt.account_refresh())
        return rt.account_snapshot()

    # ---- account login ----------------------------------------------------
    @app.post("/api/account/request-code")
    async def request_code():
        return await run(rt.request_code())

    @app.post("/api/account/sign-in")
    async def sign_in(body: CodeIn):
        return await run(rt.sign_in_code(body.code))

    @app.post("/api/account/password")
    async def sign_in_password(body: PasswordIn):
        return await run(rt.sign_in_password(body.password))

    @app.post("/api/account/logout")
    async def logout():
        return await run(rt.logout())

    # ---- settings ----------------------------------------------------------
    @app.put("/api/settings")
    async def put_settings(body: dict = Body(...)):
        return await run(rt.save_settings(body))

    # ---- agent -----------------------------------------------------------
    @app.post("/api/agent/start")
    async def agent_start():
        return await run(rt.start_agent())

    @app.post("/api/agent/stop")
    async def agent_stop():
        return await run(rt.stop_agent())

    @app.post("/api/agent/new-partner")
    async def agent_new_partner():
        return await run(rt.new_partner())

    @app.post("/api/agent/reply")
    async def agent_reply():
        return await run(rt.request_reply())

    @app.post("/api/agent/send")
    async def agent_send(body: SendIn):
        return await run(rt.send_manual(body.text))

    @app.post("/api/agent/approval")
    async def agent_approval(body: ApprovalIn):
        return await run(rt.approval(body.action, body.text))

    @app.post("/api/agent/reset")
    async def agent_reset():
        return await run(rt.reset())

    # ---- static page (mounted last so /api routes win) ---------------------
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app
