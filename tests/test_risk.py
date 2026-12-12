from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from firm.core.models import Segment, Side, TradeProposal
from firm.risk.rules import AccountState, PositionView, RiskConfig, Verdict, evaluate

IST = ZoneInfo("Asia/Kolkata")
OPEN_TIME = datetime(2026, 12, 9, 11, 0, tzinfo=IST)            # a Wednesday, mid-session


def prop(**kw) -> TradeProposal:
    base = {"symbol": "RELIANCE", "side": Side.BUY, "qty": 10, "entry": 1000.0, "stop_loss": 980.0, "target": 1050.0,
            "rationale": "test", "confidence": 0.6, "agent_id": "ST001"}
    return TradeProposal(**(base | kw))


def state(**kw) -> AccountState:
    return AccountState(**({"now": OPEN_TIME, "ltp": 1000.0} | kw))


CFG = RiskConfig(capital=1_000_000)


def names_failed(d) -> set[str]:
    return {c.name for c in d.checks if not c.ok}


def test_clean_trade_is_auto_approved():
    d = evaluate(prop(), state(), CFG)
    assert d.verdict is Verdict.AUTO_APPROVE
    assert d.notional == 10_000 and d.risk_amount == 200


def test_kill_switch_rejects_even_exits():
    held = {"RELIANCE": PositionView("RELIANCE", 10, 990, 1000)}
    d = evaluate(prop(side=Side.SELL, stop_loss=None, target=None), state(halted=True, positions=held), CFG)
    assert d.verdict is Verdict.REJECT and d.closing
    assert "kill_switch" in names_failed(d)


def test_closing_trade_skips_entry_rules_even_after_loss_limit():
    held = {"RELIANCE": PositionView("RELIANCE", 10, 990, 1000)}
    after_hours = datetime(2026, 12, 9, 15, 20, tzinfo=IST)
    d = evaluate(prop(side=Side.SELL, stop_loss=None, target=None, confidence=0.1),
                 state(positions=held, realized_today=-500_000, now=after_hours), CFG)
    assert d.verdict is Verdict.AUTO_APPROVE and d.closing


def test_live_needs_backtest():
    d = evaluate(prop(), state(live=True, has_backtest=False), CFG)
    assert d.verdict is Verdict.REJECT and "live_needs_backtest" in names_failed(d)
    assert evaluate(prop(), state(live=False, has_backtest=False), CFG).verdict is Verdict.AUTO_APPROVE


def test_price_unknown_rejects():
    d = evaluate(prop(entry=None, stop_loss=None, target=None), state(ltp=None), CFG.model_copy(update={"require_stop_loss": False}))
    assert d.verdict is Verdict.REJECT and "price_known" in names_failed(d)


@pytest.mark.parametrize(("kw", "cfg_kw", "check"), [
    ({"segment": Segment.OPT}, {}, "segment"),
    ({}, {"blocked_symbols": ["reliance"]}, "symbol_blocked"),
    ({}, {"allowed_symbols": ["TCS"]}, "symbol_allowed"),
    ({"segment": Segment.EQ_DELIVERY, "side": Side.SELL, "stop_loss": 1020.0, "target": 950.0}, {}, "delivery_long_only"),
    ({"confidence": 0.2}, {"min_confidence": 0.5}, "confidence_floor"),
    ({"stop_loss": None}, {}, "stop_loss"),
    ({"qty": 300}, {}, "position_size"),                       # ₹3L > 20% of ₹10L
    ({"qty": 150, "stop_loss": 850.0}, {}, "risk_per_trade"),  # ₹22.5k > 2%
])
def test_hard_rules(kw, cfg_kw, check):
    d = evaluate(prop(**kw), state(), CFG.model_copy(update=cfg_kw))
    assert d.verdict is Verdict.REJECT
    assert check in names_failed(d)


def test_stop_on_wrong_side_vs_last_price():
    # the proposal has no entry, so the last price is used; a BUY stop above it is wrong
    d = evaluate(prop(entry=None, stop_loss=1010.0, target=1100.0), state(ltp=1000.0), CFG)
    assert d.verdict is Verdict.REJECT and "stop_side" in names_failed(d)


