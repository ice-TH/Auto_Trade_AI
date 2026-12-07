"""
Tests for A+ Risk Tiering (2% normal vs 3% high-conviction) and 2-Stage Profit Watchdog Wakeups
(PROFIT_MILESTONE_2R at +2.0R and TP_APPROACHING at >= 80% of TP distance).
"""

from unittest.mock import patch

from config.settings import settings
from src.execution.ai_trader_bridge import (
    validate_ai_gold_order,
    wait_for_trigger,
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


def test_normal_risk_tier_uses_2pct():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    # Balance 5000 USC, 2% = 100 USC, SL=$7 => 100 / 700 = 0.1428 -> floored 0.14 lot
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_target_risk_pct", 2.00), \
            patch.object(settings, "xau_high_conviction_risk_pct", 3.00), \
            patch.object(settings, "xau_max_lot", 0.24):
        gate = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3000.0,
            sl_price=2993.0,
            tp_price=3014.0,
            current_price=3005.0,
            spread=0.20,
            client=cli,
            risk_tier="normal",
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
        )
    assert gate["valid"] is True
    assert gate["effective_risk_tier"] == "normal"
    assert gate["lot"] == 0.14
    assert gate["sizing"]["target_risk_pct"] == 2.00
    assert gate["sizing"]["risk_tier_downgraded"] is False


def test_high_risk_tier_unlocks_3pct_for_eligible_a_plus():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    # Balance 5000 USC, 3% = 150 USC, SL=$7 => 150 / 700 = 0.2142 -> floored 0.21 lot (R:R = 2.0)
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_target_risk_pct", 2.00), \
            patch.object(settings, "xau_high_conviction_risk_pct", 3.00), \
            patch.object(settings, "xau_high_conviction_min_rr", 2.00), \
            patch.object(settings, "xau_max_lot", 0.24):
        gate = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3000.0,
            sl_price=2993.0,
            tp_price=3014.0,
            current_price=3005.0,
            spread=0.20,
            client=cli,
            risk_tier="high",
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
        )
    assert gate["valid"] is True
    assert gate["effective_risk_tier"] == "high"
    assert gate["lot"] == 0.21
    assert gate["sizing"]["target_risk_pct"] == 3.00
    assert gate["sizing"]["risk_tier_downgraded"] is False


def test_high_risk_tier_auto_downgrades_when_rr_below_2_or_non_key_zone():
    cli = _make_cent_client(balance_usc=5000.0)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "mt5_cent_login", 160219615), \
            patch.object(settings, "xau_target_risk_pct", 2.00), \
            patch.object(settings, "xau_high_conviction_risk_pct", 3.00), \
            patch.object(settings, "xau_high_conviction_min_rr", 2.00), \
            patch.object(settings, "xau_max_lot", 0.24):
        # Case A: R:R = 1.6 (< 2.0) -> auto-downgrades to 2% (does NOT reject)
        gate_rr = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3000.0,
            sl_price=2993.0,
            tp_price=3011.2,
            current_price=3005.0,
            spread=0.20,
            client=cli,
            risk_tier="high",
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
        )
        # Case B: Non-A+ zone -> auto-downgrades to 2% (does NOT reject)
        gate_zone = validate_ai_gold_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=3000.0,
            sl_price=2993.0,
            tp_price=3015.0,
            current_price=3005.0,
            spread=0.20,
            client=cli,
            risk_tier="high",
            entry_tier="TREND_PULLBACK_FIBO",
        )

    assert gate_rr["valid"] is True
    assert gate_rr["effective_risk_tier"] == "normal"
    assert gate_rr["lot"] == 0.14
    assert gate_rr["sizing"]["risk_tier_downgraded"] is True

    assert gate_zone["valid"] is True
    assert gate_zone["effective_risk_tier"] == "normal"
    assert gate_zone["lot"] == 0.14
    assert gate_zone["sizing"]["risk_tier_downgraded"] is True


