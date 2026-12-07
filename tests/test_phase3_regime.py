"""
Phase 3 Automated Tests — Quantitative Regime Filter (Advisory Mode).
Covers:
- ADX(14) and Choppiness Index(14) cross-checked against independent pandas/numpy reference (<= 0.5 diff)
- Strict No-Look-Ahead Bias (is_confirmed=False bar must have zero effect)
- TREND / RANGE_CHOP / TRANSITION classification
- build_gold_ai_context() includes 'regime' block
- Advisory mode (regime_enforcement='off') NEVER blocks RANGE_CHOP orders, logs warning, and records regime to audit
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from config.settings import settings
from src.analysis.gold_ai_context import build_gold_ai_context
from src.analysis.regime import evaluate_gold_regime
from src.analysis.regime_math import calc_adx, calc_choppiness, classify_regime_label
from src.data.base import Bar, DataStatus, SessionType, TimeFrame
from src.execution import order_registry
from src.execution.ai_trader_bridge import _AI_LIMIT_RENEWALS, ai_place_limit, ai_place_market
from src.execution.mt5_client import MT5Client


def _pandas_ref_adx(df: pd.DataFrame, period: int = 14) -> float:
    """Independent pandas/numpy reference implementation of Wilder's ADX(14)."""
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float)

    prev_close = np.roll(close, 1)
    prev_high = np.roll(high, 1)
    prev_low = np.roll(low, 1)

    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))[1:]
    up = (high - prev_high)[1:]
    dn = (prev_low - low)[1:]
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)

    # Wilder RMA via recursive smoothing
    tr_s = np.empty(len(tr) - period + 1)
    p_s = np.empty(len(tr) - period + 1)
    m_s = np.empty(len(tr) - period + 1)
    tr_s[0] = tr[:period].sum()
    p_s[0] = pdm[:period].sum()
    m_s[0] = mdm[:period].sum()
    for i in range(1, len(tr_s)):
        tr_s[i] = tr_s[i - 1] - tr_s[i - 1] / period + tr[period - 1 + i]
        p_s[i] = p_s[i - 1] - p_s[i - 1] / period + pdm[period - 1 + i]
        m_s[i] = m_s[i - 1] - m_s[i - 1] / period + mdm[period - 1 + i]

    pdi = 100.0 * p_s / np.where(tr_s == 0, 1.0, tr_s)
    mdi = 100.0 * m_s / np.where(tr_s == 0, 1.0, tr_s)
    dx = 100.0 * np.abs(pdi - mdi) / np.where((pdi + mdi) == 0, 1.0, pdi + mdi)

    adx = dx[:period].mean()
    for v in dx[period:]:
        adx = (adx * (period - 1) + v) / period
    return float(adx)


