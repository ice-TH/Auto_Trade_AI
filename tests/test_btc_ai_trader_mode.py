from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.analysis.btc_ai_context import (
    build_btc_ai_context,
    compute_btc_sl_bounds,
    select_btc_fibo_candidate,
)
from src.data.base import Bar, DataStatus, SessionType, TimeFrame
from src.execution.btc_ai_trader_bridge import (
    btc_ai_modify_sltp,
    btc_ai_place_limit,
    btc_ai_place_market,
    manage_btc_positions,
    protect_btc_pending_limits,
    validate_ai_btc_order,
    wait_for_trigger,
)
from src.execution.mt5_client import MT5Client


def _make_btc_bars(tf: TimeFrame, count: int = 80, start_price: float = 60000.0) -> list[Bar]:
    t0 = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
    step_min = 5 if tf == TimeFrame.M5 else (15 if tf == TimeFrame.M15 else (60 if tf == TimeFrame.H1 else 240))
    bars: list[Bar] = []
    px = start_price
    for i in range(count):
        ot = t0 + timedelta(minutes=i * step_min)
        ct = ot + timedelta(minutes=step_min)
        # Create structured swing so D&S and Fibo have realistic ranges
        wave = 140.0 if (i // 10) % 2 == 0 else -110.0
        o = px
        c = px + (wave * 0.35 if i % 2 == 0 else -wave * 0.15)
        h = max(o, c) + 85.0
        l = min(o, c) - 85.0
        bars.append(
            Bar(
                symbol="BTCUSDm",
                timeframe=tf,
                open_time=ot,
                close_time=ct,
                open=round(o, 2),
                high=round(h, 2),
                low=round(l, 2),
                close=round(c, 2),
                volume=500.0 + i,
                is_confirmed=(i < count - 1),
                status=DataStatus.SIMULATION,
                session=SessionType.REGULAR,
            )
        )
        px = c
    return bars


def _peaceful_news():
    return patch("src.execution.btc_ai_trader_bridge.is_news_blackout", return_value=(False, "Normal"))


def test_btc_hard_risk_gate_blocks_cent_and_enforces_atr_sl_rr_spread_and_isolation():
    # 1. Strictly blocks Real Cent #160219615 (reserved for XAUUSDc)
    cent_cli = MT5Client()
    cent_cli.is_connected = False
    cent_cli.account_info = {"login": 160219615, "currency": "USC", "is_demo": False}
    with _peaceful_news():
        blocked_cent = validate_ai_btc_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=59500.0,
            sl_price=59200.0,
            tp_price=60100.0,
            current_price=59800.0,
            spread=6.40,
            atr=220.0,
            client=cent_cli,
        )
        assert blocked_cent["valid"] is False
        assert blocked_cent["code"] == "BLOCKED_CENT_ACCOUNT_GOLD_ONLY"

    # 2. Demo account #434552387 passes valid ATR-scaled setup & locks 0.01 Lot
    demo_cli = MT5Client()
    demo_cli.is_connected = False
    demo_cli.account_info = {"login": 434552387, "currency": "USD", "is_demo": True}
    min_sl, max_sl = compute_btc_sl_bounds(atr=220.0, spread=6.40)
    assert min_sl == 132.0  # 0.60 * 220
    assert max_sl == 528.0  # 2.40 * 220

    with _peaceful_news():
        ok = validate_ai_btc_order(
            order_kind="LIMIT",
            direction="BUY",
            entry_price=59500.0,
            sl_price=59200.0,   # $300 SL within [132, 528]
            tp_price=60100.0,   # $600 TP -> 2.0R >= 1.50
            current_price=59800.0,
            spread=6.40,
            atr=220.0,
            client=demo_cli,
        )
        assert ok["valid"] is True
        assert ok["symbol"] == "BTCUSDm"
        assert ok["locked_volume"] == 0.01
        assert ok["rr_ratio"] == 2.0

        # 3. Rejects SL too tight (< 0.6x ATR) and too wide (> 2.4x ATR)
        tight = validate_ai_btc_order("MARKET", "BUY", 59500.0, 59420.0, 59800.0, 59500.0, 6.40, 220.0, client=demo_cli)
        assert tight["valid"] is False
        assert tight["code"] == "REJECTED_SL_TOO_TIGHT"

        wide = validate_ai_btc_order("MARKET", "BUY", 59500.0, 58800.0, 61000.0, 59500.0, 6.40, 220.0, client=demo_cli)
        assert wide["valid"] is False
        assert wide["code"] == "REJECTED_SL_TOO_WIDE"

        # 4. Rejects Spread > $18.00
        bad_sp = validate_ai_btc_order("MARKET", "BUY", 59500.0, 59200.0, 60100.0, 59500.0, 21.50, 220.0, client=demo_cli)
        assert bad_sp["valid"] is False
        assert bad_sp["code"] == "BLOCKED_SPREAD_GUARD"

        # 5. Gold position does NOT block BTC Single-Position Guard, but BTC position DOES!
        demo_cli.simulated_positions = [
            {"ticket": 101, "symbol": "XAUUSDm", "direction": "BUY", "open_price": 3500.0, "current_price": 3505.0, "sl": 3495.0, "tp": 3510.0}
        ]
        ok_with_gold = validate_ai_btc_order("MARKET", "BUY", 59500.0, 59200.0, 60100.0, 59500.0, 6.40, 220.0, client=demo_cli)
        assert ok_with_gold["valid"] is True

        demo_cli.simulated_positions.append(
            {"ticket": 102, "symbol": "BTCUSDm", "direction": "BUY", "open_price": 59400.0, "current_price": 59500.0, "sl": 59100.0, "tp": 60000.0}
        )
        blocked_dup = validate_ai_btc_order("MARKET", "BUY", 59500.0, 59200.0, 60100.0, 59500.0, 6.40, 220.0, client=demo_cli)
        assert blocked_dup["valid"] is False
        assert blocked_dup["code"] == "BLOCKED_SINGLE_POSITION"


