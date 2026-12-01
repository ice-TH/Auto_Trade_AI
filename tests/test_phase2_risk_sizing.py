"""
Phase 2 Automated Tests — Risk-Based Lot Sizing Hard Gate.
Covers:
- Cent (#160219615 / XAUUSDc) SL = $2, $3, $5, $8 table
- Demo (#434552387 / XAUUSDm) SL = $2, $3, $5, $8 table (capped strictly at 0.01 lot)
- Low balance rejection (never rounds up)
- Missing / invalid symbol_info rejection (never guesses)
- Feature flag toggle (enable_risk_based_lot_sizing=False -> legacy fixed lot)
- Audit persistence (lot, risk_pct, risk_usd recorded to order_audit.jsonl)
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from config.settings import settings
from src.execution import order_registry
from src.execution.ai_trader_bridge import (
    _AI_LIMIT_RENEWALS,
    ai_place_limit,
    ai_place_market,
    calculate_risk_based_lot,
    validate_ai_gold_order,
)
from src.execution.mt5_client import MT5Client


def _peaceful_guards():
    return (
        patch("src.execution.ai_trader_bridge.is_news_blackout", return_value=(False, "Normal")),
        patch("src.execution.ai_trader_bridge.is_rollover_blackout", return_value=(False, "Normal")),
    )


def _make_cent_client(balance_usc: float = 3420.0, with_symbol_info: bool = True) -> MT5Client:
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 160219615, "currency": "USC", "balance": balance_usc, "is_demo": False}
    if with_symbol_info:
        cli.simulated_symbol_info["XAUUSDc"] = {
            "trade_tick_value": 0.1,      # 0.1 USC per 0.001 tick -> 100 USC per $1 per 1.0 lot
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


def _make_demo_client(balance_usd: float = 1000.0, with_symbol_info: bool = True) -> MT5Client:
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 434552387, "currency": "USD", "balance": balance_usd, "is_demo": True}
    if with_symbol_info:
        cli.simulated_symbol_info["XAUUSDm"] = {
            "trade_tick_value": 0.1,      # 0.1 USD per 0.001 tick -> 100 USD per $1 per 1.0 lot
            "trade_tick_size": 0.001,
            "trade_contract_size": 100.0,
            "volume_min": 0.01,
            "volume_max": 200.0,
            "volume_step": 0.01,
            "balance": balance_usd,
            "currency": "USD",
            "is_cent": False,
            "is_demo": True,
        }
    return cli


@pytest.mark.parametrize(
    "sl_dist,expected_lot,expected_risk_usd,expect_capped",
    [
        (2.0, 0.24, 0.48, True),
        (3.0, 0.24, 0.72, True),
        (5.0, 0.19, 0.95, False),
        (8.0, 0.12, 0.96, False),
    ],
)
def test_cent_risk_based_lot_table(sl_dist, expected_lot, expected_risk_usd, expect_capped):
    cli = _make_cent_client(balance_usc=3420.0)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "enable_risk_based_lot_sizing", True), \
            patch.object(settings, "xau_target_risk_pct", 2.81), \
            patch.object(settings, "xau_max_lot", 0.24):
        res = validate_ai_gold_order(
            order_kind="MARKET",
            direction="BUY",
            entry_price=3600.0,
            sl_price=3600.0 - sl_dist,
            tp_price=3600.0 + sl_dist * 2.0,
            current_price=3600.0,
            spread=0.20,
            client=cli,
        )
    assert res["valid"] is True
    assert res["symbol"] == "XAUUSDc"
    assert res["locked_volume"] == pytest.approx(expected_lot, abs=1e-6)
    assert res["lot"] == pytest.approx(expected_lot, abs=1e-6)
    assert res["risk_usd"] == pytest.approx(expected_risk_usd, abs=1e-4)
    assert res["risk_pct"] <= 2.81 + 1e-4
    assert res["sizing"]["capped"] is expect_capped


@pytest.mark.parametrize("sl_dist", [2.0, 3.0, 5.0, 8.0])
def test_demo_risk_based_lot_never_expands_above_001(sl_dist):
    cli = _make_demo_client(balance_usd=1000.0)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "enable_risk_based_lot_sizing", True), \
            patch.object(settings, "xau_target_risk_pct", 2.81), \
            patch.object(settings, "xau_demo_lot", 0.01):
        res = validate_ai_gold_order(
            order_kind="MARKET",
            direction="SELL",
            entry_price=3600.0,
            sl_price=3600.0 + sl_dist,
            tp_price=3600.0 - sl_dist * 2.0,
            current_price=3600.0,
            spread=0.20,
            client=cli,
        )
    assert res["valid"] is True
    assert res["symbol"] == "XAUUSDm"
    assert res["locked_volume"] == 0.01
    assert res["risk_usd"] == pytest.approx(sl_dist * 1.0, abs=1e-4)


def test_low_balance_rejects_instead_of_rounding_up():
    # Cent: balance 100 USC at 2.81% = 2.81 USC budget; SL $8 needs 8.0 USC for 0.01 lot -> REJECT
    cent_low = _make_cent_client(balance_usc=100.0)
    # Demo: balance $100 USD at 2.81% = $2.81 budget; SL $5 needs $5.00 for 0.01 lot -> REJECT
    demo_low = _make_demo_client(balance_usd=100.0)

    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "enable_risk_based_lot_sizing", True), \
            patch.object(settings, "xau_target_risk_pct", 2.81):
        r_cent = validate_ai_gold_order("MARKET", "BUY", 3600.0, 3592.0, 3616.0, 3600.0, 0.20, client=cent_low)
        r_demo = validate_ai_gold_order("MARKET", "BUY", 3600.0, 3595.0, 3610.0, 3600.0, 0.20, client=demo_low)

    assert r_cent["valid"] is False
    assert r_cent["code"] == "REJECTED_BALANCE_TOO_LOW"
    assert r_demo["valid"] is False
    assert r_demo["code"] == "REJECTED_BALANCE_TOO_LOW"


def test_missing_symbol_info_rejects_without_guessing():
    cli_no_info = _make_cent_client(balance_usc=3420.0, with_symbol_info=False)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "enable_risk_based_lot_sizing", True):
        res = validate_ai_gold_order("MARKET", "BUY", 3600.0, 3595.0, 3610.0, 3600.0, 0.20, client=cli_no_info)

    assert res["valid"] is False
    assert res["code"] == "REJECTED_SYMBOL_INFO_UNAVAILABLE"

    # Also verify invalid tick_size=0 directly in calculate_risk_based_lot
    bad = calculate_risk_based_lot(
        balance=3420.0, risk_pct=2.81, sl_distance_usd=5.0,
        trade_tick_value=0.1, trade_tick_size=0.0,
        volume_min=0.01, volume_max=200.0, volume_step=0.01, max_lot_cap=0.24, is_cent=True,
    )
    assert bad["valid"] is False
    assert bad["code"] == "REJECTED_SYMBOL_INFO_UNAVAILABLE"


def test_feature_flag_off_reverts_to_fixed_lot():
    cli = _make_cent_client(balance_usc=3420.0, with_symbol_info=False)
    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(settings, "enable_risk_based_lot_sizing", False):
        res = validate_ai_gold_order("MARKET", "BUY", 3600.0, 3598.0, 3604.0, 3600.0, 0.20, client=cli)

    assert res["valid"] is True
    assert res["locked_volume"] == settings.xau_cent_lot


def test_audit_jsonl_records_calculated_lot_risk_pct_and_risk_usd(tmp_path: Path):
    audit_file = tmp_path / "order_audit.jsonl"
    cli = _make_cent_client(balance_usc=3420.0)
    _AI_LIMIT_RENEWALS.clear()

    p_news, p_roll = _peaceful_guards()
    with p_news, p_roll, patch.object(order_registry, "AUDIT_PATH", audit_file), \
            patch.object(settings, "enable_risk_based_lot_sizing", True), \
            patch.object(settings, "xau_target_risk_pct", 2.81), \
            patch.object(settings, "xau_max_lot", 0.24):
        r_lim = ai_place_limit(
            direction="BUY",
            price=3595.0,
            sl=3590.0,  # $5 SL -> 0.19 lot, $0.95 risk, 2.7778%
            tp=3605.0,
            reason="Phase 2 risk sizing limit test",
            client=cli,
            current_price_override=3600.0,
            spread_override=0.20,
            save_chart=False,
        )
        assert r_lim["success"] is True
        assert r_lim["gate"]["locked_volume"] == 0.19

        r_mkt = ai_place_market(
            direction="BUY",
            sl=3592.0,  # $8 SL -> 0.12 lot, $0.96 risk, 2.8070%
            tp=3616.0,
            reason="Phase 2 risk sizing market test",
            client=cli,
            price_override=3600.0,
            spread_override=0.20,
            save_chart=False,
        )
        assert r_mkt["success"] is True
        assert r_mkt["gate"]["locked_volume"] == 0.12

    lines = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["lot"] == 0.19
    assert lines[0]["risk_usd"] == pytest.approx(0.95, abs=1e-4)
    assert lines[0]["risk_pct"] == pytest.approx(2.7778, abs=1e-3)
    assert lines[1]["lot"] == 0.12
    assert lines[1]["risk_usd"] == pytest.approx(0.96, abs=1e-4)
    assert lines[1]["risk_pct"] == pytest.approx(2.807, abs=1e-3)
