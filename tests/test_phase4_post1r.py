"""
Phase 4 Automated Tests — Post-+1R Telemetry, Hard-Gated close-partial & trail-sl,
Deferred 60-min post_exit_mfe_r, and scripts/analyze_exits.py.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.analysis.gold_ai_context import build_gold_ai_context
from src.analysis.gold_position_manager import manage_gold_positions, update_open_position_excursions
from src.analysis.trade_reviewer import update_pending_post_exit_metrics
from src.execution import order_registry
from src.execution.ai_trader_bridge import ai_close_partial, ai_trail_sl
from src.execution.mt5_client import MT5Client
from src.storage.models import Base, OpenPositionTelemetryModel, TradeHistoryModel
from scripts.analyze_exits import analyze_exits, format_exit_report_text


def _make_client_with_pos(
    *,
    ticket: int = 77001,
    direction: str = "BUY",
    volume: float = 0.20,
    open_price: float = 3600.0,
    current_price: float = 3606.0,
    sl: float = 3595.0,
    tp: float = 3610.0,
    symbol: str = "XAUUSDc",
) -> MT5Client:
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 160219615, "currency": "USC", "balance": 3420.0, "is_demo": False}
    cli.simulated_symbol_info[symbol] = {
        "trade_tick_value": 0.1,
        "trade_tick_size": 0.001,
        "trade_contract_size": 1.0,
        "volume_min": 0.01,
        "volume_max": 200.0,
        "volume_step": 0.01,
        "balance": 3420.0,
        "currency": "USC",
        "is_cent": True,
        "is_demo": False,
    }
    cli.simulated_positions = [{
        "ticket": ticket,
        "symbol": symbol,
        "direction": direction,
        "volume": volume,
        "open_price": open_price,
        "current_price": current_price,
        "sl": sl,
        "tp": tp,
    }]
    return cli


def test_watchdog_tracks_mfe_mae_delta_only_and_preserves_auto_be(tmp_path: Path):
    db_path = tmp_path / "watchdog_mfe.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = SessionCls()

    cli = _make_client_with_pos(open_price=3600.0, current_price=3598.0, sl=3595.0, tp=3610.0)

    # Round 1: drawdown -0.4R -> writes initial row (mae_r=0.4, mfe_r=0.0)
    res1 = manage_gold_positions(client=cli, db_session=db)
    assert res1["excursions"][77001]["db_written"] is True
    assert res1["excursions"][77001]["mae_r"] == pytest.approx(0.4, abs=1e-2)
    assert res1["excursions"][77001]["mfe_r"] == pytest.approx(0.0, abs=1e-2)

    # Round 2: same price -> NO DB write (delta-only I/O optimization)
    res2 = manage_gold_positions(client=cli, db_session=db)
    assert res2["excursions"][77001]["db_written"] is False

    # Round 3: price rallies to +1.2R (3606.0) -> writes new mfe_r=1.2 AND triggers Auto BE +1.0R unchanged
    cli.simulated_positions[0]["current_price"] = 3606.0
    res3 = manage_gold_positions(client=cli, db_session=db)
    assert res3["excursions"][77001]["db_written"] is True
    assert res3["excursions"][77001]["mfe_r"] == pytest.approx(1.2, abs=1e-2)
    assert res3["excursions"][77001]["mae_r"] == pytest.approx(0.4, abs=1e-2)
    # Auto BE +1.0R moved SL above entry
    assert cli.simulated_positions[0]["sl"] > 3600.0
    assert any("Break-Even" in a for a in res3["actions_taken"])

    # Round 4: price pulls back to 3603.0 (+0.6R) -> mfe_r stays 1.2 (peak preserved), no DB write
    cli.simulated_positions[0]["current_price"] = 3603.0
    res4 = manage_gold_positions(client=cli, db_session=db)
    assert res4["excursions"][77001]["db_written"] is False
    assert res4["excursions"][77001]["mfe_r"] == pytest.approx(1.2, abs=1e-2)
    assert res4["excursions"][77001]["floating_r_multiple"] == pytest.approx(0.6, abs=1e-2)
    db.close()


def test_context_portfolio_state_includes_floating_r_mfe_mae():
    cli = _make_client_with_pos(open_price=3600.0, current_price=3604.0, sl=3595.0, tp=3610.0)
    setup = {
        "mt5_symbol": "XAUUSDc",
        "current_price": 3604.0,
        "current_atr": 3.0,
        "live_bar_range": 1.0,
        "spread": 0.20,
        "status": "WAITING_FOR_ZONE",
        "demand_zones": [],
        "supply_zones": [],
    }
    fake_exc = {77001: {"floating_r_multiple": 0.8, "mfe_r": 1.25, "mae_r": 0.3, "initial_sl": 3595.0, "db_written": False}}
    with patch("src.analysis.gold_ai_context.is_news_blackout", return_value=(False, "Normal")), \
            patch("src.analysis.gold_ai_context.is_rollover_blackout", return_value=(False, "Normal")), \
            patch("src.analysis.gold_position_manager.update_open_position_excursions", return_value=fake_exc):
        ctx = build_gold_ai_context(include_chart=False, client=cli, setup_override=setup, bars_override={"H1": [], "M15": [], "M5": []})

    pos = ctx["portfolio_state"]["open_gold_positions"][0]
    assert pos["floating_r_multiple"] == 0.8
    assert pos["mfe_r"] == 1.25
    assert pos["mae_r"] == 0.3


def test_close_partial_hard_gates(tmp_path: Path):
    audit_file = tmp_path / "order_audit.jsonl"
    cli = _make_client_with_pos(volume=0.20)

    with patch.object(order_registry, "AUDIT_PATH", audit_file):
        # 1. Rejects missing reason
        r_no_reason = ai_close_partial(77001, 0.5, reason="", client=cli)
        assert r_no_reason["success"] is False
        assert r_no_reason["code"] == "MISSING_REASON"

        # 2. Rejects invalid fraction
        r_bad_frac = ai_close_partial(77001, 1.0, reason="bad", client=cli)
        assert r_bad_frac["success"] is False
        assert r_bad_frac["code"] == "INVALID_FRACTION"

        # 3. Valid 50% partial close on 0.20 -> closes 0.10, leaves 0.10
        r_ok = ai_close_partial(77001, 0.5, reason="Take 50% profit at +1.2R resistance", client=cli)
        assert r_ok["success"] is True
        assert r_ok["closed_volume"] == pytest.approx(0.10, abs=1e-6)
        assert r_ok["remaining_volume"] == pytest.approx(0.10, abs=1e-6)
        assert cli.simulated_positions[0]["volume"] == pytest.approx(0.10, abs=1e-6)

        # 4. Rejects Demo 0.01 lot partial close (remaining < volume_min)
        cli_demo = _make_client_with_pos(ticket=77002, volume=0.01, symbol="XAUUSDm")
        r_demo = ai_close_partial(77002, 0.5, reason="Try partial on 0.01", client=cli_demo)
        assert r_demo["success"] is False
        assert r_demo["code"] in ("REJECTED_PARTIAL_BELOW_MIN_LOT", "REJECTED_REMAINING_BELOW_MIN_LOT")

        # 5. Rejects when no position is open
        cli_empty = _make_client_with_pos(volume=0.20)
        cli_empty.simulated_positions = []
        r_empty = ai_close_partial(77001, 0.5, reason="No position", client=cli_empty)
        assert r_empty["success"] is False
        assert r_empty["code"] == "NO_OPEN_POSITION"


def test_trail_sl_hard_gates_buy_and_sell(tmp_path: Path):
    audit_file = tmp_path / "order_audit.jsonl"

    # BUY position: open=3600, curr=3606, sl=3595, spread=0.20 -> min_gap = 0.35 -> max valid SL = 3605.65
    cli_buy = _make_client_with_pos(direction="BUY", open_price=3600.0, current_price=3606.0, sl=3595.0, tp=3615.0)
    with patch.object(order_registry, "AUDIT_PATH", audit_file):
        # Reject backward SL
        r_back = ai_trail_sl(77001, 3594.0, reason="Try widen", client=cli_buy, spread_override=0.20)
        assert r_back["success"] is False and r_back["code"] == "REJECTED_SL_BACKWARD"

        # Reject wrong side of price
        r_wrong = ai_trail_sl(77001, 3607.0, reason="Above price", client=cli_buy, spread_override=0.20)
        assert r_wrong["success"] is False and r_wrong["code"] == "REJECTED_SL_WRONG_SIDE"

        # Reject too close (< spread 0.20 + 0.15 = 0.35)
        r_close = ai_trail_sl(77001, 3605.80, reason="Too tight", client=cli_buy, spread_override=0.20)
        assert r_close["success"] is False and r_close["code"] == "REJECTED_SL_TOO_CLOSE"

        # Accept profitable trail SL with adequate buffer
        r_ok = ai_trail_sl(77001, 3602.50, reason="Trail below M5 higher low", client=cli_buy, spread_override=0.20)
        assert r_ok["success"] is True
        assert cli_buy.simulated_positions[0]["sl"] == 3602.50

    # SELL position: open=3610, curr=3604, sl=3615, spread=0.20 -> min_gap = 0.35 -> min valid SL = 3604.35
    cli_sell = _make_client_with_pos(ticket=77003, direction="SELL", open_price=3610.0, current_price=3604.0, sl=3615.0, tp=3595.0)
    with patch.object(order_registry, "AUDIT_PATH", audit_file):
        r_s_back = ai_trail_sl(77003, 3616.0, reason="Try widen", client=cli_sell, spread_override=0.20)
        assert r_s_back["success"] is False and r_s_back["code"] == "REJECTED_SL_BACKWARD"

        r_s_close = ai_trail_sl(77003, 3604.20, reason="Too tight", client=cli_sell, spread_override=0.20)
        assert r_s_close["success"] is False and r_s_close["code"] == "REJECTED_SL_TOO_CLOSE"

        r_s_ok = ai_trail_sl(77003, 3607.00, reason="Trail above M5 lower high", client=cli_sell, spread_override=0.20)
        assert r_s_ok["success"] is True
        assert cli_sell.simulated_positions[0]["sl"] == 3607.00


def test_deferred_post_exit_mfe_r_updater(tmp_path: Path):
    db_path = tmp_path / "post_exit.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = SessionCls()

    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    # Trade 1 closed 90 min ago -> eligible
    db.add(TradeHistoryModel(
        ticket=8801, account_login="434552387", symbol="XAUUSDm", direction="BUY", volume=0.01,
        entry_price=3600.0, close_price=3600.2, sl_price=3595.0, tp_price=3610.0,
        profit_usd=0.2, profit_thb=7.0, outcome="BREAKEVEN", exit_reason="BE",
        open_time=now - timedelta(minutes=120), close_time=now - timedelta(minutes=90),
    ))
    # Trade 2 closed only 15 min ago -> NOT yet eligible (must wait 60m)
    db.add(TradeHistoryModel(
        ticket=8802, account_login="434552387", symbol="XAUUSDm", direction="BUY", volume=0.01,
        entry_price=3600.0, close_price=3600.2, sl_price=3595.0, tp_price=3610.0,
        profit_usd=0.2, profit_thb=7.0, outcome="BREAKEVEN", exit_reason="BE",
        open_time=now - timedelta(minutes=30), close_time=now - timedelta(minutes=15),
    ))
    db.commit()

    def mock_m1(symbol, dt_from, dt_to):
        return [
            {"time": dt_from.timestamp(), "open": 3600.2, "high": 3611.2, "low": 3599.5, "close": 3610.5},
        ]

    res = update_pending_post_exit_metrics(db=db, rates_provider=mock_m1, now_utc=now)
    assert res["updated"] == 1
    assert res["skipped_too_recent"] == 1

    r1 = db.query(TradeHistoryModel).filter_by(ticket=8801).first()
    r2 = db.query(TradeHistoryModel).filter_by(ticket=8802).first()
    # (3611.2 - 3600.2) / 5.0 = 2.2R
    assert r1.post_exit_mfe_r == pytest.approx(2.2, abs=1e-3)
    assert r2.post_exit_mfe_r is None
    db.close()


def test_analyze_exits_report_and_low_sample_warning(tmp_path: Path):
    db_path = tmp_path / "exits.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = SessionCls()

    now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    sample_trades = [
        # BE trade that continued to TP (post_exit_mfe_r 2.4 >= planned_rr 2.0)
        dict(ticket=1, symbol="XAUUSDc", direction="BUY", volume=0.12, entry_price=3600, close_price=3600.2,
             sl_price=3595, tp_price=3610, planned_rr=2.0, profit_usd=0.02, profit_thb=0.7,
             r_multiple=0.04, mfe_r=1.3, mae_r=0.2, post_exit_mfe_r=2.4, outcome="BREAKEVEN", exit_reason="BE", close_time=now),
        # BE trade that did NOT reach TP (post_exit_mfe_r 0.6 < 2.0)
        dict(ticket=2, symbol="XAUUSDc", direction="BUY", volume=0.12, entry_price=3600, close_price=3600.1,
             sl_price=3595, tp_price=3610, planned_rr=2.0, profit_usd=0.01, profit_thb=0.35,
             r_multiple=0.02, mfe_r=1.1, mae_r=0.1, post_exit_mfe_r=0.6, outcome="BREAKEVEN", exit_reason="BE", close_time=now),
        # LOSS trade
        dict(ticket=3, symbol="XAUUSDc", direction="SELL", volume=0.12, entry_price=3610, close_price=3615,
             sl_price=3615, tp_price=3600, planned_rr=2.0, profit_usd=-0.60, profit_thb=-21.0,
             r_multiple=-1.0, mfe_r=0.45, mae_r=1.0, post_exit_mfe_r=0.2, outcome="LOSS", exit_reason="SL", close_time=now),
        # WIN trade
        dict(ticket=4, symbol="XAUUSDc", direction="BUY", volume=0.12, entry_price=3600, close_price=3610,
             sl_price=3595, tp_price=3610, planned_rr=2.0, profit_usd=1.20, profit_thb=42.0,
             r_multiple=2.0, mfe_r=2.1, mae_r=0.3, post_exit_mfe_r=0.5, outcome="WIN", exit_reason="TP", close_time=now),
    ]
    for t in sample_trades:
        db.add(TradeHistoryModel(**t))
    db.commit()
    db.close()

    rep = analyze_exits(db_path=db_path, symbol_filter="XAU")
    assert rep["low_sample_warning"] is True
    assert "30" in rep["warning_message"]
    assert rep["be_continuation"]["total_be_trades"] == 2
    assert rep["be_continuation"]["reached_original_tp_count"] == 1
    assert rep["be_continuation"]["reached_original_tp_pct"] == 50.0
    assert rep["mfe_r_distribution"]["loss_trades"]["count"] == 1
    assert rep["mfe_r_distribution"]["be_trades"]["count"] == 2

    sim = rep["exit_simulation"]
    assert sim["sample_count"] == 4
    assert sim["strategies"]["baseline_actual"]["total_r"] == pytest.approx(1.06, abs=1e-3)
    # Partial 50% @ +1R + BE rest: t1=0.52, t2=0.51, t3=-1.0, t4=1.5 -> total = 1.53R
    assert sim["strategies"]["partial_50_at_1r_be_rest"]["total_r"] == pytest.approx(1.53, abs=1e-3)

    txt = format_exit_report_text(rep)
    assert "WARNING" in txt
    assert "partial_50_at_1r_be_rest" in txt