def test_btc_fibo_candidate_selection_excludes_nearby_shift_and_blocks_shallow_zones():
    # Shallow zone with NO Fibo support -> blocked
    shallow_zone = {"zone_low": 59400.0, "zone_high": 59550.0, "fibo_confluence": {"has_confluence": False, "has_ok_fibo": False}, "is_htf_role_reversal": False}
    no_fibo = select_btc_fibo_candidate(
        primary_zone=shallow_zone,
        direction="BUY",
        curr_price=59700.0,
        safe_atr=220.0,
        moat=44.0,
        spread=6.40,
        fibo_data={"fibo_382": 59200.0, "fibo_500": 59050.0, "fibo_618": 58900.0, "fibo_650": 58860.0},
        opp_zone=None,
    )
    assert no_fibo["entry_tier"] == "NO_FIBO_SUPPORT"
    assert no_fibo["passes_hard_gate"] is False

    # Golden Zone confluence -> passes & never emits NEARBY_GOLDEN_ZONE_SHIFT
    gz_zone = {
        "zone_low": 58800.0,
        "zone_high": 58960.0,
        "fibo_confluence": {"has_confluence": True, "has_ok_fibo": True, "overlap_low": 58820.0, "overlap_high": 58920.0, "fibo_650": 58860.0},
        "is_htf_role_reversal": False,
    }
    gz_cand = select_btc_fibo_candidate(
        primary_zone=gz_zone,
        direction="BUY",
        curr_price=59200.0,
        safe_atr=220.0,
        moat=44.0,
        spread=6.40,
        fibo_data={"fibo_618": 58900.0, "fibo_650": 58860.0},
        opp_zone=None,
    )
    assert gz_cand["entry_tier"] == "GOLDEN_ZONE_CONFLUENCE"
    assert gz_cand["entry"] == 58860.0
    assert gz_cand["passes_hard_gate"] is True


def test_btc_context_and_chart_rendering_both_profiles(tmp_path: Path):
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 434552387, "currency": "USD", "is_demo": True}

    bars_m15 = {
        "HTF": _make_btc_bars(TimeFrame.H1, 70, 59800.0),
        "MAIN": _make_btc_bars(TimeFrame.M15, 100, 59900.0),
        "SUB": _make_btc_bars(TimeFrame.M5, 60, 60000.0),
    }
    with patch("src.analysis.btc_ai_context.is_news_blackout", return_value=(False, "Normal")):
        ctx_sniper = build_btc_ai_context(
            profile="m15_sniper",
            include_chart=True,
            event_tag="UNIT_TEST",
            note="Test M15 Sniper chart",
            client=cli,
            bars_override=bars_m15,
            base_screenshots_dir=tmp_path,
        )
        assert ctx_sniper["mode"] == "BTC_AI_TRADER_RAW_CONTEXT"
        assert ctx_sniper["profile"] == "m15_sniper"
        assert ctx_sniper["safety_guards"]["hard_rules"]["auto_breakeven_r"] == 1.20
        assert Path(ctx_sniper["chart_artifacts"]["image_path"]).exists()
        assert Path(ctx_sniper["chart_artifacts"]["audit_json_path"]).exists()

        bars_h1 = {
            "HTF": _make_btc_bars(TimeFrame.H4, 70, 59500.0),
            "MAIN": _make_btc_bars(TimeFrame.H1, 100, 59800.0),
            "SUB": _make_btc_bars(TimeFrame.M15, 60, 60000.0),
        }
        ctx_swing = build_btc_ai_context(
            profile="h1_swing",
            include_chart=False,
            client=cli,
            bars_override=bars_h1,
            base_screenshots_dir=tmp_path,
        )
        assert ctx_swing["profile"] == "h1_swing"
        assert ctx_swing["safety_guards"]["hard_rules"]["auto_breakeven_r"] == 1.00


