"""Database tables. Postgres in Docker, SQLite for local dev/tests; the same models work on both.
Phase 2: strategies, versions, backtest runs, trades. Phase 3: agents, proposals, risk decisions, approvals, orders,
fills, settings, agent events, kill-switch events and the hash-chained audit log."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

Json = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class StrategyRow(Base):
    __tablename__ = "strategies"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="upload")          # upload | builtin
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    versions: Mapped[list[StrategyVersion]] = relationship(back_populates="strategy", order_by="StrategyVersion.version")


class StrategyVersion(Base):
    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("strategy_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    code_sha256: Mapped[str] = mapped_column(String(64), index=True)
    code_text: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    param_grid: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    validated_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    strategy: Mapped[StrategyRow] = relationship(back_populates="versions")


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_version_id: Mapped[int] = mapped_column(ForeignKey("strategy_versions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="single")         # single | grid | walkforward
    label: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued")       # queued | running | done | failed
    error: Mapped[str | None] = mapped_column(Text, default=None)
    data_source: Mapped[str] = mapped_column(String(20))
    config: Mapped[dict[str, Any]] = mapped_column(Json)                   # full BacktestConfig incl. charges + params
    request: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)     # grid / walk-forward settings
    metrics: Mapped[dict[str, Any] | None] = mapped_column(Json, default=None)
    result: Mapped[dict[str, Any] | None] = mapped_column(Json, default=None)  # curves, monthly, grid rows, windows, logs
    charges_version: Mapped[str] = mapped_column(String(40), default="")
    duration_s: Mapped[float | None] = mapped_column(Float, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    version: Mapped[StrategyVersion] = relationship()


class BacktestTrade(Base):
    __tablename__ = "backtest_trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(5))
    qty: Mapped[int] = mapped_column(Integer)
    entry_ts: Mapped[str] = mapped_column(String(40))
    entry_px: Mapped[float] = mapped_column(Float)
    exit_ts: Mapped[str] = mapped_column(String(40))
    exit_px: Mapped[float] = mapped_column(Float)
    exit_reason: Mapped[str] = mapped_column(String(20))
    entry_reason: Mapped[str] = mapped_column(String(300), default="")
    stop_loss: Mapped[float | None] = mapped_column(Float, default=None)
    target: Mapped[float | None] = mapped_column(Float, default=None)
    bars_held: Mapped[int] = mapped_column(Integer, default=0)
    gross_pnl: Mapped[float] = mapped_column(Float)
    charges: Mapped[float] = mapped_column(Float)
    net_pnl: Mapped[float] = mapped_column(Float)
    return_pct: Mapped[float] = mapped_column(Float)
    mae_pct: Mapped[float] = mapped_column(Float)
    mfe_pct: Mapped[float] = mapped_column(Float)


# ================================================================================================ Phase 3
class SettingRow(Base):
    """Small key/value store: risk_config, halted (kill switch), live_confirmed."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[Any] = mapped_column(Json)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AgentRow(Base):
    __tablename__ = "agents"
    id: Mapped[str] = mapped_column(String(20), primary_key=True)            # also the broker order tag
    kind: Mapped[str] = mapped_column(String(20))                             # strategy | research
    name: Mapped[str] = mapped_column(String(120))
    strategy_version_id: Mapped[int | None] = mapped_column(ForeignKey("strategy_versions.id"), default=None)
    backtest_run_id: Mapped[int | None] = mapped_column(ForeignKey("backtest_runs.id"), default=None)
    config: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)        # symbols, timeframe, sizing, params...
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="stopped")        # stopped | running | error
    last_run_at: Mapped[datetime | None] = mapped_column(default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ProposalRow(Base):
    __tablename__ = "proposals"
    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(20), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(5))
    qty: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(Json)                     # the full TradeProposal
    ltp: Mapped[float | None] = mapped_column(Float, default=None)
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)
    # new | rejected | needs_human | approved | expired | executed | failed
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class RiskDecisionRow(Base):
    __tablename__ = "risk_decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id"), index=True)
    verdict: Mapped[str] = mapped_column(String(15))
    reasons: Mapped[list[str]] = mapped_column(Json)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(Json)
    state: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)         # account snapshot used for the decision
    config: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)        # risk config used
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ApprovalRow(Base):
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id"), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="PENDING", index=True)  # PENDING|APPROVED|REJECTED|EXPIRED
    reasons: Mapped[list[str]] = mapped_column(Json, default=list)
    expires_at: Mapped[datetime] = mapped_column()
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    decided_by: Mapped[str | None] = mapped_column(String(30), default=None)  # dashboard | telegram | system
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class OrderRow(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(String(40), unique=True)           # idempotency key
    proposal_id: Mapped[int | None] = mapped_column(ForeignKey("proposals.id"), default=None, index=True)
    agent_id: Mapped[str] = mapped_column(String(20), index=True)
    broker: Mapped[str] = mapped_column(String(20))
    broker_order_id: Mapped[str | None] = mapped_column(String(40), default=None, index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(5))
    qty: Mapped[int] = mapped_column(Integer)
    order_type: Mapped[str] = mapped_column(String(10))
    segment: Mapped[str] = mapped_column(String(20))
    tag: Mapped[str] = mapped_column(String(20))
    limit_price: Mapped[float | None] = mapped_column(Float, default=None)
    trigger_price: Mapped[float | None] = mapped_column(Float, default=None)
    status: Mapped[str] = mapped_column(String(12), default="NEW", index=True)
    filled_qty: Mapped[int] = mapped_column(Integer, default=0)
    avg_price: Mapped[float | None] = mapped_column(Float, default=None)
    message: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    purpose: Mapped[str] = mapped_column(String(12), default="entry")         # entry | stop | target | exit | killswitch
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class FillRow(Base):
    __tablename__ = "fills"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), default=None, index=True)
    broker_order_id: Mapped[str] = mapped_column(String(40))
    agent_id: Mapped[str] = mapped_column(String(20), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(5))
    qty: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    charges: Mapped[float] = mapped_column(Float, default=0.0)
    segment: Mapped[str] = mapped_column(String(20), default="EQ_INTRADAY")
    ts: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class AgentEvent(Base):
    """Activity feed: every agent decision, in plain words."""
    __tablename__ = "agent_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    agent_id: Mapped[str] = mapped_column(String(20), index=True)
    level: Mapped[str] = mapped_column(String(8), default="info")             # info | warn | error
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)


class KillSwitchEvent(Base):
    __tablename__ = "kill_switch_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow)
    action: Mapped[str] = mapped_column(String(10))                           # ACTIVATE | RESET
    by: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)


class AuditLog(Base):
    """Append-only, hash-chained: each row's hash covers the previous row's hash, so any edit or deletion is
    detectable with firm.audit.verify()."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(40), index=True)
    entity: Mapped[str] = mapped_column(String(30), default="")
    entity_id: Mapped[str] = mapped_column(String(40), default="")
    data: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


def make_session_factory(url: str, create: bool = True):
    """create=True: create missing tables directly (tests, quick dev). The API runs Alembic migrations instead."""
    kw: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kw)
    if create:
        Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
