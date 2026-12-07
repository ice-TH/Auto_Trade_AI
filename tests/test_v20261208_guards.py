"""
Tests for v20261208-1 long-term XAU/USD risk guards:
1. ATR-relative minimum SL floor (>= 0.50x ATR M15, capped at MAX_GOLD_SL_USD - $1.00)
2. Counter-H1 automatic 0.5x risk scaling (and disabling 3% A+ tier when counter to H1)
3. Regime enforcement (filter_chop / block_chop) in execution bridge & micro-limit candidates
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from config.settings import settings
from src.analysis.gold_ai_context import _build_limit_entry_candidates
from src.data.base import Bar, TimeFrame
from src.execution.ai_trader_bridge import (
    ai_place_limit,
    validate_ai_gold_order,
)
from src.execution.mt5_client import MT5Client


def _peaceful_guards():
    return (
        patch("src.execution.ai_trader_bridge.is_news_blackout", return_value=(False, "Normal")),
        patch("src.execution.ai_trader_bridge.is_rollover_blackout", return_value=(False, "Normal")),
    )


def _make_cent_client(balance_usc: float = 5000.0) -> MT5Client:
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 160219615, "currency": "USC", "balance": balance_usc, "is_demo": False}
    cli.simulated_symbol_info["XAUUSDc"] = {
        "trade_tick_value": 0.1,  # 100 USC per $1 per 1.0 lot
        "trade_tick_size": 0.001,
        "trade_contract_size": 1.0,
        "volume_min": 0.01,
        "volume_max": 200.0,
        "volume_step": 0.01,
        "balance": balance_usc,
        "currency": "USC",
        "is_cent": True,
        "is_demo": False,
    }
    return cli


def _make_m5_bars(lows, highs, close_last):
    now = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
    bars = []
    for i, (lo, hi) in enumerate(zip(lows, highs)):
        c = close_last if i == len(lows) - 1 else (lo + hi) / 2.0
        t0 = now + timedelta(minutes=5 * i)
        bars.append(
            Bar(
                symbol="XAUUSDc",
                timeframe=TimeFrame.M5,
                open_time=t0,
                close_time=t0 + timedelta(minutes=5),
                open=(lo + hi) / 2.0,
                high=hi,
                low=lo,
                close=c,
                volume=100,
                is_confirmed=True,
            )
        )
    return bars


def test_atr_sl_floor_rejects_tight_sl_in_high_volatility():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    # ATR M15 = $11.82 -> 0.50x floor = $5.91; SL = $2.42 must be rejected
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_min_sl_atr_ratio", 0.50):
        gate = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3756.87,
            sl_price=3754.45,
            tp_price=3761.71,
            current_price=3760.00,
            spread=0.20,
            client=cli,
            atr_m15=11.82,
        )
    assert gate["valid"] is False
    assert gate["code"] == "REJECTED_SL_BELOW_ATR_FLOOR"
    assert "5.91" in gate["reason"]


def test_atr_sl_floor_allows_valid_sl_and_caps_at_7_usd():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_min_sl_atr_ratio", 0.50):
        # Normal low-vol ATR $4.00 -> floor $2.00; SL $2.50 passes
        gate_low = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3750.00,
            sl_price=3747.50,
            tp_price=3755.00,
            current_price=3752.00,
            spread=0.20,
            client=cli,
            atr_m15=4.00,
        )
        # Extreme ATR $20.00 -> floor capped at MAX_SL - 1.0 = $7.00; SL $7.20 passes
        gate_extreme = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3750.00,
            sl_price=3742.80,
            tp_price=3764.40,
            current_price=3755.00,
            spread=0.20,
            client=cli,
            atr_m15=20.00,
        )
    assert gate_low["valid"] is True
    assert gate_low["min_sl_atr_floor"] == 2.00
    assert gate_extreme["valid"] is True
    assert gate_extreme["min_sl_atr_floor"] == 7.00


def test_counter_h1_scales_risk_half_and_blocks_high_tier():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    # Balance 5000 USC, SL=$5.00:
    # With-trend normal (2.0% = 100 USC) -> 100 / 500 = 0.20 lot
    # Counter-H1 (SELL vs H1=BULLISH) even with risk_tier="high" -> 1.0% = 50 USC -> 0.10 lot
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_target_risk_pct", 2.00), \
            patch.object(settings, "xau_high_conviction_risk_pct", 3.00), \
            patch.object(settings, "xau_counter_h1_risk_scale", 0.50), \
            patch.object(settings, "xau_max_lot", 0.24):
        gate_with = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3750.0,
            sl_price=3745.0,
            tp_price=3760.0,
            current_price=3754.0,
            spread=0.20,
            client=cli,
            risk_tier="normal",
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
            h1_trend="BULLISH",
        )
        gate_counter = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="SELL",
            entry_price=3760.0,
            sl_price=3765.0,
            tp_price=3750.0,
            current_price=3756.0,
            spread=0.20,
            client=cli,
            risk_tier="high",
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
            h1_trend="BULLISH",
        )
    assert gate_with["valid"] is True
    assert gate_with["counter_h1_scaled"] is False
    assert gate_with["lot"] == 0.20

    assert gate_counter["valid"] is True
    assert gate_counter["counter_h1_scaled"] is True
    assert gate_counter["effective_risk_tier"] == "counter_h1"
    assert gate_counter["sizing"]["target_risk_pct"] == 1.00
    assert gate_counter["lot"] == 0.10


def test_filter_chop_blocks_weak_zone_but_allows_a_plus_in_bridge():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    chop_regime = {"regime_label": "RANGE_CHOP", "adx_m15": 16.5, "chop_m15": 58.0}
    trend_regime = {"regime_label": "TREND", "adx_m15": 31.0, "chop_m15": 41.0}

    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "enable_regime_filter", True), \
            patch.object(settings, "regime_enforcement", "filter_chop"):
        res_weak = ai_place_limit(
            direction="BUY",
            price=3750.0,
            sl=3744.0,
            tp=3762.0,
            client=cli,
            current_price_override=3755.0,
            spread_override=0.20,
            save_chart=False,
            entry_tier="MICRO_M5_BASE",
            regime_override=chop_regime,
            atr_m15_override=8.0,
        )
        res_a_plus = ai_place_limit(
            direction="BUY",
            price=3750.0,
            sl=3744.0,
            tp=3762.0,
            client=cli,
            current_price_override=3755.0,
            spread_override=0.20,
            save_chart=False,
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
            regime_override=chop_regime,
            atr_m15_override=8.0,
        )
        res_trend_weak = ai_place_limit(
            direction="BUY",
            price=3750.0,
            sl=3744.0,
            tp=3762.0,
            client=cli,
            current_price_override=3755.0,
            spread_override=0.20,
            save_chart=False,
            entry_tier="MICRO_M5_BASE",
            regime_override=trend_regime,
            atr_m15_override=8.0,
        )

    assert res_weak["success"] is False
    assert res_weak["gate"]["code"] == "BLOCKED_RANGE_CHOP_WEAK_ZONE"
    assert res_a_plus["gate"]["valid"] is True
    assert res_trend_weak["gate"]["valid"] is True


def test_micro_limit_respects_filter_chop_and_atr_floor():
    # Wide demand zone ($10 wide) triggers micro_buy_limit generation
    wide_demand = {
        "zone_low": 3745.0,
        "zone_high": 3755.0,
        "timeframe": "15m",
        "pattern": "DBR",
        "fresh": True,
        "is_h1_role_reversal": False,
    }
    bars_5m = _make_m5_bars(
        lows=[3752.0, 3751.5, 3751.0, 3751.2],
        highs=[3754.5, 3754.0, 3753.8, 3754.2],
        close_last=3754.0,
    )
    trend_ind = {"trend": "BULLISH", "h1_trend": "BULLISH", "m15_structure": {"live_break": "NONE"}}

    # 1. RANGE_CHOP + filter_chop + non-elite parent zone -> micro_buy_limit must be blocked
    with patch.object(settings, "regime_enforcement", "filter_chop"), \
            patch.object(settings, "xau_min_sl_atr_ratio", 0.50):
        cands_chop = _build_limit_entry_candidates(
            curr_price=3754.0,
            curr_atr=6.0,
            spread=0.20,
            nearest_demand=wide_demand,
            nearest_supply=None,
            fibo_buy=None,
            fibo_sell=None,
            bars_5m=bars_5m,
            atr_5m=2.0,
            regime_label="RANGE_CHOP",
            trend_indicators=trend_ind,
        )
    assert cands_chop["micro_buy_limit"] is not None
    assert cands_chop["micro_buy_limit"]["passes_hard_gate"] is False
    assert "filter_chop" in cands_chop["micro_buy_limit"]["gate_reason"]

    # 2. TREND + high ATR ($12.00 -> floor $6.00) -> tight micro SL (~$2-$3) must be blocked by ATR floor
    with patch.object(settings, "regime_enforcement", "filter_chop"), \
            patch.object(settings, "xau_min_sl_atr_ratio", 0.50):
        cands_atr = _build_limit_entry_candidates(
            curr_price=3754.0,
            curr_atr=12.0,
            spread=0.20,
            nearest_demand=wide_demand,
            nearest_supply=None,
            fibo_buy=None,
            fibo_sell=None,
            bars_5m=bars_5m,
            atr_5m=2.0,
            regime_label="TREND",
            trend_indicators=trend_ind,
        )
    assert cands_atr["micro_buy_limit"] is not None
    assert cands_atr["micro_buy_limit"]["min_sl_atr_floor_usd"] == 6.00
    assert cands_atr["micro_buy_limit"]["passes_hard_gate"] is False
    assert "ATR M15" in cands_atr["micro_buy_limit"]["gate_reason"]
