"""Phase 5 routes: owner login, the daily FYERS login, and the LIVE gate.

LIVE needs ALL of: MODE=live in .env, owner login configured (password + TOTP), today's FYERS login, agents paused,
kill switch reset, a saved backtest for every enabled strategy agent, and the typed confirmation in the dashboard.
Arming is never remembered: after a restart the firm is back on PAPER."""
from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from firm import audit
from firm.agents.firm import LIVE_CONFIRM, Firm
from firm.auth import COOKIE, Auth
from firm.broker.fyers import FyersBroker, auth_url, exchange_auth_code
from firm.config import settings

router = APIRouter(prefix="/api")


class FyersSession:
    """Today's FYERS access token, in memory only (it is a secret and expires daily)."""

    def __init__(self, app_id: str, secret: str, redirect_uri: str, token: str = ""):
        self.app_id, self.secret, self.redirect_uri = app_id, secret, redirect_uri
        self.token = token
        self.since: datetime | None = datetime.now(UTC) if token else None
        self.states: set[str] = set()
        self.name: str | None = None
        self.last_error: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.secret and self.redirect_uri)

    def info(self) -> dict[str, Any]:
        return {"configured": self.configured, "logged_in": bool(self.token), "since": self.since.isoformat() if self.since else None,
                "name": self.name, "redirect_uri": self.redirect_uri, "app_id": self.app_id, "last_error": self.last_error}


def F(request: Request) -> Firm:
    return request.app.state.firm


def A(request: Request) -> Auth:
    return request.app.state.auth


def S(request: Request) -> FyersSession:
    return request.app.state.fyers


# ---------------------------------------------------------------------------------------------- owner login
class LoginIn(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(default="", max_length=10)


@router.get("/auth/status")
def auth_status(request: Request):
    a = A(request)
    return {"enabled": a.enabled, "logged_in": a.check(request.cookies.get(COOKIE))}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    a = A(request)
    client = request.client.host if request.client else "?"
    try:
        token = a.login(body.password, body.code, client)
    except PermissionError as e:
        with audit.tx(F(request).sf) as s:
            audit.append(s, f"web:{client}", "auth.fail", "auth", "", {"reason": str(e)})
        raise HTTPException(401 if "wrong" in str(e) else 429, str(e)) from None
    with audit.tx(F(request).sf) as s:
        audit.append(s, f"web:{client}", "auth.login", "auth", "", {})
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=settings().cookie_secure,
                        max_age=int(a.ttl), path="/")
    return {"ok": True}


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    A(request).logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


# ---------------------------------------------------------------------------------------------- FYERS daily login
@router.get("/fyers/status")
def fyers_status(request: Request):
    return S(request).info()


@router.get("/fyers/login")
def fyers_login(request: Request):
    fs = S(request)
    if not fs.configured:
        raise HTTPException(400, "set FYERS_APP_ID, FYERS_SECRET_KEY and FYERS_REDIRECT_URI in .env")
    state = secrets.token_urlsafe(16)
    fs.states = {*list(fs.states)[-4:], state}
    return {"url": auth_url(fs.app_id, fs.redirect_uri, state)}


@router.get("/fyers/callback")
async def fyers_callback(request: Request, auth_code: str = "", state: str = "", s: str = "", message: str = ""):
    """FYERS redirects the browser here after the owner logs in (2FA) on fyers.in."""
    fs = S(request)
    if not state or state not in fs.states:
        return RedirectResponse("/live?fyers=error&msg=" + "bad+or+expired+login+link", status_code=303)
    fs.states.discard(state)
    if not auth_code:
        return RedirectResponse("/live?fyers=error&msg=" + (message or "no+auth+code").replace(" ", "+"), status_code=303)
    factory = getattr(request.app.state, "fyers_http", None)
    try:
        token = await run_in_threadpool(exchange_auth_code, fs.app_id, fs.secret, auth_code, factory)
    except Exception as e:                                          # noqa: BLE001
        fs.last_error = str(e)[:300]
        F(request).note("FIRM", "fyers", f"FYERS login failed: {fs.last_error}", level="error")
        return RedirectResponse("/live?fyers=error", status_code=303)
    fs.token, fs.since, fs.last_error = token, datetime.now(UTC), None
    f = F(request)
    f.fyers_app_id, f.fyers_token = fs.app_id, token                 # the live tick feed uses it too
    f.note("FIRM", "fyers", "FYERS login ok: token valid for today")
    return RedirectResponse("/live?fyers=ok", status_code=303)


def _broker(request: Request) -> FyersBroker:
    fs = S(request)
    if not fs.token:
        raise ValueError("log in to FYERS first (today)")
    make = getattr(request.app.state, "fyers_broker_factory", None) or FyersBroker
    return make(fs.app_id, fs.token)


@router.post("/fyers/check")
async def fyers_check(request: Request):
    fs = S(request)
    try:
        b = _broker(request)
        prof = await run_in_threadpool(b.profile)
        fs.name, fs.last_error = prof.get("name") or prof.get("fy_id"), None
        return {"ok": True, "name": fs.name}
    except Exception as e:                                          # noqa: BLE001
        fs.last_error = str(e)[:300]
        raise HTTPException(400, f"FYERS check failed: {fs.last_error}") from None


# ---------------------------------------------------------------------------------------------- the LIVE gate
def _extra_blockers(request: Request) -> list[str]:
    out = []
    if not A(request).enabled:
        out.append("owner login (AUTH_PASSWORD_HASH + AUTH_TOTP_SECRET) is not set up")
    if not S(request).token:
        out.append("FYERS is not logged in today")
    return out


@router.get("/live/status")
def live_status(request: Request):
    f = F(request)
    return {"mode": f.mode, "allow_live": f.allow_live, "live_since": f.live_since.isoformat() if f.live_since else None,
            "blockers": [*_extra_blockers(request), *f.live_blockers()] if f.mode != "live" else [],
            "confirm_phrase": LIVE_CONFIRM, "fyers": S(request).info()}


class ArmIn(BaseModel):
    confirm: str = Field(max_length=100)


class DisarmIn(BaseModel):
    reason: str = Field(default="", max_length=300)


@router.post("/live/arm")
async def live_arm(body: ArmIn, request: Request):
    f = F(request)
    extra = _extra_blockers(request)
    broker = None
    if not extra:
        try:
            broker = _broker(request)
            await run_in_threadpool(broker.profile)               # the token must work right now
        except Exception as e:                                      # noqa: BLE001
            extra.append(f"FYERS token check failed: {str(e)[:200]}")
    if broker is None or extra:
        await run_in_threadpool(lambda: f.arm_live(_Dummy(), body.confirm, by="dashboard", extra_blockers=extra or ["no broker"]))
    return await run_in_threadpool(f.arm_live, broker, body.confirm, "dashboard")


class _Dummy:                                                       # only reached when arm_live will refuse anyway
    live = False
    name = "none"


@router.post("/live/disarm")
async def live_disarm(body: DisarmIn, request: Request):
    return await run_in_threadpool(F(request).disarm_live, "dashboard", body.reason)