def test_no_pyramiding():
    held = {"RELIANCE": PositionView("RELIANCE", 10, 990, 1000)}
    d = evaluate(prop(), state(positions=held), CFG)
    assert "no_pyramiding" in names_failed(d)


def test_exposure_and_position_count():
    held = {f"S{i}": PositionView(f"S{i}", 100, 1000, 1000) for i in range(10)}   # 10 x ₹1L
    d = evaluate(prop(), state(positions=held), CFG.model_copy(update={"max_gross_exposure_pct": 100}))
    assert {"open_positions", "gross_exposure"} <= names_failed(d)


def test_trades_per_day_unlimited_by_default_and_optional_cap():
    assert evaluate(prop(), state(trades_today=10_000), CFG).verdict is Verdict.AUTO_APPROVE
    d = evaluate(prop(), state(trades_today=5), CFG.model_copy(update={"max_trades_per_day": 5}))
    assert "trades_per_day" in names_failed(d)


@pytest.mark.parametrize(("now", "ok"), [
    (datetime(2026, 12, 9, 9, 10, tzinfo=IST), False),
    (datetime(2026, 12, 9, 9, 15, tzinfo=IST), True),
    (datetime(2026, 12, 9, 15, 0, tzinfo=IST), True),
    (datetime(2026, 12, 9, 15, 1, tzinfo=IST), False),
    (datetime(2026, 12, 12, 11, 0, tzinfo=IST), False),         # Saturday
])
def test_market_hours(now, ok):
    d = evaluate(prop(), state(now=now), CFG)
    assert (d.verdict is Verdict.AUTO_APPROVE) is ok
    assert evaluate(prop(), state(now=now), CFG.model_copy(update={"enforce_market_hours": False})).verdict is Verdict.AUTO_APPROVE


# ------------------------------------------------------------------ the owner's rules
def test_daily_loss_limit_10pct_low_confidence_rejected():
    d = evaluate(prop(confidence=0.6), state(realized_today=-60_000, unrealized=-40_000), CFG)   # -₹1L = 10%
    assert d.verdict is Verdict.REJECT
    assert "daily_loss_limit" in names_failed(d)


def test_daily_loss_limit_high_confidence_goes_to_owner():
    d = evaluate(prop(confidence=0.85), state(realized_today=-100_000), CFG)
    assert d.verdict is Verdict.NEEDS_HUMAN
    assert any("needs your approval" in r for r in d.reasons)


def test_just_below_loss_limit_is_normal():
    assert evaluate(prop(), state(realized_today=-99_999), CFG).verdict is Verdict.AUTO_APPROVE


def test_profit_target_total_scope():
    st = state(total_pnl=300_000, realized_today=1_000)             # 30% of ₹10L since the start
    assert evaluate(prop(confidence=0.5), st, CFG).verdict is Verdict.REJECT
    assert evaluate(prop(confidence=0.9), st, CFG).verdict is Verdict.NEEDS_HUMAN
    assert evaluate(prop(), state(total_pnl=299_000), CFG).verdict is Verdict.AUTO_APPROVE


def test_profit_target_daily_scope():
    cfg = CFG.model_copy(update={"profit_target_scope": "daily"})
    assert evaluate(prop(confidence=0.9), state(realized_today=300_000, total_pnl=0), cfg).verdict is Verdict.NEEDS_HUMAN
    assert evaluate(prop(), state(realized_today=0, total_pnl=900_000), cfg).verdict is Verdict.AUTO_APPROVE


def test_hard_rule_beats_human_route():
    d = evaluate(prop(confidence=0.9, stop_loss=None), state(realized_today=-200_000), CFG)
    assert d.verdict is Verdict.REJECT


def test_soft_rules():
    assert evaluate(prop(), state(), CFG.model_copy(update={"approve_all": True})).verdict is Verdict.NEEDS_HUMAN
    d = evaluate(prop(), state(), CFG.model_copy(update={"human_above_notional": 5_000}))
    assert d.verdict is Verdict.NEEDS_HUMAN and "big_order" in names_failed(d)


def test_proposal_model_rejects_wrong_side_stop():
    with pytest.raises(ValueError):
        prop(side=Side.SELL, stop_loss=980.0)


def test_deterministic():
    a = evaluate(prop(), state(realized_today=-100_000), CFG)
    b = evaluate(prop(), state(realized_today=-100_000), CFG)
    assert a == b
