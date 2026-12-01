"""
Standalone CLI Bridge, ATR-Scaled Hard Risk Gate, and 20s Event-Driven Watchdog Radar
for BTC/USD AI Trader Mode (Mode 2).
Designed for 0% modification to Gold (`ai_trader_bridge.py` / `gold_ai_context.py`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import settings
from src.analysis.btc_ai_context import (
    MAX_BTC_SPREAD_USD,
    MIN_BTC_RR_RATIO,
    build_btc_ai_context,
    compute_btc_sl_bounds,
    extract_fresh_sub_zones,
    get_btc_profile,
    render_btc_ai_chart,
    scan_btc_setup,
)
from src.data.mt5_adapter import MT5DataAdapter
from src.execution.mt5_client import MT5Client, mt5_client
from src.risk.news_guard import (
    TZ_BANGKOK,
    is_news_blackout,
    is_spread_acceptable,
    is_volatility_spike,
)

MAX_BTC_LIMIT_RENEWALS = 5
MAX_BTC_LIMIT_DRIFT_ATR = 2.5

_BTC_LIMIT_RENEWALS: Dict[int, int] = {}
_BTC_TP_EXPANDED: set[int] = set()


def _open_btc_positions(cli: MT5Client) -> List[Dict[str, Any]]:
    return [
        p for p in (cli.get_open_positions() or [])
        if "BTC" in str(p.get("symbol", "")).upper()
    ]


def _pending_btc_orders(cli: MT5Client) -> List[Dict[str, Any]]:
    return [
        o for o in (cli.get_pending_orders() or [])
        if "BTC" in str(o.get("symbol", "")).upper()
    ]


def _resolve_btc_account_and_symbol(cli: MT5Client, adapter: Optional[MT5DataAdapter] = None) -> Dict[str, Any]:
    if cli is mt5_client and not cli.is_connected:
        cli.connect()
    login = cli.account_info.get("login") if cli.account_info else None
    is_demo = bool(cli.account_info.get("is_demo", True)) if cli.account_info else True
    adp = adapter or MT5DataAdapter()
    resolved = adp._resolve_symbol("BTCUSD") if cli.is_connected else "BTCUSDm"
    return {
        "login": login or settings.mt5_demo_login,
        "is_demo": is_demo,
        "symbol": resolved or "BTCUSDm",
        "locked_volume": settings.btc_demo_lot,
    }


def validate_ai_btc_order(
    order_kind: str,  # "MARKET" or "LIMIT"
    direction: str,
    entry_price: float,
    sl_price: float,
    tp_price: float,
    current_price: float,
    spread: float,
    atr: float,
    client: Optional[MT5Client] = None,
    adapter: Optional[MT5DataAdapter] = None,
) -> Dict[str, Any]:
    """
    ATR-Scaled Hard Risk Gate enforced strictly in code before ANY BTC AI Trader order reaches MT5:
    1. Strictly Demo-only (blocks Real Cent #160219615 & any live non-Demo account), locks BTCUSDm @ 0.01 Lot
    2. Enforces Single-Position Guard (max 1 open BTC position; isolated from Gold)
    3. Blocks News Blackout and Spread > $18.00 (no Rollover Blackout — BTC trades 24/7)
    4. Enforces Hard SL > 0, directional geometry, ATR-scaled SL [0.6x-2.4x ATR], and R:R >= 1.50
    """
    cli = client or mt5_client
    spec = _resolve_btc_account_and_symbol(cli, adapter=adapter)
    dir_up = str(direction or "").upper()
    kind_up = str(order_kind or "MARKET").upper()

    # 1. Account & Demo Safety Guard
    if settings.mt5_cent_login > 0 and spec["login"] == settings.mt5_cent_login:
        return {
            "valid": False,
            "code": "BLOCKED_CENT_ACCOUNT_GOLD_ONLY",
            "reason": f"Safety Guard: บัญชี Real Cent #{settings.mt5_cent_login} ถูกล็อกไว้เฉพาะทองคำ {settings.xau_cent_symbol} เท่านั้น ห้ามเทรด BTC เด็ดขาด",
        }
    if cli.is_connected and not spec["is_demo"]:
        return {
            "valid": False,
            "code": "BLOCKED_NON_DEMO_ACCOUNT",
            "reason": f"Safety Guard: BTC AI Trader อนุญาตเฉพาะบัญชี Demo เท่านั้น (ปัจจุบัน: #{spec['login']})",
        }

    if dir_up not in ("BUY", "SELL"):
        return {"valid": False, "code": "INVALID_DIRECTION", "reason": f"Direction must be BUY or SELL (got {direction})"}

    # 2. Single-Position Guard (BTC only)
    open_pos = _open_btc_positions(cli)
    if len(open_pos) > 0:
        return {
            "valid": False,
            "code": "BLOCKED_SINGLE_POSITION",
            "reason": f"Single-Position Guard: มีไม้ BTC เปิดอยู่แล้ว ({len(open_pos)} ไม้, Ticket #{open_pos[0].get('ticket')}) ห้ามเปิดซ้อน",
        }

    # 3. News & Spread Guards (No Rollover Blackout on 24/7 BTC)
    in_news, news_msg = is_news_blackout()
    if in_news:
        return {"valid": False, "code": "BLOCKED_NEWS_BLACKOUT", "reason": news_msg}

    spread_ok, spread_msg = is_spread_acceptable(spread, max_allowed_spread=MAX_BTC_SPREAD_USD)
    if not spread_ok:
        return {"valid": False, "code": "BLOCKED_SPREAD_GUARD", "reason": spread_msg}

    # 4. SL/TP Geometry & Limit Placement Validity
    if sl_price <= 0 or tp_price <= 0 or entry_price <= 0:
        return {"valid": False, "code": "MISSING_SL_OR_TP", "reason": "Entry, Hard Stop Loss, and Take Profit must all be > 0."}

    if dir_up == "BUY":
        if not (sl_price < entry_price < tp_price):
            return {
                "valid": False,
                "code": "INVALID_BUY_GEOMETRY",
                "reason": f"BUY requires SL (${sl_price:.2f}) < Entry (${entry_price:.2f}) < TP (${tp_price:.2f}).",
            }
        if kind_up == "LIMIT" and current_price > 0 and entry_price >= current_price:
            return {
                "valid": False,
                "code": "INVALID_BUY_LIMIT_PRICE",
                "reason": f"BUY_LIMIT price (${entry_price:.2f}) must be strictly below current price (${current_price:.2f}).",
            }
    else:
        if not (tp_price < entry_price < sl_price):
            return {
                "valid": False,
                "code": "INVALID_SELL_GEOMETRY",
                "reason": f"SELL requires TP (${tp_price:.2f}) < Entry (${entry_price:.2f}) < SL (${sl_price:.2f}).",
            }
        if kind_up == "LIMIT" and current_price > 0 and entry_price <= current_price:
            return {
                "valid": False,
                "code": "INVALID_SELL_LIMIT_PRICE",
                "reason": f"SELL_LIMIT price (${entry_price:.2f}) must be strictly above current price (${current_price:.2f}).",
            }

    # 5. Dynamic ATR-Scaled SL Bounds & Minimum R:R
    min_sl, max_sl = compute_btc_sl_bounds(atr, spread)
    sl_dist = round(abs(entry_price - sl_price), 2)
    tp_dist = round(abs(tp_price - entry_price), 2)
    if sl_dist < (min_sl - 0.50):
        return {
            "valid": False,
            "code": "REJECTED_SL_TOO_TIGHT",
            "reason": f"ระยะ SL (${sl_dist:.2f}) แคบเกินไปสำหรับความผันผวน BTC (< ${min_sl:.2f} / 0.6x ATR)",
        }
    if sl_dist > (max_sl + 0.50):
        return {
            "valid": False,
            "code": "REJECTED_SL_TOO_WIDE",
            "reason": f"Hard SL Cap: ระยะ SL ${sl_dist:.2f} เกินเพดานปลอดภัย ${max_sl:.2f} (2.4x ATR)",
        }

    rr = round(tp_dist / sl_dist, 2)
    if rr < MIN_BTC_RR_RATIO:
        return {
            "valid": False,
            "code": "REJECTED_POOR_RR",
            "reason": f"Minimum R:R Guard: R:R {rr:.2f} ต่ำกว่าเกณฑ์ขั้นต่ำ {MIN_BTC_RR_RATIO:.2f}",
        }

    return {
        "valid": True,
        "code": "PASSED_HARD_RISK_GATE",
        "symbol": spec["symbol"],
        "locked_volume": spec["locked_volume"],
        "direction": dir_up,
        "entry": round(entry_price, 2),
        "sl": round(sl_price, 2),
        "tp": round(tp_price, 2),
        "sl_distance": sl_dist,
        "tp_distance": tp_dist,
        "min_sl_allowed": min_sl,
        "max_sl_allowed": max_sl,
        "rr_ratio": rr,
    }


def _live_btc_snapshot(cli: MT5Client, symbol: str, direction: str, profile: str = "m15_sniper") -> Dict[str, Any]:
    prof = get_btc_profile(profile)
    setup = scan_btc_setup(profile=prof["name"], client=cli)
    atr = float(setup.get("current_atr") or prof["default_atr"])
    px = float(setup.get("current_price") or 60000.0)
    sp = float(setup.get("spread") or 6.40)
    if cli.is_connected:
        q = cli.get_symbol_quote(symbol)
        if "error" not in q:
            bid = float(q.get("bid") or px)
            ask = float(q.get("ask") or px)
            sp = round(max(ask - bid, 0.0), 2)
            px = ask if direction.upper() == "BUY" else bid
            return {"price": px, "mid": round((bid + ask) / 2.0, 2), "spread": sp, "atr": atr, "setup": setup}
    return {"price": px, "mid": px, "spread": sp, "atr": atr, "setup": setup}


def _save_btc_execution_visual_audit(
    symbol: str,
    profile: str,
    event_tag: str,
    planned_trade: Dict[str, Any],
    reason: str,
    order_result: Dict[str, Any],
    setup: Optional[Dict[str, Any]] = None,
    base_screenshots_dir: Optional[Path] = None,
) -> Optional[Dict[str, str]]:
    try:
        st = setup if (setup and "error" not in setup) else scan_btc_setup(profile=profile)
        if "error" in st:
            return {"audit_warning": st["error"]}
        return render_btc_ai_chart(
            symbol=symbol,
            bars_main=st.get("bars_main", []),
            bars_sub=st.get("bars_sub", []),
            setup_data=st,
            profile=profile,
            event_tag=event_tag,
            planned_trade=planned_trade,
            ai_note=reason,
            extra_audit={"order_result": order_result},
            base_screenshots_dir=base_screenshots_dir,
        )
    except Exception as exc:
        return {"audit_warning": f"Chart audit skipped: {exc}"}


def btc_ai_place_market(
    direction: str,
    sl: float,
    tp: float,
    profile: str = "m15_sniper",
    reason: str = "BTC AI Trader Market Entry",
    client: Optional[MT5Client] = None,
    price_override: Optional[float] = None,
    spread_override: Optional[float] = None,
    atr_override: Optional[float] = None,
    save_chart: bool = True,
    base_screenshots_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    spec = _resolve_btc_account_and_symbol(cli)
    symbol = spec["symbol"]
    mkt = (
        {"price": price_override, "mid": price_override, "spread": spread_override or 6.40, "atr": atr_override or get_btc_profile(profile)["default_atr"], "setup": None}
        if (price_override is not None and atr_override is not None)
        else _live_btc_snapshot(cli, symbol, direction, profile=profile)
    )
    entry_px = price_override if price_override is not None else mkt["price"]
    spread = spread_override if spread_override is not None else mkt["spread"]
    atr = atr_override if atr_override is not None else mkt["atr"]

    gate = validate_ai_btc_order(
        order_kind="MARKET",
        direction=direction,
        entry_price=entry_px,
        sl_price=sl,
        tp_price=tp,
        current_price=entry_px,
        spread=spread,
        atr=atr,
        client=cli,
    )
    if not gate["valid"]:
        return {"success": False, "gate": gate}

    cancelled_pending = []
    for po in _pending_btc_orders(cli):
        if cli.cancel_pending_order(po["ticket"]).get("success"):
            cancelled_pending.append(po["ticket"])
            _BTC_LIMIT_RENEWALS.pop(int(po["ticket"]), None)

    order_res = cli.send_order(
        symbol=gate["symbol"],
        direction=gate["direction"],
        volume=gate["locked_volume"],
        sl_price=gate["sl"],
        tp_price=gate["tp"],
        comment=f"BTCAI MKT [{gate['rr_ratio']:.1f}R]",
    )
    audit = None
    if save_chart and order_res.get("success"):
        audit = _save_btc_execution_visual_audit(
            symbol=gate["symbol"],
            profile=profile,
            event_tag=f"MARKET_{gate['direction']}",
            planned_trade={"entry": order_res.get("price", gate["entry"]), "sl": gate["sl"], "tp": gate["tp"]},
            reason=reason,
            order_result=order_res,
            setup=mkt.get("setup"),
            base_screenshots_dir=base_screenshots_dir,
        )
    return {
        "success": bool(order_res.get("success")),
        "gate": gate,
        "cancelled_stale_limits": cancelled_pending,
        "order": order_res,
        "reason": reason,
        "visual_audit": audit,
    }


def btc_ai_place_limit(
    direction: str,
    price: float,
    sl: float,
    tp: float,
    profile: str = "m15_sniper",
    ttl_minutes: Optional[int] = None,
    reason: str = "BTC AI Trader Limit Pre-placement",
    client: Optional[MT5Client] = None,
    current_price_override: Optional[float] = None,
    spread_override: Optional[float] = None,
    atr_override: Optional[float] = None,
    save_chart: bool = True,
    base_screenshots_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    prof = get_btc_profile(profile)
    cli = client or mt5_client
    spec = _resolve_btc_account_and_symbol(cli)
    symbol = spec["symbol"]
    mkt = (
        {"price": current_price_override, "mid": current_price_override, "spread": spread_override or 6.40, "atr": atr_override or prof["default_atr"], "setup": None}
        if (current_price_override is not None and atr_override is not None)
        else _live_btc_snapshot(cli, symbol, direction, profile=profile)
    )
    curr_px = current_price_override if current_price_override is not None else mkt["mid"]
    spread = spread_override if spread_override is not None else mkt["spread"]
    atr = atr_override if atr_override is not None else mkt["atr"]

    gate = validate_ai_btc_order(
        order_kind="LIMIT",
        direction=direction,
        entry_price=price,
        sl_price=sl,
        tp_price=tp,
        current_price=curr_px,
        spread=spread,
        atr=atr,
        client=cli,
    )
    if not gate["valid"]:
        return {"success": False, "gate": gate}

    raw_ttl = ttl_minutes if ttl_minutes is not None else prof["default_ttl_min"]
    ttl_clamped = max(10, min(int(raw_ttl), 180))

    replaced_tickets = []
    for po in _pending_btc_orders(cli):
        if cli.cancel_pending_order(po["ticket"]).get("success"):
            replaced_tickets.append(po["ticket"])
            _BTC_LIMIT_RENEWALS.pop(int(po["ticket"]), None)

    order_res = cli.send_limit_order(
        symbol=gate["symbol"],
        direction=gate["direction"],
        volume=gate["locked_volume"],
        price=gate["entry"],
        sl_price=gate["sl"],
        tp_price=gate["tp"],
        expiry_minutes=ttl_clamped,
        comment=f"BTCAI LMT [{gate['rr_ratio']:.1f}R]",
    )
    if order_res.get("success") and order_res.get("ticket"):
        _BTC_LIMIT_RENEWALS[int(order_res["ticket"])] = 0

    audit = None
    if save_chart and order_res.get("success"):
        audit = _save_btc_execution_visual_audit(
            symbol=gate["symbol"],
            profile=profile,
            event_tag=f"LIMIT_{gate['direction']}",
            planned_trade={"entry": gate["entry"], "sl": gate["sl"], "tp": gate["tp"]},
            reason=reason,
            order_result=order_res,
            setup=mkt.get("setup"),
            base_screenshots_dir=base_screenshots_dir,
        )
    return {
        "success": bool(order_res.get("success")),
        "gate": gate,
        "replaced_pending_tickets": replaced_tickets,
        "order": order_res,
        "reason": reason,
        "visual_audit": audit,
    }


def btc_ai_modify_sltp(
    ticket: int,
    sl: float,
    tp: float,
    profile: str = "m15_sniper",
    reason: str = "BTC AI Trader SL/TP Management",
    client: Optional[MT5Client] = None,
    atr_override: Optional[float] = None,
) -> Dict[str, Any]:
    prof = get_btc_profile(profile)
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    if sl <= 0:
        return {"success": False, "error": "Hard SL > 0 is mandatory; removing SL is prohibited."}

    pos = next((p for p in _open_btc_positions(cli) if int(p["ticket"]) == int(ticket)), None)
    if not pos:
        return {"success": False, "error": f"Open BTC position #{ticket} not found."}

    atr = atr_override
    if atr is None:
        st = scan_btc_setup(profile=prof["name"], client=cli)
        atr = float(st.get("current_atr") or prof["default_atr"])
    _, max_sl = compute_btc_sl_bounds(atr, spread=6.40)

    open_px = float(pos.get("open_price") or 0.0)
    curr_px = float(pos.get("current_price") or 0.0)
    direction = str(pos.get("direction", "BUY")).upper()

    if direction == "BUY":
        if curr_px > 0 and sl >= curr_px:
            return {"success": False, "error": f"BUY SL (${sl:.2f}) must be below current price (${curr_px:.2f})."}
        if open_px > 0 and (open_px - sl) > (max_sl + 1.0):
            return {"success": False, "error": f"Widening risk beyond ${max_sl:.2f} (2.4x ATR) from entry (${open_px:.2f}) is prohibited."}
    else:
        if curr_px > 0 and sl <= curr_px:
            return {"success": False, "error": f"SELL SL (${sl:.2f}) must be above current price (${curr_px:.2f})."}
        if open_px > 0 and (sl - open_px) > (max_sl + 1.0):
            return {"success": False, "error": f"Widening risk beyond ${max_sl:.2f} (2.4x ATR) from entry (${open_px:.2f}) is prohibited."}

    final_tp = float(tp) if tp > 0 else float(pos.get("tp") or 0.0)
    res = cli.modify_position_sltp(ticket=ticket, sl=round(sl, 2), tp=round(final_tp, 2))
    res["reason"] = reason
    return res


def btc_ai_cancel_limits(
    ticket: int = 0,
    reason: str = "BTC AI Trader Cancel Pending",
    client: Optional[MT5Client] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    targets = _pending_btc_orders(cli)
    if ticket > 0:
        targets = [o for o in targets if int(o["ticket"]) == int(ticket)]

    cancelled = []
    errors = []
    for o in targets:
        tkt = int(o["ticket"])
        res = cli.cancel_pending_order(tkt)
        if res.get("success"):
            cancelled.append(tkt)
            _BTC_LIMIT_RENEWALS.pop(tkt, None)
        else:
            errors.append({"ticket": tkt, "error": res.get("error")})

    return {"success": len(errors) == 0, "cancelled_tickets": cancelled, "errors": errors, "reason": reason}


def btc_ai_close_position(
    ticket: int,
    reason: str = "BTC AI Trader Early Exit",
    client: Optional[MT5Client] = None,
    sync_journal: bool = True,
) -> Dict[str, Any]:
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    pos = next((p for p in _open_btc_positions(cli) if int(p["ticket"]) == int(ticket)), None)
    if not pos:
        return {"success": False, "error": f"Open BTC position #{ticket} not found."}

    res = cli.close_position(ticket)
    res["reason"] = reason
    if res.get("success") and sync_journal:
        try:
            from src.analysis.trade_reviewer import sync_and_review_all
            res["journal_sync"] = sync_and_review_all()
        except Exception as exc:
            res["journal_sync"] = {"warning": str(exc)}
    return res


def manage_btc_positions(
    client: Optional[MT5Client] = None,
    be_trigger_r: float = 1.20,
    spread: float = 6.40,
    enable_dynamic_tp: bool = False,
    bars_sub: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """
    Auto Break-Even & Backtest-Validated Dynamic TP Expansion Guard strictly for open BTC positions:
    1. Dynamic TP Expansion (enabled on `m15_sniper` only, max 1x per ticket):
       When floating gain >= 90% of TP distance AND latest sub-bar shows directional momentum
       (body/range >= 0.45), expand TP by +1.0R (estimated from TP/2 if BE already locked) and
       lock Hard SL at 80% of original TP distance as a broker-side Profit Floor.
    2. Auto Break-Even:
       Locks SL at `entry +/- max(1.5x spread, 0.08x risk)` once floating gain >= `be_trigger_r`.
    """
    cli = client or mt5_client
    actions_taken: List[str] = []
    for p in _open_btc_positions(cli):
        tkt = int(p["ticket"])
        direction = str(p.get("direction", "BUY")).upper()
        open_px = float(p.get("open_price") or 0.0)
        curr_px = float(p.get("current_price") or 0.0)
        sl = float(p.get("sl") or 0.0)
        tp = float(p.get("tp") or 0.0)
        if open_px <= 0 or curr_px <= 0 or sl <= 0:
            continue

        # 1. Dynamic TP Expansion + 80% Profit Floor (once per ticket)
        if enable_dynamic_tp and tp > 0 and tkt not in _BTC_TP_EXPANDED:
            tp_dist = (tp - open_px) if direction == "BUY" else (open_px - tp)
            gain = (curr_px - open_px) if direction == "BUY" else (open_px - curr_px)
            mom_ok = True
            if bars_sub:
                lb = bars_sub[-1]
                rng = max(float(lb.high) - float(lb.low), 0.01)
                body = (float(lb.close) - float(lb.open)) if direction == "BUY" else (float(lb.open) - float(lb.close))
                mom_ok = (body > 0) and ((body / rng) >= 0.45)

            if tp_dist > 20.0 and mom_ok and gain >= (tp_dist * 0.90):
                # Estimate 1R from initial SL if still below entry, else ~tp_dist / 2.0
                if direction == "BUY" and sl < open_px:
                    est_r = open_px - sl
                elif direction == "SELL" and sl > open_px:
                    est_r = sl - open_px
                else:
                    est_r = tp_dist / 2.0

                floor_gain = tp_dist * 0.80
                if direction == "BUY":
                    new_sl = round(max(sl, open_px + floor_gain), 2)
                    new_tp = round(tp + est_r, 2)
                    safe_floor = new_sl <= (curr_px - max(spread * 1.5, 10.0))
                else:
                    new_sl = round(min(sl, open_px - floor_gain), 2)
                    new_tp = round(tp - est_r, 2)
                    safe_floor = new_sl >= (curr_px + max(spread * 1.5, 10.0))

                if safe_floor and cli.modify_position_sltp(tkt, new_sl, new_tp).get("success"):
                    _BTC_TP_EXPANDED.add(tkt)
                    actions_taken.append(
                        f"BTC_DYNAMIC_TP_EXPANDED #{tkt}: {direction} TP {tp:.2f} -> {new_tp:.2f} | Profit Floor SL -> {new_sl:.2f}"
                    )
                    continue

        # 2. Standard Auto Break-Even Lock
        if direction == "BUY":
            if sl >= open_px:
                continue
            init_risk = open_px - sl
            gain = curr_px - open_px
            if init_risk > 1.0 and (gain / init_risk) >= be_trigger_r:
                be_buf = round(max(spread * 1.5, init_risk * 0.08), 2)
                new_sl = round(open_px + be_buf, 2)
                if new_sl < curr_px and cli.modify_position_sltp(tkt, new_sl, tp).get("success"):
                    actions_taken.append(f"BTC_BE_LOCKED #{tkt}: BUY SL {sl:.2f} -> {new_sl:.2f} (+{gain / init_risk:.2f}R)")
        else:
            if sl <= open_px:
                continue
            init_risk = sl - open_px
            gain = open_px - curr_px
            if init_risk > 1.0 and (gain / init_risk) >= be_trigger_r:
                be_buf = round(max(spread * 1.5, init_risk * 0.08), 2)
                new_sl = round(open_px - be_buf, 2)
                if new_sl > curr_px and cli.modify_position_sltp(tkt, new_sl, tp).get("success"):
                    actions_taken.append(f"BTC_BE_LOCKED #{tkt}: SELL SL {sl:.2f} -> {new_sl:.2f} (+{gain / init_risk:.2f}R)")

    return {"actions_taken": actions_taken}


def _detect_direct_sub_impulse(bars_sub: List[Any], main_atr: float) -> Dict[str, bool]:
    if not bars_sub:
        return {"bear_knife": False, "bull_rocket": False}
    sub_atr = max(main_atr * 0.60, 30.0)
    recent_2 = bars_sub[-2:] if len(bars_sub) >= 2 else bars_sub[-1:]
    bear_knife = False
    bull_rocket = False
    for b in recent_2:
        rng = max(float(b.high) - float(b.low), 0.01)
        body = float(b.close) - float(b.open)
        if body < 0 and (rng >= 1.75 * sub_atr) and (abs(body) / rng >= 0.70):
            bear_knife = True
        if body > 0 and (rng >= 1.75 * sub_atr) and (abs(body) / rng >= 0.70):
            bull_rocket = True
    return {"bear_knife": bear_knife, "bull_rocket": bull_rocket}


def protect_btc_pending_limits(
    setup: Dict[str, Any],
    cli: MT5Client,
    sub_bars_override: Optional[List[Any]] = None,
    lease_minutes: int = 30,
) -> Dict[str, Any]:
    """
    Watchdog-only protection for BTC AI Trader's pending orders:
    - Cancels immediately on open BTC position, News blackout, Spread > $18.00,
      Volatility spike, Knife Guard / Rocket Surge, structural SL break, TP reached before fill, or excessive drift.
    - Renews Dead Man's Switch lease up to 5 times.
    """
    pending = _pending_btc_orders(cli)
    if not pending:
        return {"cancelled": [], "renewed": [], "actions": []}

    has_open = len(_open_btc_positions(cli)) > 0
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 220.0)
    live_range = float(setup.get("live_bar_range") or 0.0)
    spread = float(setup.get("spread") or 6.40)
    status = str(setup.get("status", ""))

    bars_sub = sub_bars_override if sub_bars_override is not None else (setup.get("bars_sub") or [])
    sub_imp = _detect_direct_sub_impulse(bars_sub[-4:] if bars_sub else [], curr_atr)

    in_news, news_reason = is_news_blackout()
    spread_ok, spread_reason = is_spread_acceptable(spread, max_allowed_spread=MAX_BTC_SPREAD_USD)
    in_spike, spike_reason = is_volatility_spike(live_range, curr_atr, spike_multiplier=2.2)

    cancelled: List[int] = []
    renewed: List[int] = []
    actions: List[str] = []

    for o in pending:
        tkt = int(o["ticket"])
        odir = str(o.get("direction", "")).upper()
        oprice = float(o.get("price") or 0.0)
        osl = float(o.get("sl") or 0.0)
        otp = float(o.get("tp") or 0.0)
        near_limit = (curr_price > 0 and oprice > 0 and abs(curr_price - oprice) <= max(0.60 * curr_atr, 80.0))

        cancel_why = None
        if has_open:
            cancel_why = "Single-Position Guard: มีไม้ BTC เปิดอยู่แล้ว"
        elif in_news:
            cancel_why = news_reason
        elif not spread_ok:
            cancel_why = spread_reason
        elif in_spike:
            cancel_why = spike_reason
        elif odir == "BUY" and (status == "REJECTED_FALLING_KNIFE" or (near_limit and sub_imp["bear_knife"])):
            cancel_why = "Knife Guard: ตรวจพบแท่งทุบแรงใกล้จุดเข้า ชัก Buy Limit หนีทันที"
        elif odir == "SELL" and (status == "REJECTED_ROCKET_SURGE" or (near_limit and sub_imp["bull_rocket"])):
            cancel_why = "Rocket Guard: ตรวจพบแท่งพุ่งแรงใกล้จุดเข้า ชัก Sell Limit หนีทันที"
        elif odir == "BUY" and osl > 0 and curr_price > 0 and curr_price <= osl:
            cancel_why = f"ราคาหลุดแนว SL (${curr_price:.2f} <= ${osl:.2f}) โครงสร้างเสีย"
        elif odir == "SELL" and osl > 0 and curr_price > 0 and curr_price >= osl:
            cancel_why = f"ราคาทะลุแนว SL (${curr_price:.2f} >= ${osl:.2f}) โครงสร้างเสีย"
        elif odir == "BUY" and otp > 0 and curr_price > 0 and curr_price >= otp:
            cancel_why = f"ราคาวิ่งถึงเป้า TP (${curr_price:.2f} >= ${otp:.2f}) ก่อนรับไม้ — ยกเลิก Limit"
        elif odir == "SELL" and otp > 0 and curr_price > 0 and curr_price <= otp:
            cancel_why = f"ราคาวิ่งถึงเป้า TP (${curr_price:.2f} <= ${otp:.2f}) ก่อนรับไม้ — ยกเลิก Limit"
        elif curr_price > 0 and oprice > 0 and abs(curr_price - oprice) > (MAX_BTC_LIMIT_DRIFT_ATR * curr_atr):
            cancel_why = f"ราคาวิ่งห่างจาก Limit เกิน {MAX_BTC_LIMIT_DRIFT_ATR}x ATR"

        if cancel_why:
            if cli.cancel_pending_order(tkt).get("success"):
                cancelled.append(tkt)
                _BTC_LIMIT_RENEWALS.pop(tkt, None)
                actions.append(f"EMERGENCY_CANCEL #{tkt}: {cancel_why}")
            continue

        exp_ts = o.get("expiration")
        now_ts = int(datetime.now(timezone.utc).timestamp())
        should_renew = False
        if isinstance(exp_ts, (int, float)) and exp_ts > 0:
            should_renew = (exp_ts - now_ts) <= 240
        elif o.get("expiry_time"):
            try:
                dt_exp = datetime.fromisoformat(str(o["expiry_time"]).replace("Z", "+00:00"))
                should_renew = (dt_exp.timestamp() - now_ts) <= 240
            except Exception:
                should_renew = False

        if should_renew:
            used = _BTC_LIMIT_RENEWALS.get(tkt, 0)
            if used >= MAX_BTC_LIMIT_RENEWALS:
                if cli.cancel_pending_order(tkt).get("success"):
                    cancelled.append(tkt)
                    _BTC_LIMIT_RENEWALS.pop(tkt, None)
                    actions.append(f"EXPIRED_MAX_RENEWALS #{tkt}: ครบโควตาต่อเวลา {MAX_BTC_LIMIT_RENEWALS} รอบ")
            else:
                if cli.renew_pending_order_expiry(tkt, additional_minutes=lease_minutes).get("success"):
                    _BTC_LIMIT_RENEWALS[tkt] = used + 1
                    renewed.append(tkt)
                    actions.append(f"RENEWED_LEASE #{tkt}: ต่ออายุ {lease_minutes} นาที ({used + 1}/{MAX_BTC_LIMIT_RENEWALS})")

    return {"cancelled": cancelled, "renewed": renewed, "actions": actions}


def _seconds_to_next_sub_close(sub_minutes: int = 5, now_utc: Optional[datetime] = None, buffer_sec: float = 3.0) -> float:
    dt = now_utc or datetime.now(timezone.utc)
    period_sec = max(1, int(sub_minutes)) * 60
    elapsed_in_bar = (dt.minute % sub_minutes) * 60 + dt.second + (dt.microsecond / 1_000_000.0)
    rem = float(period_sec) - elapsed_in_bar + buffer_sec
    return round(max(10.0, rem), 1)


def _check_btc_pending_limit_approach(
    pending_orders: List[Dict[str, Any]],
    setup: Dict[str, Any],
    limit_approach_atr: float,
    guard_ticket: int = 0,
) -> Optional[Dict[str, Any]]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 220.0)
    if curr_price <= 0 or not pending_orders:
        return None

    threshold = max(25.0, max(0.0, limit_approach_atr) * max(curr_atr, 50.0))
    for o in pending_orders:
        tkt = int(o["ticket"])
        if guard_ticket > 0 and tkt == int(guard_ticket):
            continue
        oprice = float(o.get("price") or 0.0)
        odir = str(o.get("direction", "")).upper()
        if oprice <= 0:
            continue
        dist = abs(curr_price - oprice)
        if dist <= threshold:
            return {
                "ticket": tkt,
                "direction": odir,
                "price": oprice,
                "sl": float(o.get("sl") or 0.0),
                "tp": float(o.get("tp") or 0.0),
                "distance_usd": round(dist, 2),
                "threshold_usd": round(threshold, 2),
                "detail": (
                    f"ราคา BTC เข้าใกล้ {odir} Limit #{tkt} ที่ ${oprice:.2f} "
                    f"(ปัจจุบัน ${curr_price:.2f}, ห่าง ${dist:.2f} <= ${threshold:.2f}) — ปลุก AI ตรวจแท่งเทียน/Chop/ข่าวก่อนแมตช์"
                ),
            }
    return None


def _check_btc_zone_proximity(
    setup: Dict[str, Any],
    proximity_atr: float,
    pending_orders: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 220.0)
    if curr_price <= 0 or curr_atr <= 0:
        return None

    pending_dirs = {str(o.get("direction", "")).upper() for o in (pending_orders or [])}

    nd = setup.get("nearest_demand")
    if nd and "BUY" not in pending_dirs:
        zl, zh = float(nd["zone_low"]), float(nd["zone_high"])
        if (zl - 0.35 * curr_atr) <= curr_price <= (zh + proximity_atr * curr_atr):
            return f"ราคา BTC จ่อโซน Demand ({nd.get('pattern')} ${zl:.1f}-${zh:.1f}, ปัจจุบัน ${curr_price:.1f})"

    ns = setup.get("nearest_supply")
    if ns and "SELL" not in pending_dirs:
        zl, zh = float(ns["zone_low"]), float(ns["zone_high"])
        if (zl - proximity_atr * curr_atr) <= curr_price <= (zh + 0.35 * curr_atr):
            return f"ราคา BTC จ่อโซน Supply ({ns.get('pattern')} ${zl:.1f}-${zh:.1f}, ปัจจุบัน ${curr_price:.1f})"

    return None


def _check_btc_sub_zone_proximity(
    bars_sub: List[Any],
    setup: Dict[str, Any],
    sub_label: str = "5m",
    pending_orders: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 220.0)
    if curr_price <= 0 or curr_atr <= 0 or not bars_sub:
        return None

    sub_atr = max(curr_atr * 0.60, 30.0)
    prox_band = max(40.0, 0.45 * sub_atr)
    pending_dirs = {str(o.get("direction", "")).upper() for o in (pending_orders or [])}
    sub_map = extract_fresh_sub_zones(bars_sub, curr_price, curr_atr, sub_label=sub_label)

    md = sub_map.get("nearest_sub_demand")
    if md and "BUY" not in pending_dirs:
        zl, zh = float(md["zone_low"]), float(md["zone_high"])
        opp_s = [
            float(s["zone_low"])
            for s in (sub_map.get("nearest_sub_supply"), setup.get("nearest_supply"))
            if s and float(s["zone_low"]) > zh
        ]
        headroom = (min(opp_s) - zh) if opp_s else 99999.0
        min_space = max((zh - zl) * MIN_BTC_RR_RATIO, sub_atr * 1.2)
        if headroom >= min_space and (zl - 0.25 * sub_atr) <= curr_price <= (zh + prox_band):
            return f"ราคา BTC จ่อโซนย่อย {sub_label} Demand ({md.get('pattern')} ${zl:.1f}-${zh:.1f}, ปัจจุบัน ${curr_price:.1f})"

    ms = sub_map.get("nearest_sub_supply")
    if ms and "SELL" not in pending_dirs:
        zl, zh = float(ms["zone_low"]), float(ms["zone_high"])
        opp_d = [
            float(d["zone_high"])
            for d in (sub_map.get("nearest_sub_demand"), setup.get("nearest_demand"))
            if d and float(d["zone_high"]) < zl
        ]
        headroom = (zl - max(opp_d)) if opp_d else 99999.0
        min_space = max((zh - zl) * MIN_BTC_RR_RATIO, sub_atr * 1.2)
        if headroom >= min_space and (zl - prox_band) <= curr_price <= (zh + 0.25 * sub_atr):
            return f"ราคา BTC จ่อโซนย่อย {sub_label} Supply ({ms.get('pattern')} ${zl:.1f}-${zh:.1f}, ปัจจุบัน ${curr_price:.1f})"

    return None


def wait_for_trigger(
    profile: str = "m15_sniper",
    poll_sec: float = 20.0,
    max_wait_sec: float = 1800.0,
    proximity_atr: float = 0.80,
    limit_approach_atr: float = 0.35,
    displacement_atr: float = 1.0,
    guard_ticket: int = 0,
    sniper_sub: bool = False,
    sync_next_sub: bool = False,
    log_progress: bool = True,
    client: Optional[MT5Client] = None,
    setup_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    sub_bars_fn: Optional[Callable[[str], List[Any]]] = None,
    context_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """
    Event-Driven 20s Radar & Safety Watchdog for BTC/USD AI Trader Mode (0 AI tokens while waiting).
    """
    prof = get_btc_profile(profile)
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    if sync_next_sub:
        sniper_sub = True
        max_wait_sec = _seconds_to_next_sub_close(sub_minutes=prof["sub_minutes"])

    init_open_tickets = {int(p["ticket"]) for p in _open_btc_positions(cli)}
    init_pending_tickets = {int(o["ticket"]) for o in _pending_btc_orders(cli)}

    if log_progress:
        print(
            f"[BTC-AI-Radar:{prof['name']}] Started | poll={poll_sec:.0f}s | max_wait={max_wait_sec:.0f}s | "
            f"prox={proximity_atr:.2f}xATR | limit_approach={limit_approach_atr:.2f}xATR | "
            f"BE=+{prof['be_trigger_r']:.2f}R | guard_ticket={guard_ticket or 'none'}",
            file=sys.stderr,
            flush=True,
        )

    start_mono = time.monotonic()
    elapsed = 0.0
    accumulated_actions: List[str] = []
    wake_reason = "HEARTBEAT_TIMEOUT"
    wake_detail = f"ครบรอบตรวจสุขภาพพอร์ต BTC ({int(max_wait_sec)}s)"
    journal_sync_res = None
    last_setup: Dict[str, Any] = {}
    planned_trade_overlay: Optional[Dict[str, Any]] = None
    start_price: Optional[float] = None
    init_sub_bar_time: Any = None
    init_live_rng: float = 0.0
    momentum_spike_triggered: bool = False
    poll_iter = 0

    while True:
        last_setup = setup_fn() if setup_fn is not None else scan_btc_setup(profile=prof["name"], client=cli)
        symbol = str(last_setup.get("mt5_symbol") or last_setup.get("symbol") or "BTCUSDm")
        bars_sub: List[Any] = (
            sub_bars_fn(symbol) if sub_bars_fn is not None else (last_setup.get("bars_sub") or [])
        )
        c_sp = float(last_setup.get("spread") or 6.40)

        # 1. Auto Break-Even & Dynamic TP Expansion Guard (Dynamic TP enabled on m15_sniper only per backtest)
        pos_guard = manage_btc_positions(
            client=cli,
            be_trigger_r=prof["be_trigger_r"],
            spread=c_sp,
            enable_dynamic_tp=(prof["name"] == "m15_sniper"),
            bars_sub=bars_sub,
        )
        for act in pos_guard.get("actions_taken", []):
            accumulated_actions.append(act)

        # 2. Protect Pending BTC Limits (Knife Guard, Spread Guard, Lease Renewal)
        lim_guard = protect_btc_pending_limits(
            last_setup,
            cli,
            sub_bars_override=bars_sub[-4:] if bars_sub else None,
            lease_minutes=prof["default_ttl_min"],
        )
        for act in lim_guard.get("actions", []):
            accumulated_actions.append(act)

        live_open = _open_btc_positions(cli)
        live_pendings = _pending_btc_orders(cli)
        curr_open_tickets = {int(p["ticket"]) for p in live_open}
        curr_pending_tickets = {int(o["ticket"]) for o in live_pendings}
        c_px = float(last_setup.get("current_price") or 0.0)
        curr_atr = float(last_setup.get("current_atr") or prof["default_atr"])
        live_rng = float(last_setup.get("live_bar_range") or 0.0)

        if start_price is None and c_px > 0:
            start_price = c_px
            init_sub_bar_time = bars_sub[-1].open_time if bars_sub else None
            init_live_rng = live_rng

        if log_progress:
            now_bkk = datetime.now(TZ_BANGKOK).strftime("%H:%M:%S")
            pend_txt = (
                ",".join(f"#{o['ticket']}@{float(o.get('price', 0)):.1f}" for o in live_pendings)
                if live_pendings
                else "0"
            )
            print(
                f"[BTC-AI-Radar {now_bkk}] Price ${c_px:.2f} | Spread ${c_sp:.2f} | "
                f"Open: {len(curr_open_tickets)} | Pending: {pend_txt}",
                file=sys.stderr,
                flush=True,
            )

        # Wake A: Position closed
        closed_tickets = init_open_tickets - curr_open_tickets
        if closed_tickets:
            wake_reason = "POSITION_CLOSED"
            wake_detail = f"ไม้ BTC ที่ถืออยู่ถูกปิดแล้ว (Ticket: {sorted(closed_tickets)})"
            try:
                from src.analysis.trade_reviewer import sync_and_review_all
                journal_sync_res = sync_and_review_all()
            except Exception as exc:
                journal_sync_res = {"warning": str(exc)}
            break

        # Wake B: Limit filled
        newly_opened = curr_open_tickets - init_open_tickets
        if newly_opened:
            wake_reason = "LIMIT_ORDER_FILLED"
            wake_detail = f"Pending Limit BTC ถูกเกี่ยวเปิดเป็นสถานะจริงแล้ว (Ticket: {sorted(newly_opened)})"
            break

        # Wake C: Emergency cancel by Watchdog
        if lim_guard.get("cancelled"):
            wake_reason = "LIMIT_EMERGENCY_CANCELLED"
            wake_detail = "; ".join(lim_guard["actions"])
            break

        if init_pending_tickets and not curr_pending_tickets and not curr_open_tickets:
            wake_reason = "LIMIT_EXPIRED_ON_BROKER"
            wake_detail = f"คำสั่ง Pending Limit BTC หมดอายุ TTL บนโบรกเกอร์แล้ว ({sorted(init_pending_tickets)})"
            break

        # Wake C2: Pre-Fill Inspection when approaching Limit
        if live_pendings and not curr_open_tickets:
            approach = _check_btc_pending_limit_approach(
                live_pendings,
                last_setup,
                limit_approach_atr=limit_approach_atr,
                guard_ticket=guard_ticket,
            )
            if approach:
                wake_reason = "LIMIT_APPROACHING"
                wake_detail = approach["detail"]
                planned_trade_overlay = {
                    "entry": approach["price"],
                    "sl": approach["sl"],
                    "tp": approach["tp"],
                }
                break

        in_news, _ = is_news_blackout()

        # Wake D: Zone Proximity & Momentum Alert
        if not sniper_sub and not curr_open_tickets and not in_news:
            prox_msg = _check_btc_zone_proximity(last_setup, proximity_atr=proximity_atr, pending_orders=live_pendings)
            if prox_msg:
                wake_reason = "ZONE_PROXIMITY"
                wake_detail = prox_msg
                break

            if bars_sub:
                sub_prox = _check_btc_sub_zone_proximity(
                    bars_sub, last_setup, sub_label=prof["sub_label"], pending_orders=live_pendings
                )
                if sub_prox:
                    wake_reason = "SUB_ZONE_PROXIMITY"
                    wake_detail = sub_prox
                    break

            if poll_iter > 0 and curr_atr > 0:
                curr_sub_time = bars_sub[-1].open_time if bars_sub else None
                spike_thresh = 0.95 * curr_atr
                if live_rng >= spike_thresh and (init_live_rng < spike_thresh or curr_sub_time != init_sub_bar_time):
                    momentum_spike_triggered = True
                    wake_reason = "MARKET_MOMENTUM_ALERT"
                    wake_detail = f"แท่ง {prof['sub_label']} กระชากแรง (${live_rng:.1f} >= 0.95x ATR ที่ ${c_px:.1f}) — ปลุก AI อัปเดตแผน"
                    break
                if displacement_atr > 0 and start_price and c_px > 0:
                    moved = abs(c_px - start_price)
                    if moved >= (displacement_atr * curr_atr):
                        wake_reason = "MARKET_MOMENTUM_ALERT"
                        wake_detail = f"ราคา BTC ขยับ ${moved:.1f} (>= {displacement_atr:.2f}x ATR) — ปลุก AI อัปเดตแผน"
                        break

        # Wake E: Volatility spike while holding position
        if curr_open_tickets and curr_atr > 0 and live_rng >= (1.6 * curr_atr):
            wake_reason = "OPEN_POSITION_VOLATILITY_ALERT"
            wake_detail = f"กราฟแกว่งแรง (${live_rng:.1f} >= 1.6x ATR) ขณะถือไม้ BTC ให้ AI ตรวจทรงกราฟ"
            break

        elapsed = time.monotonic() - start_mono
        if elapsed >= max_wait_sec:
            wake_reason = "SNIPER_SUB_BAR_CHECK" if sniper_sub else "HEARTBEAT_TIMEOUT"
            wake_detail = (
                f"ครบรอบรอจบแท่ง {prof['sub_label']} ({int(elapsed)}s)"
                if sniper_sub
                else f"ครบรอบตรวจสุขภาพพอร์ต BTC ({int(elapsed)}s)"
            )
            break

        step_sleep = min(poll_sec, max(0.05, max_wait_sec - elapsed))
        sleep_fn(step_sleep)
        poll_iter += 1
        elapsed = time.monotonic() - start_mono

    if log_progress:
        print(f"[BTC-AI-Radar] Wakeup -> {wake_reason}: {wake_detail}", file=sys.stderr, flush=True)

    should_draw_chart = wake_reason in (
        "ZONE_PROXIMITY",
        "SUB_ZONE_PROXIMITY",
        "LIMIT_APPROACHING",
        "SNIPER_SUB_BAR_CHECK",
        "LIMIT_ORDER_FILLED",
        "OPEN_POSITION_VOLATILITY_ALERT",
    ) or (wake_reason == "MARKET_MOMENTUM_ALERT" and momentum_spike_triggered)

    ctx_builder = context_fn or build_btc_ai_context
    ctx_kwargs: Dict[str, Any] = {
        "profile": prof["name"],
        "include_chart": should_draw_chart,
        "event_tag": wake_reason,
        "note": wake_detail,
        "client": cli,
        "setup_override": last_setup if last_setup else None,
    }
    if planned_trade_overlay:
        ctx_kwargs["planned_trade"] = planned_trade_overlay
    ctx = ctx_builder(**ctx_kwargs)

    return {
        "profile": prof["name"],
        "wakeup_reason": wake_reason,
        "wakeup_detail": wake_detail,
        "waited_seconds": round(elapsed, 1),
        "watchdog_actions": accumulated_actions,
        "journal_sync": journal_sync_res,
        "context": ctx,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="BTC/USD AI Trader Mode Standalone Bridge (Mode 2)")
    parser.add_argument(
        "action",
        choices=["context", "place-market", "place-limit", "modify-sltp", "cancel-limit", "close", "wait-for-trigger"],
    )
    parser.add_argument("--profile", choices=["m15_sniper", "h1_swing"], default="m15_sniper")
    parser.add_argument("--direction", type=str, default="BUY")
    parser.add_argument("--price", type=float, default=0.0, help="Limit entry price")
    parser.add_argument("--sl", type=float, default=0.0, help="Mandatory Hard Stop Loss price")
    parser.add_argument("--tp", type=float, default=0.0, help="Take Profit price")
    parser.add_argument("--ttl", type=int, default=0, help="Pending Limit expiry minutes (0 = profile default)")
    parser.add_argument("--ticket", type=int, default=0)
    parser.add_argument("--chart", action="store_true", default=False, help="Render Base-anchored dual chart")
    parser.add_argument("--reason", "--note", dest="reason", type=str, default="")
    parser.add_argument("--poll", type=float, default=20.0, help="Radar poll interval in seconds")
    parser.add_argument("--max-wait", type=float, default=1800.0, help="Max wait seconds before heartbeat wakeup")
    parser.add_argument("--proximity-atr", type=float, default=0.80)
    parser.add_argument("--limit-approach-atr", type=float, default=0.35)
    parser.add_argument("--displacement-atr", type=float, default=1.0)
    parser.add_argument("--guard-ticket", type=int, default=0)
    parser.add_argument("--sniper-sub", action="store_true", default=False)
    parser.add_argument("--sync-next-sub", action="store_true", default=False)

    args = parser.parse_args()

    if args.action == "context":
        res = build_btc_ai_context(profile=args.profile, include_chart=args.chart, event_tag="MANUAL_CONTEXT", note=args.reason)
    elif args.action == "place-market":
        res = btc_ai_place_market(direction=args.direction, sl=args.sl, tp=args.tp, profile=args.profile, reason=args.reason or "BTC AI Market Entry")
    elif args.action == "place-limit":
        res = btc_ai_place_limit(
            direction=args.direction,
            price=args.price,
            sl=args.sl,
            tp=args.tp,
            profile=args.profile,
            ttl_minutes=args.ttl if args.ttl > 0 else None,
            reason=args.reason or "BTC AI Limit Entry",
        )
    elif args.action == "modify-sltp":
        res = btc_ai_modify_sltp(ticket=args.ticket, sl=args.sl, tp=args.tp, profile=args.profile, reason=args.reason or "BTC AI Modify SL/TP")
    elif args.action == "cancel-limit":
        res = btc_ai_cancel_limits(ticket=args.ticket, reason=args.reason or "BTC AI Cancel Limit")
    elif args.action == "close":
        res = btc_ai_close_position(ticket=args.ticket, reason=args.reason or "BTC AI Early Close")
    elif args.action == "wait-for-trigger":
        res = wait_for_trigger(
            profile=args.profile,
            poll_sec=args.poll,
            max_wait_sec=args.max_wait,
            proximity_atr=args.proximity_atr,
            limit_approach_atr=args.limit_approach_atr,
            displacement_atr=args.displacement_atr,
            guard_ticket=args.guard_ticket,
            sniper_sub=args.sniper_sub,
            sync_next_sub=args.sync_next_sub,
        )
    else:
        res = {"error": f"Unknown action: {args.action}"}

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