def test_btc_watchdog_knife_guard_and_auto_breakeven_and_radar_wakeup():
    cli = MT5Client()
    cli.is_connected = False
    cli.account_info = {"login": 434552387, "currency": "USD", "is_demo": True}

    with _peaceful_news():
        # Place simulated BTC BUY Limit
        placed = btc_ai_place_limit(
            direction="BUY",
            price=59500.0,
            sl=59200.0,
            tp=60100.0,
            profile="m15_sniper",
            client=cli,
            current_price_override=59750.0,
            spread_override=6.40,
            atr_override=220.0,
            save_chart=False,
        )
        assert placed["success"] is True
        lim_ticket = placed["order"]["ticket"]

        # 1. Pre-Fill Radar wakes with LIMIT_APPROACHING when price enters <= 0.35x ATR (77 USD)
        fake_setup_near = {
            "symbol": "BTCUSDm",
            "mt5_symbol": "BTCUSDm",
            "current_price": 59550.0,  # $50 away <= $77 threshold
            "current_atr": 220.0,
            "spread": 6.40,
            "live_bar_range": 40.0,
            "status": "NEAR_DEMAND_ZONE",
            "bars_sub": [],
        }
        wake_res = wait_for_trigger(
            profile="m15_sniper",
            poll_sec=1.0,
            max_wait_sec=5.0,
            limit_approach_atr=0.35,
            log_progress=False,
            client=cli,
            setup_fn=lambda: fake_setup_near,
            context_fn=lambda **kw: {"ok": True, "tag": kw.get("event_tag")},
            sleep_fn=lambda _: None,
        )
        assert wake_res["wakeup_reason"] == "LIMIT_APPROACHING"
        assert len(cli.get_pending_orders()) == 1

        # 2. Knife Guard immediately pulls Pending Limit when falling knife status triggers
        knife_setup = dict(fake_setup_near, status="REJECTED_FALLING_KNIFE")
        guard_res = protect_btc_pending_limits(knife_setup, cli)
        assert lim_ticket in guard_res["cancelled"]
        assert len(cli.get_pending_orders()) == 0

        # 3. Auto Break-Even locks at +1.20R on m15_sniper (does NOT lock prematurely at +1.05R)
        mkt = btc_ai_place_market(
            direction="BUY",
            sl=59200.0,
            tp=60100.0,
            profile="m15_sniper",
            client=cli,
            price_override=59500.0,
            spread_override=6.40,
            atr_override=220.0,
            save_chart=False,
        )
        assert mkt["success"] is True
        pos = cli.simulated_positions[-1]
        pos["open_price"] = 59500.0
        pos["sl"] = 59200.0  # $300 risk

        # At +1.05R ($59,815): should NOT lock on m15_sniper (requires +1.20R = $59,860)
        pos["current_price"] = 59815.0
        be_early = manage_btc_positions(client=cli, be_trigger_r=1.20, spread=6.40)
        assert be_early["actions_taken"] == []
        assert pos["sl"] == 59200.0

        # At +1.25R ($59,875): locks SL above entry (+max(1.5*6.4, 0.08*300) = +24.0 -> 59524.0)
        pos["current_price"] = 59875.0
        be_hit = manage_btc_positions(client=cli, be_trigger_r=1.20, spread=6.40)
        assert len(be_hit["actions_taken"]) == 1
        assert pos["sl"] == 59524.0

        # 4. Modify SL widening beyond 2.4x ATR is blocked
        bad_mod = btc_ai_modify_sltp(ticket=pos["ticket"], sl=58500.0, tp=60100.0, client=cli, atr_override=220.0)
        assert bad_mod["success"] is False

        # 5. Dynamic TP Expansion + 80% Profit Floor on m15_sniper when >= 90% of TP with momentum
        # Open=59500, TP=60100 (tp_dist=600). 90% = 59500 + 540 = 60040. 80% floor = 59500 + 480 = 59980.
        pos["current_price"] = 60050.0
        strong_bull_bar = Bar(
            symbol="BTCUSDm",
            timeframe=TimeFrame.M5,
            open_time=datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc),
            close_time=datetime(2026, 11, 28, 11, 5, tzinfo=timezone.utc),
            open=59920.0,
            high=60060.0,
            low=59910.0,
            close=60050.0,  # body=130 / rng=150 = 0.87 >= 0.45
            volume=400.0,
            is_confirmed=False,
            status=DataStatus.LIVE,
            session=SessionType.REGULAR,
        )
        dyn_res = manage_btc_positions(
            client=cli,
            be_trigger_r=1.20,
            spread=6.40,
            enable_dynamic_tp=True,
            bars_sub=[strong_bull_bar],
        )
        assert len(dyn_res["actions_taken"]) == 1
        assert "BTC_DYNAMIC_TP_EXPANDED" in dyn_res["actions_taken"][0]
        assert pos["sl"] == 59980.0
        assert pos["tp"] == 60400.0  # expanded by +1.0R (+$300)

        # Second call does NOT expand again (max 1x per ticket)
        pos["current_price"] = 60380.0
        dyn_second = manage_btc_positions(
            client=cli,
            be_trigger_r=1.20,
            spread=6.40,
            enable_dynamic_tp=True,
            bars_sub=[strong_bull_bar],
        )
        assert dyn_second["actions_taken"] == []

