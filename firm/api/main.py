"""FastAPI service for the AI Firm dashboard.  Run:  uvicorn firm.api.main:app --port 8000
Phase 2: strategies, data, backtests, optimisation, comparison. (Auth arrives with the live dashboard in Phase 4/5;
until then keep this bound to localhost / the Docker network.)"""
from __future__ import annotations

import csv
import io
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from firm.agents.firm import Firm
from firm.auth import Auth, AuthMiddleware
from firm.backtest.engine import BacktestConfig
from firm.backtest.optimize import OBJECTIVES, combos
from firm.bus import EventBus
from firm.config import settings
from firm.core.charges import default_config
from firm.core.models import Timeframe
from firm.data import providers as P
from firm.db.models import make_session_factory

from .firm_routes import router as firm_router
from .live_routes import FyersSession
from .live_routes import router as live_router
from .service import Services

log = logging.getLogger("firm.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    st = settings()
    P.DATA_DIR.mkdir(parents=True, exist_ok=True)
    from firm.db.migrate import upgrade
    if st.database_url.startswith("sqlite"):
        Path(st.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    await run_in_threadpool(upgrade, st.database_url)               # Alembic: schema changes never lose data
    app.state.svc = Services(make_session_factory(st.database_url, create=False))
    await run_in_threadpool(app.state.svc.seed_builtins)
    app.state.firm = Firm(app.state.svc.sf, EventBus.connect(st.redis_url), mode="paper", claude_model=st.claude_model,
                          anthropic_api_key=st.anthropic_api_key, fyers_app_id=st.fyers_app_id,
                          fyers_access_token=st.fyers_access_token, allow_live=st.mode == "live")
    app.state.auth = Auth(st.auth_password_hash, st.auth_totp_secret, st.session_hours)
    app.state.fyers = FyersSession(st.fyers_app_id, st.fyers_secret_key, st.fyers_redirect_uri, st.fyers_access_token)
    if not app.state.auth.enabled:
        log.warning("owner login is OFF (no AUTH_PASSWORD_HASH): keep the API on localhost; LIVE cannot be armed")
    if st.mode == "live":
        log.warning("MODE=live: live trading can be armed from the dashboard (starts on PAPER until you confirm)")
    app.state.firm.start_housekeeper(reconcile_every_s=st.reconcile_interval_s)
    app.state.telegram = None
    if st.telegram_bot_token and st.telegram_chat_id:
        from firm.notify.telegram import TelegramBot
        app.state.telegram = TelegramBot(app.state.firm, st.telegram_bot_token, st.telegram_chat_id,
                                         st.telegram_allowed_user_ids or None, notify_fills=st.telegram_notify_fills)
        app.state.telegram.start()
    yield
    if app.state.telegram:
        app.state.telegram.stop()
    app.state.firm.stop_housekeeper()
    app.state.firm.stop(by="system", reason="API shutting down")
    app.state.svc.pool.shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="AI Firm API", version="0.5.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings().cors_origins, allow_methods=["*"], allow_headers=["*"])
app.include_router(firm_router)
app.include_router(live_router)
app.add_middleware(AuthMiddleware, auth_getter=lambda scope: getattr(scope["app"].state, "auth", None))


def svc(request: Request) -> Services:
    return request.app.state.svc


@app.exception_handler(KeyError)
async def _not_found(_: Request, e: KeyError):
    return JSONResponse({"detail": str(e).strip("'\"")}, status_code=404)


@app.exception_handler(ValueError)
async def _bad(_: Request, e: ValueError):
    return JSONResponse({"detail": str(e)}, status_code=400)


# ---------------------------------------------------------------------------------------------- meta
@app.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    firm = getattr(request.app.state, "firm", None)
    return {"ok": True, "mode": firm.mode if firm else "paper", "requested_mode": settings().mode, "version": app.version}


@app.get("/api/charges/defaults")
def charges_defaults() -> dict[str, Any]:
    return default_config().model_dump(mode="json")


# ---------------------------------------------------------------------------------------------- strategies
class CodeIn(BaseModel):
    code: str = Field(max_length=100_000)


class StrategyIn(CodeIn):
    name: str = Field(min_length=1, max_length=120)


@app.get("/api/strategies")
def list_strategies(request: Request):
    return svc(request).list_strategies()


@app.get("/api/strategies/template")
def template() -> dict[str, str]:
    from .service import BUILTINS
    return {"code": BUILTINS["Template: close above SMA"].read_text()}


@app.get("/api/strategies/{sid}")
def get_strategy(sid: int, request: Request):
    return svc(request).get_strategy(sid)


@app.post("/api/strategies/validate")
async def validate(body: CodeIn, request: Request):
    return await run_in_threadpool(svc(request).inspect, body.code)


@app.post("/api/strategies")
async def save_strategy(body: StrategyIn, request: Request):
    r = await run_in_threadpool(svc(request).save_strategy, body.name, body.code)
    return r if r.get("ok") else JSONResponse(r, status_code=422)


@app.post("/api/strategies/upload")
async def upload_strategy(request: Request, name: str = Form(...), file: UploadFile = File(...)):
    raw = await file.read(100_001)
    if len(raw) > 100_000:
        raise HTTPException(413, "file larger than 100 KB")
    try:
        code = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise HTTPException(400, "the file must be UTF-8 Python source") from e
    r = await run_in_threadpool(svc(request).save_strategy, name, code)
    return r if r.get("ok") else JSONResponse(r, status_code=422)


# ---------------------------------------------------------------------------------------------- data
@app.get("/api/data/sources")
def sources() -> list[dict[str, str]]:
    return [
        {"id": "sample", "label": "Sample (synthetic, for demos only)", "note": "Deterministic random prices. Not real data."},
        {"id": "csv", "label": "My CSV uploads", "note": "datetime/date, open, high, low, close, volume"},
        {"id": "yahoo", "label": "Yahoo Finance (free, delayed)", "note": "5m: ~60 days, 60m: ~2 years, 1d: ~5 years"},
        {"id": "fyers", "label": "FYERS API", "note": "needs FYERS_APP_ID and FYERS_ACCESS_TOKEN in .env"},
    ]


@app.get("/api/data/symbols")
def cached_symbols(source: str | None = None):
    return P.cached_symbols(source)


@app.post("/api/data/csv")
async def upload_csv(symbol: str = Form(...), timeframe: Timeframe = Form(...), file: UploadFile = File(...)):
    raw = await file.read(50_000_001)
    if len(raw) > 50_000_000:
        raise HTTPException(413, "CSV larger than 50 MB")
    sym = symbol.strip().upper()
    if not sym or len(sym) > 40:
        raise HTTPException(400, "symbol is required")
    df = await run_in_threadpool(P.CsvProvider.ingest, sym, timeframe, raw)
    return {"symbol": sym, "timeframe": timeframe.value, "rows": len(df), "from": df.index[0].isoformat(), "to": df.index[-1].isoformat()}


# ---------------------------------------------------------------------------------------------- backtests
class RunIn(BaseModel):
    strategy_version_id: int
    source: Literal["sample", "csv", "yahoo", "fyers"] = "sample"
    config: BacktestConfig
    label: str = ""


class OptimizeIn(RunIn):
    grid: dict[str, list[Any]]
    objective: Literal[OBJECTIVES] = "sharpe"                       # type: ignore[valid-type]
    max_combos: int = Field(default=200, ge=1, le=1000)
    walkforward: dict[str, Any] | None = None                        # {is_months, oos_months, anchored, min_trades}


@app.post("/api/backtests", status_code=202)
def create_run(body: RunIn, request: Request):
    return {"id": svc(request).submit(body.strategy_version_id, body.source, body.config, label=body.label)}


@app.post("/api/optimize", status_code=202)
def create_optimize(body: OptimizeIn, request: Request):
    n = len(combos(body.grid, body.max_combos))
    kind = "walkforward" if body.walkforward else "grid"
    req = {"grid": body.grid, "objective": body.objective, "max_combos": body.max_combos, "walkforward": body.walkforward, "combinations": n}
    return {"id": svc(request).submit(body.strategy_version_id, body.source, body.config, kind, req, body.label), "combinations": n}


@app.get("/api/backtests")
def list_runs(request: Request, limit: int = Query(200, le=1000)):
    return svc(request).list_runs(limit)


@app.get("/api/backtests/{rid}")
def get_run(rid: int, request: Request):
    return svc(request).get_run(rid)


@app.get("/api/backtests/{rid}/trades")
def run_trades(rid: int, request: Request):
    return svc(request).trades(rid)


@app.get("/api/backtests/{rid}/trades.csv")
def run_trades_csv(rid: int, request: Request):
    rows = svc(request).trades(rid)
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="backtest-{rid}-trades.csv"'})


@app.get("/api/backtests/{rid}/candles")
async def run_candles(rid: int, symbol: str, request: Request):
    return await run_in_threadpool(svc(request).candles, rid, symbol)


@app.get("/api/compare")
def compare(request: Request, ids: str = Query(..., description="comma-separated run ids")):
    try:
        wanted = [int(x) for x in ids.split(",") if x.strip()][:8]
    except ValueError as e:
        raise HTTPException(400, "ids must be integers") from e
    out = []
    for rid in wanted:
        r = svc(request).get_run(rid)
        res = r.get("result") or {}
        out.append({k: r[k] for k in ("id", "kind", "label", "status", "strategy", "config", "metrics", "data_source")}
                   | {"equity": res.get("equity", [])})
    return out