def test_watchdog_wakes_on_profit_milestone_2r_without_spam():
    cli = _make_cent_client()
    # Position starts at +1.4R (already past +1.25R), then moves to +2.1R on poll 1
    # Entry=3000, SL=2996 ($4 risk), TP=3016 (4.0R far TP so TP progress is 52.5% < 80%)
    pos_state = [
        {"ticket": 9001, "symbol": "XAUUSDc", "direction": "BUY", "open_price": 3000.0, "sl": 2996.0, "tp": 3016.0, "current_price": 3005.6},
        {"ticket": 9001, "symbol": "XAUUSDc", "direction": "BUY", "open_price": 3000.0, "sl": 2996.0, "tp": 3016.0, "current_price": 3008.4},
    ]
    call_idx = {"n": 0}

    def fake_open_positions():
        idx = min(call_idx["n"], len(pos_state) - 1)
        return [pos_state[idx]]

    def fake_setup():
        call_idx["n"] += 1
        return {"symbol": "XAUUSDc", "current_price": 3008.4, "current_atr": 3.0, "spread": 0.20, "live_bar_range": 1.0}

    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, \
            patch.object(cli, "get_open_positions", side_effect=fake_open_positions), \
            patch.object(cli, "get_pending_orders", return_value=[]), \
            patch("src.execution.ai_trader_bridge.manage_gold_positions", return_value={"actions_taken": [], "excursions": {}}), \
            patch("src.execution.ai_trader_bridge.protect_ai_pending_limits", return_value={"actions": [], "cancelled": []}):
        res = wait_for_trigger(
            poll_sec=0.01,
            max_wait_sec=2.0,
            log_progress=False,
            client=cli,
            setup_fn=fake_setup,
            bars_5m_fn=lambda _s: [],
            context_fn=lambda **kw: {"mock": True, "include_chart": kw.get("include_chart")},
            sleep_fn=lambda _s: None,
        )
    assert res["wakeup_reason"] == "PROFIT_MILESTONE_2R"
    assert res["context"]["include_chart"] is True


def test_watchdog_wakes_on_tp_approaching_80pct():
    cli = _make_cent_client()
    # Entry=3000, SL=2996 ($4 risk), TP=3006 ($6 TP = 1.5R).
    # Starts at 3003.0 (50% of TP), then moves to 3005.0 (83.3% of TP, +1.25R) -> TP_APPROACHING fires!
    pos_state = [
        {"ticket": 9002, "symbol": "XAUUSDc", "direction": "BUY", "open_price": 3000.0, "sl": 2996.0, "tp": 3006.0, "current_price": 3003.0},
        {"ticket": 9002, "symbol": "XAUUSDc", "direction": "BUY", "open_price": 3000.0, "sl": 2996.0, "tp": 3006.0, "current_price": 3005.0},
    ]
    call_idx = {"n": 0}

    def fake_open_positions():
        idx = min(call_idx["n"], len(pos_state) - 1)
        return [pos_state[idx]]

    def fake_setup():
        call_idx["n"] += 1
        return {"symbol": "XAUUSDc", "current_price": 3005.0, "current_atr": 3.0, "spread": 0.20, "live_bar_range": 1.0}

    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, \
            patch.object(cli, "get_open_positions", side_effect=fake_open_positions), \
            patch.object(cli, "get_pending_orders", return_value=[]), \
            patch("src.execution.ai_trader_bridge.manage_gold_positions", return_value={"actions_taken": [], "excursions": {}}), \
            patch("src.execution.ai_trader_bridge.protect_ai_pending_limits", return_value={"actions": [], "cancelled": []}):
        res = wait_for_trigger(
            poll_sec=0.01,
            max_wait_sec=2.0,
            log_progress=False,
            client=cli,
            setup_fn=fake_setup,
            bars_5m_fn=lambda _s: [],
            context_fn=lambda **kw: {"mock": True, "include_chart": kw.get("include_chart")},
            sleep_fn=lambda _s: None,
        )
    assert res["wakeup_reason"] == "TP_APPROACHING"
    assert res["context"]["include_chart"] is True