def _pandas_ref_chop(df: pd.DataFrame, period: int = 14) -> float:
    """Independent pandas/numpy reference implementation of Choppiness Index(14)."""
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift(1)).abs(),
            (df["low"] - df["close"].shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    tr_sum = tr.iloc[-period:].sum()
    hh = df["high"].iloc[-period:].max()
    ll = df["low"].iloc[-period:].min()
    return float(100.0 * np.log10(tr_sum / (hh - ll)) / np.log10(period))


def _make_bar_series(mode: str, count: int = 120, tf: TimeFrame = TimeFrame.M15, include_unconfirmed_spike: bool = False):
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    step_min = 15 if tf == TimeFrame.M15 else 60
    bars = []
    px = 3600.0
    for i in range(count):
        if mode == "uptrend":
            delta = 1.6 + (0.4 if i % 3 == 0 else -0.1)
            wick = 0.6
        elif mode == "downtrend":
            delta = -1.5 + (-0.3 if i % 4 == 0 else 0.1)
            wick = 0.6
        else:  # chop
            delta = 1.8 if i % 2 == 0 else -1.8
            wick = 1.4
        o = px
        c = px + delta
        h = max(o, c) + wick
        l = min(o, c) - wick
        ot = t0 + timedelta(minutes=i * step_min)
        bars.append(
            Bar(
                symbol="XAUUSDc",
                timeframe=tf,
                open_time=ot,
                close_time=ot + timedelta(minutes=step_min),
                open=o,
                high=h,
                low=l,
                close=c,
                volume=100.0,
                is_confirmed=True,
                status=DataStatus.SIMULATION,
                session=SessionType.REGULAR,
            )
        )
        px = c

    if include_unconfirmed_spike:
        ot = t0 + timedelta(minutes=count * step_min)
        bars.append(
            Bar(
                symbol="XAUUSDc",
                timeframe=tf,
                open_time=ot,
                close_time=ot + timedelta(minutes=step_min),
                open=px,
                high=px + 150.0,
                low=px - 150.0,
                close=px + 120.0,
                volume=9999.0,
                is_confirmed=False,  # LIVE UNCLOSED BAR
                status=DataStatus.SIMULATION,
                session=SessionType.REGULAR,
            )
        )
    return bars


@pytest.mark.parametrize("mode", ["uptrend", "downtrend", "chop"])
def test_adx_and_chop_match_pandas_reference_within_0_5(mode):
    bars = _make_bar_series(mode, count=120, tf=TimeFrame.M15)
    df = pd.DataFrame([{"high": b.high, "low": b.low, "close": b.close} for b in bars])

    adx_val = calc_adx(df["high"].tolist(), df["low"].tolist(), df["close"].tolist(), period=14)
    chop_val = calc_choppiness(df["high"].tolist(), df["low"].tolist(), df["close"].tolist(), period=14)

    ref_adx = _pandas_ref_adx(df, period=14)
    ref_chop = _pandas_ref_chop(df, period=14)

    assert adx_val is not None and abs(adx_val - ref_adx) <= 0.5
    assert chop_val is not None and abs(chop_val - ref_chop) <= 0.5


def test_regime_strictly_ignores_unconfirmed_live_bar():
    m15_closed = _make_bar_series("uptrend", count=120, tf=TimeFrame.M15, include_unconfirmed_spike=False)
    h1_closed = _make_bar_series("uptrend", count=60, tf=TimeFrame.H1, include_unconfirmed_spike=False)
    m15_with_live = _make_bar_series("uptrend", count=120, tf=TimeFrame.M15, include_unconfirmed_spike=True)
    h1_with_live = _make_bar_series("uptrend", count=60, tf=TimeFrame.H1, include_unconfirmed_spike=True)

    r_clean = evaluate_gold_regime(m15_closed, h1_closed)
    r_live = evaluate_gold_regime(m15_with_live, h1_with_live)

    assert r_clean == r_live
    assert r_clean["closed_bars_used"] == {"m15": 120, "h1": 60}
    assert r_clean["regime_label"] == "TREND"
    assert r_clean["ema15_slope_x_atr"] is not None and r_clean["ema15_slope_x_atr"] > 0
    assert r_clean["atr_percentile_100"] is not None and 0.0 <= r_clean["atr_percentile_100"] <= 100.0
    assert r_clean["thresholds_validated"] is False


def test_regime_classification_labels():
    assert classify_regime_label(30.0, 42.0) == "TREND"
    assert classify_regime_label(18.0, 52.0) == "RANGE_CHOP"
    assert classify_regime_label(28.0, 65.0) == "RANGE_CHOP"
    assert classify_regime_label(22.0, 55.0) == "TRANSITION"
    # Breakout with lagging ADX (<20) but low CHOP (<50) must be TRANSITION, not RANGE_CHOP
    assert classify_regime_label(19.14, 37.66) == "TRANSITION"


def test_build_gold_ai_context_includes_regime_block():
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 160219615, "currency": "USC", "balance": 3420.0}

    m15 = _make_bar_series("chop", count=120, tf=TimeFrame.M15, include_unconfirmed_spike=True)
    h1 = _make_bar_series("chop", count=50, tf=TimeFrame.H1, include_unconfirmed_spike=True)
    m5 = _make_bar_series("chop", count=30, tf=TimeFrame.M15)

    setup = {
        "mt5_symbol": "XAUUSDc",
        "current_price": 3600.0,
        "current_atr": 3.5,
        "live_bar_range": 1.2,
        "spread": 0.20,
        "status": "WAITING_FOR_ZONE",
        "demand_zones": [],
        "supply_zones": [],
    }
    with patch("src.analysis.gold_ai_context.is_news_blackout", return_value=(False, "Normal")), \
            patch("src.analysis.gold_ai_context.is_rollover_blackout", return_value=(False, "Normal")):
        ctx = build_gold_ai_context(
            include_chart=False,
            client=cli,
            setup_override=setup,
            bars_override={"H1": h1, "M15": m15, "M5": m5},
        )

    assert "regime" in ctx
    reg = ctx["regime"]
    assert reg["regime_label"] == "RANGE_CHOP"
    assert reg["enforcement"] == settings.regime_enforcement
    assert reg["adx_m15"] is not None
    assert reg["adx_h1"] is not None
    assert reg["chop_m15"] is not None
    assert reg["ema15_slope_x_atr"] is not None
    assert reg["atr_percentile_100"] is not None
    assert "RANGE_CHOP" in reg["description"]


def test_advisory_mode_never_blocks_range_chop_and_logs_warning(tmp_path: Path, caplog):
    audit_file = tmp_path / "order_audit.jsonl"
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 160219615, "currency": "USC", "balance": 3420.0, "is_demo": False}
    cli.simulated_symbol_info["XAUUSDc"] = {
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
    _AI_LIMIT_RENEWALS.clear()

    chop_regime = {
        "regime_label": "RANGE_CHOP",
        "adx_m15": 14.5,
        "adx_h1": 16.2,
        "chop_m15": 68.4,
        "ema15_slope_x_atr": 0.02,
        "atr_percentile_100": 35.0,
        "enforcement": "off",
    }

    with caplog.at_level(logging.WARNING, logger="ai_trader_bridge"), \
            patch("src.execution.ai_trader_bridge.is_news_blackout", return_value=(False, "Normal")), \
            patch("src.execution.ai_trader_bridge.is_rollover_blackout", return_value=(False, "Normal")), \
            patch.object(order_registry, "AUDIT_PATH", audit_file), \
            patch.object(settings, "regime_enforcement", "off"):
        r_lim = ai_place_limit(
            direction="BUY",
            price=3595.0,
            sl=3590.0,
            tp=3605.0,
            reason="regime=RANGE_CHOP (ADX=14.5, CHOP=68.4) edge of demand zone",
            client=cli,
            current_price_override=3600.0,
            spread_override=0.20,
            save_chart=False,
            regime_override=chop_regime,
        )
        r_mkt = ai_place_market(
            direction="BUY",
            sl=3595.0,
            tp=3610.0,
            reason="regime=RANGE_CHOP test market",
            client=cli,
            price_override=3600.0,
            spread_override=0.20,
            save_chart=False,
            regime_override=chop_regime,
        )

    assert r_lim["success"] is True
    assert r_mkt["success"] is True
    assert r_lim["regime_advisory_warning"] is not None
    assert "RANGE_CHOP" in r_lim["regime_advisory_warning"]
    assert any("REGIME_ADVISORY" in rec.message for rec in caplog.records)

    lines = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["regime"]["regime_label"] == "RANGE_CHOP"
    assert lines[0]["regime"]["chop_m15"] == 68.4


def test_detect_sideway_range_fractal_sr():
    from datetime import datetime, timedelta, timezone
    from src.analysis.regime import detect_sideway_range

    # Build oscillating M15 bars bouncing cleanly between 3640 and 3655
    t0 = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)
    wave = [3647, 3650, 3653, 3655, 3652, 3648, 3643, 3640, 3644, 3649, 3654, 3651]
    bars = []
    for i in range(48):
        mid = wave[i % len(wave)]
        ot = t0 + timedelta(minutes=15 * i)
        bars.append(
            Bar(
                symbol="XAUUSDc",
                timeframe=TimeFrame.M15,
                open_time=ot,
                close_time=ot + timedelta(minutes=15),
                open=float(mid - 0.5),
                high=float(mid + 1.5),
                low=float(mid - 1.5),
                close=float(mid),
                volume=100.0,
                is_confirmed=True,
                status=DataStatus.LIVE,
                session=SessionType.REGULAR,
            )
        )

    box = detect_sideway_range(bars)
    assert box is not None
    assert box["source"] == "FRACTAL_SR"
    assert box["range_low"] <= 3642.0
    assert box["range_high"] >= 3653.0
    assert 0.0 <= box["position_pct"] <= 100.0
    assert box["inside_ratio"] >= 0.75
