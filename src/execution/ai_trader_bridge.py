"""
Standalone CLI Bridge, Hard Risk Gate, and 20s Event-Driven Wakeup Radar for XAU/USD AI Trader Mode (Mode 2).
Designed for 0% modification to Mode 1 (`agent_bridge.py` / `gold-loop`).
"""

import argparse
from decimal import Decimal, ROUND_DOWN
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import settings
from src.data.base import TimeFrame
from src.data.mt5_adapter import MT5DataAdapter
from src.execution.mt5_client import MT5Client, mt5_client
from src.execution.order_registry import STRATEGY_VERSION, infer_entry_pattern, record_order
from src.analysis.gold_strategy import MIN_GOLD_SL_USD, MAX_GOLD_SL_USD, MIN_GOLD_RR_RATIO, scan_gold_setup
from src.analysis.gold_position_manager import manage_gold_positions
from src.analysis.indicators import calculate_atr, calculate_ema
from src.analysis.regime import evaluate_gold_regime
from src.analysis.gold_ai_context import (
    build_gold_ai_context,
    extract_fresh_m5_zones,
    render_gold_ai_chart,
    render_gold_zoom_chart,
)
from src.risk.news_guard import (
    TZ_BANGKOK,
    is_news_blackout,
    is_rollover_blackout,
    is_spread_acceptable,
    is_volatility_spike,
)

MAX_ALLOWED_SPREAD_USD = settings.xau_max_spread_usd
MAX_AI_LIMIT_RENEWALS = 5
MAX_LIMIT_DRIFT_ATR = 2.0
A_PLUS_ELIGIBLE_TIERS = {
    "GOLDEN_ZONE_CONFLUENCE",
    "NEARBY_GOLDEN_ZONE_SHIFT",
    "H1_ROLE_REVERSAL",
    "H1_KEY_ZONE",
}


def _is_a_plus_key_zone(entry_tier: Optional[str]) -> bool:
    tier_norm = str(entry_tier or "").strip().upper()
    if not tier_norm:
        return False
    if tier_norm in A_PLUS_ELIGIBLE_TIERS:
        return True
    return (
        "GOLDEN_ZONE" in tier_norm
        or "ROLE_REVERSAL" in tier_norm
        or tier_norm.startswith("H1_")
    )


def _resolve_effective_risk_pct(
    risk_tier: str,
    rr: float,
    entry_tier: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Resolve effective % risk per trade (Normal 2% vs A+ High-Conviction 3%):
    - Never exceeds `xau_high_conviction_risk_pct` (3%) or `xau_target_risk_pct` (2%).
    - If AI requests `high` (3%) without passing Python's A+ Key-Zone + Min R:R gate,
      safely auto-downgrades to `normal` (2%) instead of blocking a valid normal trade.
    """
    base_pct = float(settings.xau_target_risk_pct)
    high_pct = max(base_pct, float(settings.xau_high_conviction_risk_pct))
    min_rr_a_plus = float(settings.xau_high_conviction_min_rr)
    req = str(risk_tier or "normal").strip().lower()
    if req != "high":
        return {
            "requested_tier": "normal",
            "effective_tier": "normal",
            "target_risk_pct": base_pct,
            "downgraded": False,
            "note": None,
        }

    reasons: List[str] = []
    if rr < min_rr_a_plus:
        reasons.append(f"R:R {rr:.2f} < {min_rr_a_plus:.2f}")
    if not _is_a_plus_key_zone(entry_tier):
        reasons.append(
            f"entry_tier '{entry_tier or 'none'}' ไม่ใช่จุดสำคัญ A+ (ต้องเป็น GOLDEN_ZONE / H1_ROLE_REVERSAL / H1_KEY_ZONE)"
        )

    if reasons:
        return {
            "requested_tier": "high",
            "effective_tier": "normal",
            "target_risk_pct": base_pct,
            "downgraded": True,
            "note": f"Auto-downgraded risk tier high -> normal ({base_pct:.2f}%): " + "; ".join(reasons),
        }

    return {
        "requested_tier": "high",
        "effective_tier": "high",
        "target_risk_pct": high_pct,
        "downgraded": False,
        "note": f"A+ High-Conviction unlocked ({str(entry_tier).upper()}, R:R {rr:.2f} >= {min_rr_a_plus:.2f}) -> {high_pct:.2f}%",
    }

logger = logging.getLogger("ai_trader_bridge")
_AI_LIMIT_RENEWALS: Dict[int, int] = {}


def _capture_entry_regime(
    symbol: str,
    cli: MT5Client,
    regime_override: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Capture closed-bar quantitative regime snapshot at order placement time (Phase 3).
    Never raises and never blocks trading if offline/unavailable.
    """
    if not settings.enable_regime_filter:
        return None
    if regime_override is not None:
        return regime_override
    if not cli.is_connected:
        return None
    try:
        adp = MT5DataAdapter()
        bars_15m = adp.get_bars(symbol, TimeFrame.M15, limit=140)
        bars_h1 = adp.get_bars(symbol, TimeFrame.H1, limit=60)
        return evaluate_gold_regime(bars_15m, bars_h1)
    except Exception as exc:
        logger.debug(f"Regime capture skipped for {symbol}: {exc}")
        return None


def _capture_entry_market_guards(
    symbol: str,
    cli: MT5Client,
    regime_override: Optional[Dict[str, Any]] = None,
    atr_m15_override: Optional[float] = None,
    h1_trend_override: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Capture closed-bar regime, M15 ATR, and H1 trend snapshot at order placement time (v20261208-1).
    Never raises; gracefully returns None fields when offline/disconnected (preserving mock unit tests).
    """
    regime_snap: Optional[Dict[str, Any]] = regime_override
    atr_m15_val: Optional[float] = float(atr_m15_override) if atr_m15_override is not None else None
    h1_trend_val: Optional[str] = str(h1_trend_override).upper() if h1_trend_override else None

    need_fetch = cli.is_connected and (
        (settings.enable_regime_filter and regime_snap is None)
        or atr_m15_val is None
        or h1_trend_val is None
    )
    if need_fetch:
        try:
            adp = MT5DataAdapter()
            bars_15m = adp.get_bars(symbol, TimeFrame.M15, limit=140)
            bars_h1 = adp.get_bars(symbol, TimeFrame.H1, limit=60)
            if settings.enable_regime_filter and regime_snap is None:
                regime_snap = evaluate_gold_regime(bars_15m, bars_h1)
            if atr_m15_val is None and bars_15m and len(bars_15m) >= 16:
                atr_series = calculate_atr(bars_15m[:-1], 14)
                if atr_series and atr_series[-1].get("value"):
                    atr_m15_val = round(float(atr_series[-1]["value"]), 2)
            if h1_trend_val is None and bars_h1 and len(bars_h1) >= 52:
                closed_h1 = bars_h1[:-1]
                ema20_s = calculate_ema(closed_h1, 20)
                ema50_s = calculate_ema(closed_h1, 50)
                if ema20_s and ema50_s:
                    e20 = float(ema20_s[-1]["value"])
                    e50 = float(ema50_s[-1]["value"])
                    if e20 > e50:
                        h1_trend_val = "BULLISH"
                    elif e20 < e50:
                        h1_trend_val = "BEARISH"
                    else:
                        h1_trend_val = "NEUTRAL"
        except Exception as exc:
            logger.debug(f"Market guard capture skipped for {symbol}: {exc}")

    return {
        "regime": regime_snap,
        "atr_m15": atr_m15_val,
        "h1_trend": h1_trend_val,
    }


def _check_regime_enforcement(
    order_kind: str,
    direction: str,
    symbol: str,
    regime: Optional[Dict[str, Any]],
    entry_tier: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Enforce settings.regime_enforcement ('off' | 'filter_chop' | 'block_chop') during RANGE_CHOP.
    Returns a rejection gate dict if blocked, or None if allowed.
    """
    if not settings.enable_regime_filter or not regime:
        return None
    if str(regime.get("regime_label") or "").upper() != "RANGE_CHOP":
        return None
    enf = str(settings.regime_enforcement or "off").strip().lower()
    if enf == "block_chop":
        return {
            "valid": False,
            "code": "BLOCKED_RANGE_CHOP",
            "reason": (
                f"Regime Guard ({enf}): บล็อกคำสั่ง {order_kind} {direction} {symbol} ช่วงตลาด RANGE_CHOP "
                f"(ADX_M15={regime.get('adx_m15')}, CHOP_M15={regime.get('chop_m15')})"
            ),
        }
    if enf == "filter_chop" and not _is_a_plus_key_zone(entry_tier):
        return {
            "valid": False,
            "code": "BLOCKED_RANGE_CHOP_WEAK_ZONE",
            "reason": (
                f"Regime Guard (filter_chop): ช่วงตลาด RANGE_CHOP อนุญาตเฉพาะจุดสำคัญ A+ "
                f"(GOLDEN_ZONE / H1_ROLE_REVERSAL / H1_KEY_ZONE) เท่านั้น "
                f"(ได้รับ entry_tier='{entry_tier or 'none'}')"
            ),
        }
    return None


def _log_regime_advisory(order_kind: str, direction: str, symbol: str, regime: Optional[Dict[str, Any]]) -> Optional[str]:
    if not regime:
        return None
    if str(regime.get("regime_label") or "").upper() == "RANGE_CHOP":
        msg = (
            f"[REGIME_ADVISORY] Entering {order_kind} {direction} {symbol} during RANGE_CHOP "
            f"(ADX_M15={regime.get('adx_m15')}, CHOP_M15={regime.get('chop_m15')}, "
            f"enforcement={settings.regime_enforcement})"
        )
        logger.warning(msg)
        return msg
    return None


def _open_gold_positions(cli: MT5Client) -> List[Dict[str, Any]]:
    return [
        p for p in (cli.get_open_positions() or [])
        if any(k in str(p.get("symbol", "")).upper() for k in ("XAU", "GOLD"))
    ]


def _pending_gold_orders(cli: MT5Client) -> List[Dict[str, Any]]:
    return [
        o for o in (cli.get_pending_orders() or [])
        if any(k in str(o.get("symbol", "")).upper() for k in ("XAU", "GOLD"))
    ]


def _resolve_gold_account_and_symbol(cli: MT5Client, adapter: Optional[MT5DataAdapter] = None) -> Dict[str, Any]:
    if cli is mt5_client and not cli.is_connected:
        cli.connect()
    login = cli.account_info.get("login") if cli.account_info else None
    if settings.mt5_cent_login > 0 and login == settings.mt5_cent_login:
        return {"login": login, "symbol": settings.xau_cent_symbol, "locked_volume": settings.xau_cent_lot}
    adp = adapter or MT5DataAdapter()
    resolved = adp._resolve_symbol("XAUUSD") if cli.is_connected else "XAUUSDm"
    return {
        "login": login or settings.mt5_demo_login,
        "symbol": resolved or "XAUUSDm",
        "locked_volume": settings.xau_demo_lot,
    }


def _floor_to_step(raw_lot: float, volume_step: float) -> float:
    """Strictly floor `raw_lot` down to a multiple of `volume_step` using exact Decimal arithmetic."""
    if raw_lot <= 0.0 or volume_step <= 0.0:
        return 0.0
    d_raw = Decimal(str(raw_lot))
    d_step = Decimal(str(volume_step))
    steps = (d_raw / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float((steps * d_step).normalize())


def calculate_risk_based_lot(
    *,
    balance: float,
    risk_pct: float,
    sl_distance_usd: float,
    trade_tick_value: float,
    trade_tick_size: float,
    volume_min: float,
    volume_max: float,
    volume_step: float,
    max_lot_cap: float,
    is_cent: bool = False,
) -> Dict[str, Any]:
    """
    Compute position lot strictly from % risk of account balance:
        lot = floor_to_step((balance * risk_pct / 100) / (sl_distance_usd * value_per_usd_per_lot))
    Rejects if balance is too low (floored_lot < volume_min); NEVER rounds up.
    """
    if balance <= 0.0:
        return {
            "valid": False,
            "code": "REJECTED_INVALID_BALANCE",
            "reason": f"Account balance ({balance}) must be > 0 to compute risk-based lot.",
        }
    if risk_pct <= 0.0 or sl_distance_usd <= 0.0:
        return {
            "valid": False,
            "code": "REJECTED_INVALID_RISK_PARAMS",
            "reason": f"Invalid risk_pct ({risk_pct}) or sl_distance_usd ({sl_distance_usd}).",
        }
    if trade_tick_value <= 0.0 or trade_tick_size <= 0.0 or volume_min <= 0.0 or volume_step <= 0.0:
        return {
            "valid": False,
            "code": "REJECTED_SYMBOL_INFO_UNAVAILABLE",
            "reason": "Broker symbol sizing info (tick_value/tick_size/volume_step) is invalid or unavailable.",
        }

    value_per_usd_per_lot = trade_tick_value / trade_tick_size
    risk_budget_acct = balance * (risk_pct / 100.0)
    raw_lot = risk_budget_acct / (sl_distance_usd * value_per_usd_per_lot)
    floored_lot = _floor_to_step(raw_lot, volume_step)

    if floored_lot < volume_min:
        min_risk_acct = volume_min * sl_distance_usd * value_per_usd_per_lot
        min_req_balance = min_risk_acct / (risk_pct / 100.0)
        unit = "USC" if is_cent else "USD"
        return {
            "valid": False,
            "code": "REJECTED_BALANCE_TOO_LOW",
            "reason": (
                f"Balance ต่ำเกินไปสำหรับ SL ${sl_distance_usd:.2f}: "
                f"คำนวณได้ {raw_lot:.4f} lot (ปัดลง {floored_lot:.2f}) < volume_min {volume_min:.2f} "
                f"(ต้องใช้ balance >= {min_req_balance:.2f} {unit} ที่ risk {risk_pct:.2f}%) — ปฏิเสธออเดอร์ ห้ามปัดขึ้น"
            ),
            "raw_lot": round(raw_lot, 6),
            "volume_min": volume_min,
            "min_required_balance": round(min_req_balance, 2),
        }

    effective_cap = min(volume_max, max_lot_cap) if max_lot_cap > 0 else volume_max
    final_lot = _floor_to_step(min(floored_lot, effective_cap), volume_step)
    if final_lot < volume_min:
        return {
            "valid": False,
            "code": "REJECTED_CAP_BELOW_MIN_LOT",
            "reason": f"Configured max_lot cap ({effective_cap}) is below broker volume_min ({volume_min}).",
        }

    actual_risk_acct = final_lot * sl_distance_usd * value_per_usd_per_lot
    risk_usd = actual_risk_acct / 100.0 if is_cent else actual_risk_acct
    actual_risk_pct = (actual_risk_acct / balance) * 100.0

    return {
        "valid": True,
        "lot": final_lot,
        "raw_lot": round(raw_lot, 6),
        "target_risk_pct": round(risk_pct, 4),
        "risk_pct": round(actual_risk_pct, 4),
        "risk_usd": round(risk_usd, 4),
        "risk_acct": round(actual_risk_acct, 4),
        "value_per_usd_per_lot": round(value_per_usd_per_lot, 4),
        "max_lot_cap": effective_cap,
        "capped": bool(floored_lot > effective_cap),
    }


def validate_ai_gold_order(
    order_kind: str,  # "MARKET" or "LIMIT"
    direction: str,
    entry_price: float,
    sl_price: float,
    tp_price: float,
    current_price: float,
    spread: float,
    client: Optional[MT5Client] = None,
    adapter: Optional[MT5DataAdapter] = None,
    risk_tier: str = "normal",
    entry_tier: Optional[str] = None,
    atr_m15: Optional[float] = None,
    h1_trend: Optional[str] = None,
    regime: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Hard Risk Gate enforced strictly in code before ANY AI Trader order reaches MT5:
    1. Enforces Single-Position Guard (max 1 open Gold position)
    2. Blocks News Blackout, Rollover Blackout, and Spread > $0.40
    3. Enforces Hard SL > 0, directional geometry, SL Distance $2–$8, and R:R >= 1.50
    4. Computes and locks Lot Size from % risk (or legacy fixed lot if feature flag disabled);
       AI can NEVER override lot size.
    """
    cli = client or mt5_client
    acc_spec = _resolve_gold_account_and_symbol(cli, adapter=adapter)
    dir_up = str(direction or "").upper()
    kind_up = str(order_kind or "MARKET").upper()

    if dir_up not in ("BUY", "SELL"):
        return {"valid": False, "code": "INVALID_DIRECTION", "reason": f"Direction must be BUY or SELL (got {direction})"}

    # 1. Single-Position Guard
    open_pos = _open_gold_positions(cli)
    if len(open_pos) > 0:
        return {
            "valid": False,
            "code": "BLOCKED_SINGLE_POSITION",
            "reason": f"Single-Position Guard: มีไม้ทองคำเปิดอยู่แล้ว ({len(open_pos)} ไม้, Ticket #{open_pos[0].get('ticket')}) ห้ามเปิดซ้อน",
        }

    # 2. News / Rollover / Spread Guards
    in_news, news_msg = is_news_blackout()
    if in_news:
        return {"valid": False, "code": "BLOCKED_NEWS_BLACKOUT", "reason": news_msg}

    in_roll, roll_msg = is_rollover_blackout()
    if in_roll:
        return {"valid": False, "code": "BLOCKED_ROLLOVER_BLACKOUT", "reason": roll_msg}

    spread_ok, spread_msg = is_spread_acceptable(spread, max_allowed_spread=MAX_ALLOWED_SPREAD_USD)
    if not spread_ok:
        return {"valid": False, "code": "BLOCKED_SPREAD_GUARD", "reason": spread_msg}

    # 2b. Regime Enforcement Gate (v20261208-1: filter_chop / block_chop)
    regime_block = _check_regime_enforcement(kind_up, dir_up, acc_spec["symbol"], regime, entry_tier=entry_tier)
    if regime_block is not None:
        return regime_block

    # 3. SL/TP Geometry & Limit Placement Validity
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

    # 4. Hard SL Cap ($2.00–$8.00), ATR-Relative Minimum SL Floor, & Minimum R:R (>= 1.50)
    sl_dist = round(abs(entry_price - sl_price), 2)
    tp_dist = round(abs(tp_price - entry_price), 2)
    if sl_dist < MIN_GOLD_SL_USD:
        return {"valid": False, "code": "REJECTED_SL_TOO_TIGHT", "reason": f"SL distance (${sl_dist:.2f}) is too tight for Gold noise (< ${MIN_GOLD_SL_USD:.2f})."}
    atr_sl_ratio = float(getattr(settings, "xau_min_sl_atr_ratio", 0.50) or 0.0)
    effective_min_sl = MIN_GOLD_SL_USD
    if atr_m15 is not None and atr_m15 > 0 and atr_sl_ratio > 0:
        effective_min_sl = round(
            max(MIN_GOLD_SL_USD, min(float(atr_m15) * atr_sl_ratio, MAX_GOLD_SL_USD - 1.0)),
            2,
        )
        if sl_dist < effective_min_sl:
            return {
                "valid": False,
                "code": "REJECTED_SL_BELOW_ATR_FLOOR",
                "reason": (
                    f"ATR SL Floor: ระยะ SL ${sl_dist:.2f} แคบกว่าเกณฑ์ความผันผวนขั้นต่ำ "
                    f"${effective_min_sl:.2f} ({atr_sl_ratio:.2f}x ATR M15 ที่ ${float(atr_m15):.2f})"
                ),
            }
    if sl_dist > MAX_GOLD_SL_USD:
        return {
            "valid": False,
            "code": "REJECTED_SL_TOO_WIDE",
            "reason": f"Hard SL Cap: ระยะ SL ${sl_dist:.2f} เกินเพดานปลอดภัย ${MAX_GOLD_SL_USD:.2f} USD",
        }

    rr = round(tp_dist / sl_dist, 2)
    if rr < MIN_GOLD_RR_RATIO:
        return {
            "valid": False,
            "code": "REJECTED_POOR_RR",
            "reason": f"Minimum R:R Guard: R:R {rr:.2f} ต่ำกว่าเกณฑ์ขั้นต่ำ {MIN_GOLD_RR_RATIO:.2f}",
        }

    # 5. Risk-Based Lot Sizing Hard Gate (Phase 2 + A+ Risk Tier 2%/3% + Counter-H1 0.5x Scaling)
    locked_vol = acc_spec["locked_volume"]
    risk_pct_val: Optional[float] = None
    risk_usd_val: Optional[float] = None
    sizing_meta: Dict[str, Any] = {}
    risk_tier_info = _resolve_effective_risk_pct(risk_tier=risk_tier, rr=rr, entry_tier=entry_tier)

    h1_up = str(h1_trend or "").strip().upper()
    is_counter_h1 = (dir_up == "BUY" and h1_up == "BEARISH") or (dir_up == "SELL" and h1_up == "BULLISH")
    counter_h1_scale = float(getattr(settings, "xau_counter_h1_risk_scale", 0.50) or 1.0)
    counter_h1_scaled = False
    if is_counter_h1 and 0.0 < counter_h1_scale < 1.0:
        base_normal_pct = float(settings.xau_target_risk_pct)
        scaled_pct = round(base_normal_pct * counter_h1_scale, 2)
        risk_tier_info = {
            "requested_tier": risk_tier_info["requested_tier"],
            "effective_tier": "counter_h1",
            "target_risk_pct": scaled_pct,
            "downgraded": True,
            "note": (
                f"Counter-H1 Guard ({dir_up} vs H1={h1_up}): ลดความเสี่ยงอัตโนมัติ "
                f"{counter_h1_scale:.2f}x -> {scaled_pct:.2f}%"
            ),
        }
        counter_h1_scaled = True

    if settings.enable_risk_based_lot_sizing:
        sizing_info = cli.get_symbol_sizing_info(acc_spec["symbol"])
        if not sizing_info:
            return {
                "valid": False,
                "code": "REJECTED_SYMBOL_INFO_UNAVAILABLE",
                "reason": f"ไม่สามารถดึง symbol_info ของ {acc_spec['symbol']} จาก MT5 ได้ — ปฏิเสธออเดอร์ (ห้ามเดาขนาด Lot)",
            }
        is_cent = bool(sizing_info.get("is_cent")) or (
            settings.mt5_cent_login > 0 and acc_spec["login"] == settings.mt5_cent_login
        )
        is_demo = bool(sizing_info.get("is_demo")) or (not is_cent)
        # Demo account strictly stays capped at xau_demo_lot (0.01); Cent uses xau_max_lot
        max_lot_cap = settings.xau_demo_lot if is_demo else settings.xau_max_lot

        sizing = calculate_risk_based_lot(
            balance=float(sizing_info["balance"]),
            risk_pct=float(risk_tier_info["target_risk_pct"]),
            sl_distance_usd=sl_dist,
            trade_tick_value=float(sizing_info["trade_tick_value"]),
            trade_tick_size=float(sizing_info["trade_tick_size"]),
            volume_min=float(sizing_info["volume_min"]),
            volume_max=float(sizing_info["volume_max"]),
            volume_step=float(sizing_info["volume_step"]),
            max_lot_cap=float(max_lot_cap),
            is_cent=is_cent,
        )
        if not sizing.get("valid"):
            return sizing
        locked_vol = float(sizing["lot"])
        risk_pct_val = sizing["risk_pct"]
        risk_usd_val = sizing["risk_usd"]
        sizing_meta = {
            "requested_risk_tier": risk_tier_info["requested_tier"],
            "effective_risk_tier": risk_tier_info["effective_tier"],
            "risk_tier_downgraded": risk_tier_info["downgraded"],
            "counter_h1_scaled": counter_h1_scaled,
            "risk_tier_note": risk_tier_info["note"],
            "target_risk_pct": sizing["target_risk_pct"],
            "value_per_usd_per_lot": sizing["value_per_usd_per_lot"],
            "raw_lot": sizing["raw_lot"],
            "max_lot_cap": sizing["max_lot_cap"],
            "capped": sizing["capped"],
        }

    return {
        "valid": True,
        "code": "PASSED_HARD_RISK_GATE",
        "symbol": acc_spec["symbol"],
        "locked_volume": locked_vol,
        "lot": locked_vol,
        "risk_pct": risk_pct_val,
        "risk_usd": risk_usd_val,
        "effective_risk_tier": risk_tier_info["effective_tier"],
        "counter_h1_scaled": counter_h1_scaled,
        "min_sl_atr_floor": effective_min_sl,
        "risk_tier_note": risk_tier_info["note"],
        "sizing": sizing_meta,
        "direction": dir_up,
        "entry": round(entry_price, 2),
        "sl": round(sl_price, 2),
        "tp": round(tp_price, 2),
        "sl_distance": sl_dist,
        "tp_distance": tp_dist,
        "rr_ratio": rr,
    }


def _live_price_and_spread(cli: MT5Client, symbol: str, direction: str) -> Dict[str, float]:
    if cli.is_connected:
        q = cli.get_symbol_quote(symbol)
        if "error" not in q:
            bid = float(q.get("bid") or 0.0)
            ask = float(q.get("ask") or 0.0)
            sp = float(q.get("spread") or 0.20)
            px = ask if direction.upper() == "BUY" else bid
            return {"price": px, "mid": round((bid + ask) / 2.0, 2), "spread": sp}
    setup = scan_gold_setup()
    px = float(setup.get("current_price") or 3600.0)
    sp = float(setup.get("spread") or 0.20)
    return {"price": px, "mid": px, "spread": sp}


def _save_execution_visual_audit(
    symbol: str,
    event_tag: str,
    planned_trade: Dict[str, Any],
    reason: str,
    order_result: Dict[str, Any],
    base_screenshots_dir: Optional[Path] = None,
) -> Optional[Dict[str, str]]:
    try:
        adp = MT5DataAdapter()
        setup = scan_gold_setup()
        bars_h1 = adp.get_bars(symbol, TimeFrame.H1, limit=140)
        bars_15m = adp.get_bars(symbol, TimeFrame.M15, limit=100)
        bars_5m = adp.get_bars(symbol, TimeFrame.M5, limit=60)
        return render_gold_ai_chart(
            symbol=symbol,
            bars_15m=bars_15m,
            bars_5m=bars_5m,
            setup_data=setup,
            event_tag=event_tag,
            planned_trade=planned_trade,
            ai_note=reason,
            extra_audit={"order_result": order_result},
            base_screenshots_dir=base_screenshots_dir,
            bars_h1=bars_h1,
        )
    except Exception as exc:
        return {"audit_warning": f"Chart audit skipped: {exc}"}


def ai_place_market(
    direction: str,
    sl: float,
    tp: float,
    reason: str = "AI Trader Market Entry",
    client: Optional[MT5Client] = None,
    price_override: Optional[float] = None,
    spread_override: Optional[float] = None,
    save_chart: bool = True,
    base_screenshots_dir: Optional[Path] = None,
    entry_tier: Optional[str] = None,
    entry_pattern: Optional[str] = None,
    regime_override: Optional[Dict[str, Any]] = None,
    risk_tier: str = "normal",
    atr_m15_override: Optional[float] = None,
    h1_trend_override: Optional[str] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    spec = _resolve_gold_account_and_symbol(cli)
    symbol = spec["symbol"]
    mkt = _live_price_and_spread(cli, symbol, direction)
    entry_px = price_override if price_override is not None else mkt["price"]
    spread = spread_override if spread_override is not None else mkt["spread"]

    guards = _capture_entry_market_guards(
        symbol,
        cli,
        regime_override=regime_override,
        atr_m15_override=atr_m15_override,
        h1_trend_override=h1_trend_override,
    )
    regime_snap = guards["regime"]

    gate = validate_ai_gold_order(
        order_kind="MARKET",
        direction=direction,
        entry_price=entry_px,
        sl_price=sl,
        tp_price=tp,
        current_price=entry_px,
        spread=spread,
        client=cli,
        risk_tier=risk_tier,
        entry_tier=entry_tier,
        atr_m15=guards["atr_m15"],
        h1_trend=guards["h1_trend"],
        regime=regime_snap,
    )
    if not gate["valid"]:
        return {"success": False, "gate": gate, "regime": regime_snap}

    # Cancel any leftover Gold pending orders before/after market fill to prevent double exposure
    cancelled_pending = []
    for po in _pending_gold_orders(cli):
        c_res = cli.cancel_pending_order(po["ticket"])
        if c_res.get("success"):
            cancelled_pending.append(po["ticket"])
            _AI_LIMIT_RENEWALS.pop(po["ticket"], None)

    regime_warn = _log_regime_advisory("MARKET", gate["direction"], gate["symbol"], regime_snap)

    order_res = cli.send_order(
        symbol=gate["symbol"],
        direction=gate["direction"],
        volume=gate["locked_volume"],
        sl_price=gate["sl"],
        tp_price=gate["tp"],
        comment=f"AITrader MKT {STRATEGY_VERSION}"[:31],
    )
    if order_res.get("success"):
        filled_entry = float(order_res.get("price", gate["entry"]))
        record_order(
            ticket=order_res.get("ticket"),
            source="AITrader",
            kind="MKT",
            direction=gate["direction"],
            entry=filled_entry,
            sl=gate["sl"],
            tp=gate["tp"],
            rr=gate["rr_ratio"],
            reason=reason,
            entry_tier=entry_tier,
            entry_pattern=entry_pattern or infer_entry_pattern("MKT", reason),
            lot=gate["locked_volume"],
            sl_usd=round(abs(filled_entry - gate["sl"]), 2),
            tp_usd=round(abs(gate["tp"] - filled_entry), 2),
            risk_pct=gate.get("risk_pct"),
            risk_usd=gate.get("risk_usd"),
            regime=regime_snap,
        )
    audit = None
    if save_chart and order_res.get("success"):
        audit = _save_execution_visual_audit(
            symbol=gate["symbol"],
            event_tag=f"MARKET_{gate['direction']}",
            planned_trade={"entry": order_res.get("price", gate["entry"]), "sl": gate["sl"], "tp": gate["tp"]},
            reason=reason,
            order_result=order_res,
            base_screenshots_dir=base_screenshots_dir,
        )
    return {
        "success": bool(order_res.get("success")),
        "gate": gate,
        "cancelled_stale_limits": cancelled_pending,
        "order": order_res,
        "reason": reason,
        "regime": regime_snap,
        "regime_advisory_warning": regime_warn,
        "visual_audit": audit,
    }


def ai_place_limit(
    direction: str,
    price: float,
    sl: float,
    tp: float,
    ttl_minutes: int = 15,
    reason: str = "AI Trader Limit Pre-placement",
    client: Optional[MT5Client] = None,
    current_price_override: Optional[float] = None,
    spread_override: Optional[float] = None,
    save_chart: bool = True,
    base_screenshots_dir: Optional[Path] = None,
    entry_tier: Optional[str] = None,
    entry_pattern: Optional[str] = None,
    regime_override: Optional[Dict[str, Any]] = None,
    risk_tier: str = "normal",
    atr_m15_override: Optional[float] = None,
    h1_trend_override: Optional[str] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    spec = _resolve_gold_account_and_symbol(cli)
    symbol = spec["symbol"]
    mkt = _live_price_and_spread(cli, symbol, direction)
    curr_px = current_price_override if current_price_override is not None else mkt["mid"]
    spread = spread_override if spread_override is not None else mkt["spread"]

    guards = _capture_entry_market_guards(
        symbol,
        cli,
        regime_override=regime_override,
        atr_m15_override=atr_m15_override,
        h1_trend_override=h1_trend_override,
    )
    regime_snap = guards["regime"]

    gate = validate_ai_gold_order(
        order_kind="LIMIT",
        direction=direction,
        entry_price=price,
        sl_price=sl,
        tp_price=tp,
        current_price=curr_px,
        spread=spread,
        client=cli,
        risk_tier=risk_tier,
        entry_tier=entry_tier,
        atr_m15=guards["atr_m15"],
        h1_trend=guards["h1_trend"],
        regime=regime_snap,
    )
    if not gate["valid"]:
        return {"success": False, "gate": gate, "regime": regime_snap}

    ttl_clamped = max(5, min(int(ttl_minutes), 30))

    # Replace any existing Gold pending order cleanly (Single-Pending rule)
    replaced_tickets = []
    for po in _pending_gold_orders(cli):
        c_res = cli.cancel_pending_order(po["ticket"])
        if c_res.get("success"):
            replaced_tickets.append(po["ticket"])
            _AI_LIMIT_RENEWALS.pop(po["ticket"], None)

    regime_warn = _log_regime_advisory("LIMIT", gate["direction"], gate["symbol"], regime_snap)

    order_res = cli.send_limit_order(
        symbol=gate["symbol"],
        direction=gate["direction"],
        volume=gate["locked_volume"],
        price=gate["entry"],
        sl_price=gate["sl"],
        tp_price=gate["tp"],
        expiry_minutes=ttl_clamped,
        comment=f"AITrader LMT {STRATEGY_VERSION}"[:31],
    )
    if order_res.get("success") and order_res.get("ticket"):
        _AI_LIMIT_RENEWALS[int(order_res["ticket"])] = 0
        record_order(
            ticket=order_res["ticket"],
            source="AITrader",
            kind="LMT",
            direction=gate["direction"],
            entry=gate["entry"],
            sl=gate["sl"],
            tp=gate["tp"],
            rr=gate["rr_ratio"],
            reason=reason,
            entry_tier=entry_tier,
            entry_pattern=entry_pattern or infer_entry_pattern("LMT", reason),
            lot=gate["locked_volume"],
            sl_usd=gate["sl_distance"],
            tp_usd=gate["tp_distance"],
            risk_pct=gate.get("risk_pct"),
            risk_usd=gate.get("risk_usd"),
            regime=regime_snap,
        )

    audit = None
    if save_chart and order_res.get("success"):
        audit = _save_execution_visual_audit(
            symbol=gate["symbol"],
            event_tag=f"LIMIT_{gate['direction']}",
            planned_trade={"entry": gate["entry"], "sl": gate["sl"], "tp": gate["tp"]},
            reason=reason,
            order_result=order_res,
            base_screenshots_dir=base_screenshots_dir,
        )
    return {
        "success": bool(order_res.get("success")),
        "gate": gate,
        "replaced_pending_tickets": replaced_tickets,
        "order": order_res,
        "reason": reason,
        "regime": regime_snap,
        "regime_advisory_warning": regime_warn,
        "visual_audit": audit,
    }


def ai_modify_sltp(
    ticket: int,
    sl: float,
    tp: float,
    reason: str = "AI Trader SL/TP Management",
    client: Optional[MT5Client] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    if sl <= 0:
        return {"success": False, "error": "Hard SL > 0 is mandatory; removing SL is prohibited."}

    pos = next((p for p in _open_gold_positions(cli) if int(p["ticket"]) == int(ticket)), None)
    if not pos:
        return {"success": False, "error": f"Open Gold position #{ticket} not found."}

    open_px = float(pos.get("open_price") or 0.0)
    curr_px = float(pos.get("current_price") or 0.0)
    direction = str(pos.get("direction", "BUY")).upper()

    if direction == "BUY":
        if curr_px > 0 and sl >= curr_px:
            return {"success": False, "error": f"BUY SL (${sl:.2f}) must be below current price (${curr_px:.2f})."}
        if open_px > 0 and (open_px - sl) > MAX_GOLD_SL_USD:
            return {"success": False, "error": f"Widening risk beyond ${MAX_GOLD_SL_USD:.2f} from entry (${open_px:.2f}) is prohibited."}
    else:
        if curr_px > 0 and sl <= curr_px:
            return {"success": False, "error": f"SELL SL (${sl:.2f}) must be above current price (${curr_px:.2f})."}
        if open_px > 0 and (sl - open_px) > MAX_GOLD_SL_USD:
            return {"success": False, "error": f"Widening risk beyond ${MAX_GOLD_SL_USD:.2f} from entry (${open_px:.2f}) is prohibited."}

    final_tp = float(tp) if tp > 0 else float(pos.get("tp") or 0.0)
    res = cli.modify_position_sltp(ticket=ticket, sl=round(sl, 2), tp=round(final_tp, 2))
    res["reason"] = reason
    return res


def ai_close_partial(
    ticket: int,
    fraction: float,
    reason: str = "",
    client: Optional[MT5Client] = None,
) -> Dict[str, Any]:
    """
    Phase 4.3 — Hard-Gated Partial Close CLI tool (AI-invoked only, never automatic).
    - Requires an existing open Gold position matching `ticket` (never opens opposite side).
    - Requires 0 < fraction < 1 and non-empty reason.
    - Floors close volume to `volume_step`; both closed volume AND remaining volume must be >= `volume_min`.
    """
    if not settings.enable_post_1r_tools:
        return {"success": False, "code": "FEATURE_DISABLED", "error": "Post-+1R tools are disabled by config (ENABLE_POST_1R_TOOLS=False)."}
    if not str(reason or "").strip():
        return {"success": False, "code": "MISSING_REASON", "error": "ต้องระบุเหตุผล (--reason) ทุกครั้งที่ใช้ close-partial"}
    if fraction <= 0.0 or fraction >= 1.0:
        return {"success": False, "code": "INVALID_FRACTION", "error": f"fraction ({fraction}) ต้องอยู่ระหว่าง 0 ถึง 1 (ไม่รวม 0 และ 1)"}

    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    open_pos = _open_gold_positions(cli)
    if not open_pos:
        return {"success": False, "code": "NO_OPEN_POSITION", "error": "ไม่มีไม้ทองคำเปิดอยู่ ห้ามใช้ close-partial"}

    pos = next((p for p in open_pos if int(p["ticket"]) == int(ticket)), None)
    if not pos:
        return {"success": False, "code": "POSITION_NOT_FOUND", "error": f"ไม่พบไม้ทองคำเปิดอยู่ Ticket #{ticket}"}

    symbol = str(pos.get("symbol") or "XAUUSDc")
    curr_vol = float(pos.get("volume") or 0.0)
    sizing_info = cli.get_symbol_sizing_info(symbol)
    if not sizing_info:
        return {
            "success": False,
            "code": "REJECTED_SYMBOL_INFO_UNAVAILABLE",
            "error": f"ไม่สามารถดึง symbol_info (volume_step/volume_min) ของ {symbol} ได้ — ปฏิเสธ close-partial",
        }

    vol_min = float(sizing_info["volume_min"])
    vol_step = float(sizing_info["volume_step"])
    close_vol = _floor_to_step(curr_vol * float(fraction), vol_step)
    remaining_vol = round(curr_vol - close_vol, 8)

    if close_vol < vol_min:
        return {
            "success": False,
            "code": "REJECTED_PARTIAL_BELOW_MIN_LOT",
            "error": f"Lot ที่จะแบ่งปิด ({close_vol:.2f}) ต่ำกว่า volume_min ({vol_min:.2f}) — ปฏิเสธ",
        }
    if remaining_vol < vol_min:
        return {
            "success": False,
            "code": "REJECTED_REMAINING_BELOW_MIN_LOT",
            "error": (
                f"Lot ที่เหลือหลังแบ่งปิด ({remaining_vol:.2f}) ต่ำกว่า volume_min ({vol_min:.2f}) "
                f"(ปัจจุบันถือ {curr_vol:.2f} lot, ปิด {close_vol:.2f} lot) — ปฏิเสธ (ใช้คำสั่ง close ปิดทั้งไม้แทน)"
            ),
        }

    res = cli.close_partial_position(
        ticket=int(ticket),
        volume=close_vol,
        comment=f"AITrader Part {STRATEGY_VERSION}"[:31],
    )
    if res.get("success"):
        record_order(
            ticket=int(ticket),
            source="AITrader",
            kind="PARTIAL_CLOSE",
            direction=str(pos.get("direction") or "BUY").upper(),
            entry=float(res.get("close_price") or pos.get("current_price") or 0.0),
            sl=float(pos.get("sl") or 0.0),
            tp=float(pos.get("tp") or 0.0),
            rr=0.0,
            reason=f"[PARTIAL {fraction:.2f} | closed={close_vol:.2f} rem={remaining_vol:.2f}] {reason}",
            lot=close_vol,
        )
    res["fraction"] = fraction
    res["reason"] = reason
    return res


def ai_trail_sl(
    ticket: int,
    new_sl: float,
    reason: str = "",
    client: Optional[MT5Client] = None,
    spread_override: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Phase 4.3 — Hard-Gated Trailing Stop CLI tool (AI-invoked only, never automatic).
    - Moves SL STRICTLY in the profitable direction (never widens risk / never moves SL backwards).
    - Never places SL on the wrong side of current price.
    - Enforces minimum buffer from current price >= Spread + $0.15 (configurable via trail_sl_min_buffer_usd).
    - Requires non-empty reason.
    """
    if not settings.enable_post_1r_tools:
        return {"success": False, "code": "FEATURE_DISABLED", "error": "Post-+1R tools are disabled by config (ENABLE_POST_1R_TOOLS=False)."}
    if not str(reason or "").strip():
        return {"success": False, "code": "MISSING_REASON", "error": "ต้องระบุเหตุผล (--reason) ทุกครั้งที่ใช้ trail-sl"}
    if new_sl <= 0.0:
        return {"success": False, "code": "INVALID_SL", "error": "new_sl ต้อง > 0 เสมอ"}

    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    open_pos = _open_gold_positions(cli)
    if not open_pos:
        return {"success": False, "code": "NO_OPEN_POSITION", "error": "ไม่มีไม้ทองคำเปิดอยู่ ห้ามใช้ trail-sl"}

    pos = next((p for p in open_pos if int(p["ticket"]) == int(ticket)), None)
    if not pos:
        return {"success": False, "code": "POSITION_NOT_FOUND", "error": f"ไม่พบไม้ทองคำเปิดอยู่ Ticket #{ticket}"}

    symbol = str(pos.get("symbol") or "XAUUSDc")
    direction = str(pos.get("direction") or "BUY").upper()
    curr_sl = float(pos.get("sl") or 0.0)
    curr_tp = float(pos.get("tp") or 0.0)
    curr_px = float(pos.get("current_price") or 0.0)

    if spread_override is not None:
        spread = float(spread_override)
    else:
        mkt = _live_price_and_spread(cli, symbol, direction)
        spread = float(mkt.get("spread") or 0.20)
        if curr_px <= 0:
            curr_px = float(mkt.get("price") or 0.0)

    min_gap = round(spread + float(settings.trail_sl_min_buffer_usd), 4)
    sl_rounded = round(float(new_sl), 2)

    if direction == "BUY":
        if curr_sl > 0 and sl_rounded <= curr_sl:
            return {
                "success": False,
                "code": "REJECTED_SL_BACKWARD",
                "error": f"BUY trail-sl ห้ามถอยหรือคง SL เดิม: new_sl (${sl_rounded:.2f}) ต้องสูงกว่า current_sl (${curr_sl:.2f})",
            }
        if curr_px > 0 and sl_rounded >= curr_px:
            return {
                "success": False,
                "code": "REJECTED_SL_WRONG_SIDE",
                "error": f"BUY trail-sl อยู่ผิดฝั่งราคา: new_sl (${sl_rounded:.2f}) >= current_price (${curr_px:.2f})",
            }
        if curr_px > 0 and (curr_px - sl_rounded) < min_gap:
            return {
                "success": False,
                "code": "REJECTED_SL_TOO_CLOSE",
                "error": (
                    f"BUY trail-sl ชิดราคาเกินไป: ห่าง ${curr_px - sl_rounded:.2f} < ขั้นต่ำ ${min_gap:.2f} "
                    f"(Spread ${spread:.2f} + ${settings.trail_sl_min_buffer_usd:.2f})"
                ),
            }
    else:
        if curr_sl > 0 and sl_rounded >= curr_sl:
            return {
                "success": False,
                "code": "REJECTED_SL_BACKWARD",
                "error": f"SELL trail-sl ห้ามถอยหรือคง SL เดิม: new_sl (${sl_rounded:.2f}) ต้องต่ำกว่า current_sl (${curr_sl:.2f})",
            }
        if curr_px > 0 and sl_rounded <= curr_px:
            return {
                "success": False,
                "code": "REJECTED_SL_WRONG_SIDE",
                "error": f"SELL trail-sl อยู่ผิดฝั่งราคา: new_sl (${sl_rounded:.2f}) <= current_price (${curr_px:.2f})",
            }
        if curr_px > 0 and (sl_rounded - curr_px) < min_gap:
            return {
                "success": False,
                "code": "REJECTED_SL_TOO_CLOSE",
                "error": (
                    f"SELL trail-sl ชิดราคาเกินไป: ห่าง ${sl_rounded - curr_px:.2f} < ขั้นต่ำ ${min_gap:.2f} "
                    f"(Spread ${spread:.2f} + ${settings.trail_sl_min_buffer_usd:.2f})"
                ),
            }

    res = cli.modify_position_sltp(ticket=int(ticket), sl=sl_rounded, tp=round(curr_tp, 2))
    if res.get("success"):
        record_order(
            ticket=int(ticket),
            source="AITrader",
            kind="TRAIL_SL",
            direction=direction,
            entry=curr_px,
            sl=sl_rounded,
            tp=curr_tp,
            rr=0.0,
            reason=f"[TRAIL_SL {curr_sl:.2f} -> {sl_rounded:.2f}] {reason}",
            lot=float(pos.get("volume") or 0.0),
        )
    res["previous_sl"] = curr_sl
    res["new_sl"] = sl_rounded
    res["min_gap_usd"] = min_gap
    res["reason"] = reason
    return res


def ai_cancel_limits(
    ticket: int = 0,
    reason: str = "AI Trader Cancel Pending",
    client: Optional[MT5Client] = None,
) -> Dict[str, Any]:
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    targets = _pending_gold_orders(cli)
    if ticket > 0:
        targets = [o for o in targets if int(o["ticket"]) == int(ticket)]

    cancelled = []
    errors = []
    for o in targets:
        tkt = int(o["ticket"])
        res = cli.cancel_pending_order(tkt)
        if res.get("success"):
            cancelled.append(tkt)
            _AI_LIMIT_RENEWALS.pop(tkt, None)
        else:
            errors.append({"ticket": tkt, "error": res.get("error")})

    return {"success": len(errors) == 0, "cancelled_tickets": cancelled, "errors": errors, "reason": reason}


def ai_close_position(
    ticket: int,
    reason: str = "AI Trader Early Exit",
    client: Optional[MT5Client] = None,
    sync_journal: bool = True,
) -> Dict[str, Any]:
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    res = cli.close_position(ticket)
    res["reason"] = reason
    if res.get("success") and sync_journal:
        try:
            from src.analysis.trade_reviewer import sync_and_review_all
            res["journal_sync"] = sync_and_review_all()
        except Exception as exc:
            res["journal_sync"] = {"warning": str(exc)}
    return res


def _detect_direct_m5_impulse(
    bars_5m: List[Any],
    curr_atr: float,
    atr_5m: Optional[float] = None,
) -> Dict[str, bool]:
    """
    Direct M5 violent candle check (independent of EA zone-touch status) so pending Limits
    are immediately pulled if a heavy marubozu slams toward the order between poll cycles.
    """
    if not bars_5m:
        return {"bear_knife": False, "bull_rocket": False}
    m5_atr = float(atr_5m) if (atr_5m is not None and float(atr_5m) > 0) else max(curr_atr * 0.60, 0.80)
    recent_2 = bars_5m[-2:] if len(bars_5m) >= 2 else bars_5m[-1:]
    bear_knife = False
    bull_rocket = False
    for b in recent_2:
        rng = max(float(b.high) - float(b.low), 0.001)
        body = float(b.close) - float(b.open)
        if body < 0 and (rng >= 1.75 * m5_atr) and (abs(body) / rng >= 0.70):
            bear_knife = True
        if body > 0 and (rng >= 1.75 * m5_atr) and (abs(body) / rng >= 0.70):
            bull_rocket = True
    return {"bear_knife": bear_knife, "bull_rocket": bull_rocket}


def protect_ai_pending_limits(
    setup: Dict[str, Any],
    cli: MT5Client,
    bars_5m_override: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """
    Watchdog-only protection for AI's pending orders:
    - Cancels immediately on open position, News/Rollover blackout, Spread > $0.40,
      Volatility spike, Falling Knife / Rocket Surge, direct M5 violent impulse near limit,
      structural break, or excessive drift.
    - Renews Dead Man's Switch lease (up to 5 renewals) if safe.
    - NEVER places any new order!
    """
    pending = _pending_gold_orders(cli)
    if not pending:
        return {"cancelled": [], "renewed": [], "actions": []}

    open_pos = _open_gold_positions(cli)
    has_open = len(open_pos) > 0
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 3.0)
    live_range = float(setup.get("live_bar_range") or 0.0)
    spread = float(setup.get("spread") or 0.20)
    status = setup.get("status", "")
    symbol = setup.get("mt5_symbol") or setup.get("symbol") or "XAUUSDc"

    bars_5m: List[Any] = []
    if bars_5m_override is not None:
        bars_5m = bars_5m_override
    elif cli.is_connected:
        try:
            bars_5m = MT5DataAdapter().get_bars(symbol, TimeFrame.M5, limit=4)
        except Exception:
            bars_5m = []
    m5_imp = _detect_direct_m5_impulse(bars_5m, curr_atr, atr_5m=setup.get("atr_5m"))

    in_news, news_reason = is_news_blackout()
    in_roll, roll_reason = is_rollover_blackout()
    spread_ok, spread_reason = is_spread_acceptable(spread, max_allowed_spread=MAX_ALLOWED_SPREAD_USD)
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
        near_limit = (curr_price > 0 and oprice > 0 and abs(curr_price - oprice) <= max(0.55 * curr_atr, 2.50))

        cancel_why = None
        if has_open:
            cancel_why = "Single-Position Guard: มีไม้ทองคำเปิดอยู่แล้ว"
        elif in_news:
            cancel_why = news_reason
        elif in_roll:
            cancel_why = roll_reason
        elif not spread_ok:
            cancel_why = spread_reason
        elif in_spike:
            cancel_why = spike_reason
        elif odir == "BUY" and (status == "REJECTED_FALLING_KNIFE" or (near_limit and m5_imp["bear_knife"])):
            cancel_why = "ตรวจพบแท่งเทียนมีดตก/M5 ทุบแรงใกล้จุดเข้า ชัก Buy Limit หนีทันที"
        elif odir == "SELL" and (status == "REJECTED_ROCKET_SURGE" or (near_limit and m5_imp["bull_rocket"])):
            cancel_why = "ตรวจพบแท่งเทียนพุ่งแรง/M5 กระชากใกล้จุดเข้า ชัก Sell Limit หนีทันที"
        elif odir == "BUY" and osl > 0 and curr_price > 0 and curr_price <= osl:
            cancel_why = f"ราคาหลุดแนว SL (${curr_price:.2f} <= ${osl:.2f}) โครงสร้างเสีย"
        elif odir == "SELL" and osl > 0 and curr_price > 0 and curr_price >= osl:
            cancel_why = f"ราคาทะลุแนว SL (${curr_price:.2f} >= ${osl:.2f}) โครงสร้างเสีย"
        elif odir == "BUY" and otp > 0 and curr_price > 0 and curr_price >= otp:
            cancel_why = f"ราคาวิ่งถึงเป้า TP (${curr_price:.2f} >= ${otp:.2f}) โดยไม่เกี่ยวไม้ — ยกเลิกเพื่อหาจุดเข้าใหม่"
        elif odir == "SELL" and otp > 0 and curr_price > 0 and curr_price <= otp:
            cancel_why = f"ราคาวิ่งถึงเป้า TP (${curr_price:.2f} <= ${otp:.2f}) โดยไม่เกี่ยวไม้ — ยกเลิกเพื่อหาจุดเข้าใหม่"
        elif curr_price > 0 and oprice > 0 and abs(curr_price - oprice) > (MAX_LIMIT_DRIFT_ATR * curr_atr):
            cancel_why = f"ราคาวิ่งห่างจาก Limit เกิน {MAX_LIMIT_DRIFT_ATR}x ATR"

        if cancel_why:
            c_res = cli.cancel_pending_order(tkt)
            if c_res.get("success"):
                cancelled.append(tkt)
                _AI_LIMIT_RENEWALS.pop(tkt, None)
                actions.append(f"EMERGENCY_CANCEL #{tkt}: {cancel_why}")
            continue

        # Renew lease if approaching expiration (< 240s left) or simulated order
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
            used = _AI_LIMIT_RENEWALS.get(tkt, 0)
            if used >= MAX_AI_LIMIT_RENEWALS:
                if cli.cancel_pending_order(tkt).get("success"):
                    cancelled.append(tkt)
                    _AI_LIMIT_RENEWALS.pop(tkt, None)
                    actions.append(f"EXPIRED_MAX_RENEWALS #{tkt}: ครบโควตาต่อเวลา {MAX_AI_LIMIT_RENEWALS} รอบ")
            else:
                if cli.renew_pending_order_expiry(tkt, additional_minutes=15).get("success"):
                    _AI_LIMIT_RENEWALS[tkt] = used + 1
                    renewed.append(tkt)
                    actions.append(f"RENEWED_LEASE #{tkt}: ต่ออายุ 15 นาที ({used + 1}/{MAX_AI_LIMIT_RENEWALS})")

    return {"cancelled": cancelled, "renewed": renewed, "actions": actions}


def _seconds_to_next_m5_close(now_utc: Optional[datetime] = None, buffer_sec: float = 3.0) -> float:
    dt = now_utc or datetime.now(timezone.utc)
    elapsed_in_bar = (dt.minute % 5) * 60 + dt.second + (dt.microsecond / 1_000_000.0)
    rem = 300.0 - elapsed_in_bar + buffer_sec
    return round(max(10.0, rem), 1)


def _check_pending_limit_approach(
    pending_orders: List[Dict[str, Any]],
    setup: Dict[str, Any],
    limit_approach_atr: float,
    guard_ticket: int = 0,
) -> Optional[Dict[str, Any]]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 3.0)
    if curr_price <= 0 or not pending_orders:
        return None

    threshold = max(1.50, max(0.0, limit_approach_atr) * max(curr_atr, 1.0))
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
                    f"ราคาเข้าใกล้ {odir} Limit #{tkt} ที่ ${oprice:.2f} "
                    f"(ปัจจุบัน ${curr_price:.2f}, ห่าง ${dist:.2f} <= ${threshold:.2f}) — ปลุก AI ตรวจแท่งเทียน/ข่าวก่อนแมตช์"
                ),
            }
    return None


def _check_zone_proximity(
    setup: Dict[str, Any],
    proximity_atr: float,
    pending_orders: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 3.0)
    if curr_price <= 0 or curr_atr <= 0:
        return None

    pending_dirs = {str(o.get("direction", "")).upper() for o in (pending_orders or [])}

    nd = setup.get("nearest_demand")
    if nd and "BUY" not in pending_dirs:
        zl, zh = float(nd["zone_low"]), float(nd["zone_high"])
        if (zl - 0.35 * curr_atr) <= curr_price <= (zh + proximity_atr * curr_atr):
            return f"ราคาจ่อโซน Demand ({nd.get('pattern')} ${zl:.2f}-${zh:.2f}, ปัจจุบัน ${curr_price:.2f})"

    ns = setup.get("nearest_supply")
    if ns and "SELL" not in pending_dirs:
        zl, zh = float(ns["zone_low"]), float(ns["zone_high"])
        if (zl - proximity_atr * curr_atr) <= curr_price <= (zh + 0.35 * curr_atr):
            return f"ราคาจ่อโซน Supply ({ns.get('pattern')} ${zl:.2f}-${zh:.2f}, ปัจจุบัน ${curr_price:.2f})"

    if not pending_dirs:
        status = str(setup.get("status", ""))
        if "ROLE_REVERSAL" in status or status in ("BUY_DEMAND_ZONE", "SELL_SUPPLY_ZONE"):
            return f"ตรวจพบสัญญาณโครงสร้าง {status} ที่ ${curr_price:.2f}"

    return None


def _check_m5_zone_proximity(
    bars_5m: List[Any],
    setup: Dict[str, Any],
    pending_orders: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or 3.0)
    if curr_price <= 0 or curr_atr <= 0 or not bars_5m:
        return None

    raw_atr_5m = setup.get("atr_5m")
    m5_atr = float(raw_atr_5m) if (raw_atr_5m is not None and float(raw_atr_5m) > 0) else max(curr_atr * 0.60, 0.80)
    prox_band = max(2.50, 0.45 * m5_atr)
    pending_dirs = {str(o.get("direction", "")).upper() for o in (pending_orders or [])}
    m5_map = extract_fresh_m5_zones(bars_5m, curr_price, curr_atr)

    md = m5_map.get("nearest_m5_demand")
    if md and "BUY" not in pending_dirs:
        zl, zh = float(md["zone_low"]), float(md["zone_high"])
        opp_s = [
            float(s["zone_low"])
            for s in (m5_map.get("nearest_m5_supply"), setup.get("nearest_supply"))
            if s and float(s["zone_low"]) > zh
        ]
        headroom = (min(opp_s) - zh) if opp_s else 999.0
        min_req_space = max((zh - zl + 1.0) * MIN_GOLD_RR_RATIO, 4.50)
        if headroom >= min_req_space and (zl - 0.25 * m5_atr) <= curr_price <= (zh + prox_band):
            return f"ราคาจ่อโซนย่อย M5 Demand ({md.get('pattern')} ${zl:.2f}-${zh:.2f}, ปัจจุบัน ${curr_price:.2f})"

    ms = m5_map.get("nearest_m5_supply")
    if ms and "SELL" not in pending_dirs:
        zl, zh = float(ms["zone_low"]), float(ms["zone_high"])
        opp_d = [
            float(d["zone_high"])
            for d in (m5_map.get("nearest_m5_demand"), setup.get("nearest_demand"))
            if d and float(d["zone_high"]) < zl
        ]
        headroom = (zl - max(opp_d)) if opp_d else 999.0
        min_req_space = max((zh - zl + 1.0) * MIN_GOLD_RR_RATIO, 4.50)
        if headroom >= min_req_space and (zl - prox_band) <= curr_price <= (zh + 0.25 * m5_atr):
            return f"ราคาจ่อโซนย่อย M5 Supply ({ms.get('pattern')} ${zl:.2f}-${zh:.2f}, ปัจจุบัน ${curr_price:.2f})"

    return None


def wait_for_trigger(
    poll_sec: float = 20.0,
    max_wait_sec: float = 900.0,
    proximity_atr: float = 0.80,
    limit_approach_atr: float = 0.35,
    displacement_atr: float = 1.0,
    guard_ticket: int = 0,
    sniper_m5: bool = False,
    sync_next_m5: bool = False,
    log_progress: bool = True,
    client: Optional[MT5Client] = None,
    setup_fn: Callable[[], Dict[str, Any]] = scan_gold_setup,
    bars_5m_fn: Optional[Callable[[str], List[Any]]] = None,
    context_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """
    Event-Driven 20s Radar & Safety Watchdog for Antigravity Chat Reactive Wakeup:
    - Runs locally every `poll_sec` (0 AI tokens while waiting) and emits live telemetry to stderr.
    - Auto-locks +1.0R Break-Even and protects AI's Pending Limits on every cycle.
    - Immediately returns/exits to wake Antigravity Chat when:
      1) ORDER_FILLED / POSITION_CLOSED / LIMIT_EMERGENCY_CANCELLED / LIMIT_EXPIRED_ON_BROKER
      2) LIMIT_APPROACHING (pre-fill wakeup when price is within `limit_approach_atr` of Pending Limit, unless `guard_ticket` already verified)
      3) ZONE_PROXIMITY (when flat & not already in sniper-m5 wait)
      4) OPEN_POSITION_VOLATILITY_ALERT while holding a position
      5) SNIPER_M5_BAR_CHECK / HEARTBEAT_TIMEOUT (`max_wait_sec` reached)
    """
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        cli.connect()

    if sync_next_m5:
        sniper_m5 = True
        max_wait_sec = _seconds_to_next_m5_close()

    init_open_positions = _open_gold_positions(cli)
    init_open_tickets = {int(p["ticket"]) for p in init_open_positions}
    init_pending_tickets = {int(o["ticket"]) for o in _pending_gold_orders(cli)}
    profit_wake_r = float(settings.xau_profit_wakeup_r or 0.0)
    profit_wake_2r = float(settings.xau_profit_milestone_2r or 0.0)
    tp_approach_pct = float(settings.xau_tp_approach_pct or 0.0)
    # Read-only snapshots of tickets ALREADY past each milestone at radar start (zero-spam guarantee!)
    init_above_profit_wake: set[int] = set()
    init_above_2r: set[int] = set()
    init_near_tp: set[int] = set()
    if init_open_positions:
        for _p in init_open_positions:
            _tkt = int(_p["ticket"])
            _op = float(_p.get("open_price") or 0.0)
            _sl = float(_p.get("sl") or 0.0)
            _tp = float(_p.get("tp") or 0.0)
            _cp = float(_p.get("current_price") or 0.0)
            _is_buy = str(_p.get("direction", "")).upper() == "BUY"
            _risk = abs(_op - _sl) if _sl > 0 else 0.0
            if _risk > 0.10 and _op > 0 and _cp > 0:
                _gain = (_cp - _op) if _is_buy else (_op - _cp)
                _r_now = _gain / _risk
                if profit_wake_r > 0 and _r_now >= profit_wake_r:
                    init_above_profit_wake.add(_tkt)
                if profit_wake_2r > 0 and _r_now >= profit_wake_2r:
                    init_above_2r.add(_tkt)
            if tp_approach_pct > 0 and _op > 0 and _tp > 0 and _cp > 0:
                _tp_span = (_tp - _op) if _is_buy else (_op - _tp)
                if _tp_span > 0.50:
                    _prog = ((_cp - _op) if _is_buy else (_op - _cp)) / _tp_span
                    if _prog >= tp_approach_pct:
                        init_near_tp.add(_tkt)

    if log_progress:
        print(
            f"[AI-Radar] Started | poll={poll_sec:.0f}s | max_wait={max_wait_sec:.0f}s | "
            f"prox={proximity_atr:.2f}xATR | limit_approach={limit_approach_atr:.2f}xATR | "
            f"disp={displacement_atr:.2f}xATR | guard_ticket={guard_ticket or 'none'} | sniper_m5={sniper_m5}",
            file=sys.stderr,
            flush=True,
        )

    start_mono = time.monotonic()
    elapsed = 0.0
    accumulated_actions: List[str] = []
    wake_reason = "HEARTBEAT_TIMEOUT"
    wake_detail = f"ครบกำหนดรอบตรวจปกติ ({int(max_wait_sec)} วินาที)"
    journal_sync_res = None
    last_setup: Dict[str, Any] = {}
    planned_trade_overlay: Optional[Dict[str, Any]] = None
    start_price: Optional[float] = None
    init_m5_bar_time: Any = None
    init_live_rng: float = 0.0
    momentum_spike_triggered: bool = False
    poll_iter = 0

    while True:
        last_setup = setup_fn()
        symbol = str(last_setup.get("mt5_symbol") or last_setup.get("symbol") or "XAUUSDc")
        # Ensure last_setup has fresh live price directly from broker quote if available
        if cli.is_connected:
            try:
                _q = cli.symbol_info_tick(symbol)
                if _q and _q.get("bid"):
                    last_setup["current_price"] = float(_q["bid"])
            except Exception:
                pass

        bars_5m: List[Any] = []
        if bars_5m_fn is not None:
            bars_5m = bars_5m_fn(symbol) or []
        elif cli.is_connected:
            try:
                bars_5m = MT5DataAdapter().get_bars(symbol, TimeFrame.M5, limit=60) or []
            except Exception:
                bars_5m = []

        # 1. Unified +1.0R Auto Break-Even Guard
        pos_guard = manage_gold_positions(client=cli)
        for act in pos_guard.get("actions_taken", []):
            accumulated_actions.append(act)

        # 2. Protect AI's Pending Limits (Watchdog only — never places new orders!)
        lim_guard = protect_ai_pending_limits(
            last_setup,
            cli,
            bars_5m_override=bars_5m[-4:] if bars_5m else None,
        )
        for act in lim_guard.get("actions", []):
            accumulated_actions.append(act)

        live_open = _open_gold_positions(cli)
        live_pendings = _pending_gold_orders(cli)
        curr_open_tickets = {int(p["ticket"]) for p in live_open}
        curr_pending_tickets = {int(o["ticket"]) for o in live_pendings}
        c_px = float(last_setup.get("current_price") or 0.0)
        curr_atr = float(last_setup.get("current_atr") or 3.0)
        live_rng = float(last_setup.get("live_bar_range") or 0.0)

        if start_price is None and c_px > 0:
            start_price = c_px
            init_m5_bar_time = bars_5m[-1].open_time if bars_5m else None
            init_live_rng = live_rng

        if log_progress:
            now_bkk = datetime.now(TZ_BANGKOK).strftime("%H:%M:%S")
            c_sp = float(last_setup.get("spread") or 0.0)
            pend_txt = (
                ",".join(f"#{o['ticket']}@{float(o.get('price', 0)):.2f}" for o in live_pendings)
                if live_pendings
                else "0"
            )
            print(
                f"[AI-Radar {now_bkk}] Price ${c_px:.2f} | Spread ${c_sp:.2f} | "
                f"Open: {len(curr_open_tickets)} | Pending: {pend_txt}",
                file=sys.stderr,
                flush=True,
            )

        # Wake Condition A: Open position closed (TP / SL / BE)
        closed_tickets = init_open_tickets - curr_open_tickets
        if closed_tickets:
            wake_reason = "POSITION_CLOSED"
            wake_detail = f"ไม้ที่ถืออยู่ถูกปิดแล้ว (Ticket: {sorted(closed_tickets)})"
            try:
                from src.analysis.trade_reviewer import sync_and_review_all
                journal_sync_res = sync_and_review_all()
            except Exception as exc:
                journal_sync_res = {"warning": str(exc)}
            break

        # Wake Condition B: Pending Limit filled into live open position
        newly_opened = curr_open_tickets - init_open_tickets
        if newly_opened:
            wake_reason = "LIMIT_ORDER_FILLED"
            wake_detail = f"Pending Limit ถูกเกี่ยวเปิดเป็นสถานะจริงแล้ว (Ticket: {sorted(newly_opened)})"
            break

        # Wake Condition C: Watchdog had to emergency-cancel AI's Pending Limit
        if lim_guard.get("cancelled"):
            wake_reason = "LIMIT_EMERGENCY_CANCELLED"
            wake_detail = "; ".join(lim_guard["actions"])
            break

        # Also update tracked pending if expired naturally on broker
        if init_pending_tickets and not curr_pending_tickets and not curr_open_tickets:
            wake_reason = "LIMIT_EXPIRED_ON_BROKER"
            wake_detail = f"คำสั่ง Pending Limit หมดอายุ TTL บนโบรกเกอร์แล้ว ({sorted(init_pending_tickets)})"
            break

        # Wake Condition C2: Pre-Fill AI Inspection when price approaches AI's Pending Limit
        if live_pendings and not curr_open_tickets:
            approach = _check_pending_limit_approach(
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
        in_roll, _ = is_rollover_blackout()

        # Wake Condition D: M15/H1 Zone Proximity (flat OR opposite-side zone while holding a distant limit)
        if not sniper_m5 and not curr_open_tickets and not in_news and not in_roll:
            prox_msg = _check_zone_proximity(
                last_setup,
                proximity_atr=proximity_atr,
                pending_orders=live_pendings,
            )
            if prox_msg:
                wake_reason = "ZONE_PROXIMITY"
                wake_detail = prox_msg
                break

            # Wake Condition D2: Fresh M5 Sub-Structure Zone Proximity inside wide M15/H1 ranges
            if bars_5m:
                m5_prox_msg = _check_m5_zone_proximity(
                    bars_5m,
                    last_setup,
                    pending_orders=live_pendings,
                )
                if m5_prox_msg:
                    wake_reason = "M5_ZONE_PROXIMITY"
                    wake_detail = m5_prox_msg
                    break

            # Wake Condition D3: Market Momentum / Price Displacement Alert when flat (never wakes at iter 0)
            if poll_iter > 0 and curr_atr > 0:
                curr_m5_time = bars_5m[-1].open_time if bars_5m else None
                spike_thresh = 0.95 * curr_atr  # ~1.58x M5_ATR
                new_m5_spike = (
                    live_rng >= spike_thresh
                    and (init_live_rng < spike_thresh or curr_m5_time != init_m5_bar_time)
                )
                if new_m5_spike:
                    momentum_spike_triggered = True
                    wake_reason = "MARKET_MOMENTUM_ALERT"
                    wake_detail = (
                        f"แท่ง M5 กระชากแรงกลางทาง (${live_rng:.2f} >= 1.5x M5_ATR ที่ราคา ${c_px:.2f}) "
                        f"— ปลุก AI เช็กโครงสร้างใหม่ทันที"
                    )
                    break
                if displacement_atr > 0 and start_price and c_px > 0:
                    moved = abs(c_px - start_price)
                    if moved >= (displacement_atr * curr_atr):
                        wake_reason = "MARKET_MOMENTUM_ALERT"
                        wake_detail = (
                            f"ราคาขยับออกจากจุดเริ่มเฝ้า ${moved:.2f} "
                            f"(${start_price:.2f} -> ${c_px:.2f}, >= {displacement_atr:.2f}x ATR) — ปลุก AI อัปเดตแผน"
                        )
                        break

        # Wake Condition E: Abnormal M5 Volatility Spike while holding an open position
        if curr_open_tickets and curr_atr > 0 and live_rng >= (1.6 * curr_atr):
            wake_reason = "OPEN_POSITION_VOLATILITY_ALERT"
            wake_detail = f"กราฟ M5 แกว่งแรง (${live_rng:.2f} >= 1.6x ATR) ขณะถือออเดอร์ ให้ AI ตรวจเช็กทรงกราฟ"
            break

        # Wake Condition E2/E3/E4: Profit Milestones (+1.25R, +2.0R) & TP Approaching (>= 80%)
        if curr_open_tickets and settings.enable_post_1r_tools:
            excursions = pos_guard.get("excursions") or {}
            milestone_hit = None
            milestone_2r_hit = None
            tp_near_hit = None
            for _p in live_open:
                _tkt = int(_p["ticket"])
                _dir = str(_p.get("direction", "")).upper()
                _is_buy = _dir == "BUY"
                _op = float(_p.get("open_price") or 0.0)
                _sl = float(_p.get("sl") or 0.0)
                _tp = float(_p.get("tp") or 0.0)
                _cp = float(_p.get("current_price") or c_px)
                _fl = (excursions.get(_tkt) or {}).get("floating_r_multiple")
                if _fl is None:
                    _risk = abs(_op - _sl) if _sl > 0 else 0.0
                    if _risk > 0.10 and _op > 0 and _cp > 0:
                        _gain = (_cp - _op) if _is_buy else (_op - _cp)
                        _fl = round(_gain / _risk, 2)

                # E4: TP Approaching (>= 80% of entry->TP distance, especially useful in Sideway)
                if tp_approach_pct > 0 and _tkt not in init_near_tp and _op > 0 and _tp > 0 and _cp > 0:
                    _tp_span = (_tp - _op) if _is_buy else (_op - _tp)
                    if _tp_span > 0.50:
                        _prog = ((_cp - _op) if _is_buy else (_op - _cp)) / _tp_span
                        if _prog >= tp_approach_pct and (_fl is None or float(_fl) >= 0.80):
                            tp_near_hit = (_tkt, round(_prog * 100.0, 1), float(_fl or 0.0), _dir)
                            break

                # E3: Stage-2 Profit Milestone (+2.0R) for Swing-M5 trail or 50% partial close
                if profit_wake_2r > 0 and _tkt not in init_above_2r and _fl is not None and float(_fl) >= profit_wake_2r:
                    milestone_2r_hit = (_tkt, float(_fl), _dir)
                    break

                # E2: Stage-1 Profit Milestone (+1.25R)
                if profit_wake_r > 0 and _tkt not in init_above_profit_wake and _fl is not None and float(_fl) >= profit_wake_r:
                    milestone_hit = (_tkt, float(_fl), _dir)
                    break

            if tp_near_hit:
                wake_reason = "TP_APPROACHING"
                wake_detail = (
                    f"ไม้ #{tp_near_hit[0]} ({tp_near_hit[3]}) วิ่งมาถึง {tp_near_hit[1]:.1f}% ของระยะ TP "
                    f"(+{tp_near_hit[2]:.2f}R) — ปลุก AI เช็กทรงกราฟ/ขอบ Sideway เพื่อเก็บกำไรหรือปล่อยรันต่อ"
                )
                break
            if milestone_2r_hit:
                wake_reason = "PROFIT_MILESTONE_2R"
                wake_detail = (
                    f"ไม้ #{milestone_2r_hit[0]} ({milestone_2r_hit[2]}) กำไรแตะ +{milestone_2r_hit[1]:.2f}R "
                    f"(>= +{profit_wake_2r:.2f}R) — ปลุก AI พิจารณา Trail SL ใต้ Swing M5 (ห่าง >= 1x ATR M5) หรือ close-partial 50%"
                )
                break
            if milestone_hit:
                wake_reason = "PROFIT_MILESTONE_ALERT"
                wake_detail = (
                    f"ไม้ #{milestone_hit[0]} ({milestone_hit[2]}) กำไรแตะ +{milestone_hit[1]:.2f}R "
                    f"(>= +{profit_wake_r:.2f}R) — ปลุก AI พิจารณา close-partial หรือ trail-sl"
                )
                break

        elapsed = time.monotonic() - start_mono
        if elapsed >= max_wait_sec:
            wake_reason = "SNIPER_M5_BAR_CHECK" if sniper_m5 else "HEARTBEAT_TIMEOUT"
            wake_detail = (
                f"ครบรอบซุ่มเฝ้าปิดแท่ง M5 ({int(elapsed)}s)"
                if sniper_m5
                else f"ครบรอบตรวจสุขภาพพอร์ต/ข่าวด่วนตามกำหนด ({int(elapsed)}s)"
            )
            break

        step_sleep = min(poll_sec, max(0.05, max_wait_sec - elapsed))
        sleep_fn(step_sleep)
        poll_iter += 1
        elapsed = time.monotonic() - start_mono

    if log_progress:
        print(f"[AI-Radar] Wakeup -> {wake_reason}: {wake_detail}", file=sys.stderr, flush=True)

    should_draw_chart = wake_reason in (
        "ZONE_PROXIMITY",
        "M5_ZONE_PROXIMITY",
        "LIMIT_APPROACHING",
        "SNIPER_M5_BAR_CHECK",
        "LIMIT_ORDER_FILLED",
        "OPEN_POSITION_VOLATILITY_ALERT",
        "PROFIT_MILESTONE_ALERT",
        "PROFIT_MILESTONE_2R",
        "TP_APPROACHING",
    ) or (wake_reason == "MARKET_MOMENTUM_ALERT" and momentum_spike_triggered)
    ctx_builder = context_fn or build_gold_ai_context
    ctx_kwargs: Dict[str, Any] = {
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
        "wakeup_reason": wake_reason,
        "wakeup_detail": wake_detail,
        "waited_seconds": round(elapsed, 1),
        "watchdog_actions": accumulated_actions,
        "journal_sync": journal_sync_res,
        "context": ctx,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="XAU/USD AI Trader Mode Standalone Bridge (Mode 2)")
    parser.add_argument(
        "action",
        choices=[
            "context",
            "zoom-zone",
            "place-market",
            "place-limit",
            "modify-sltp",
            "close-partial",
            "trail-sl",
            "cancel-limit",
            "close",
            "wait-for-trigger",
        ],
    )
    parser.add_argument("--direction", type=str, default="BUY")
    parser.add_argument("--price", type=float, default=0.0, help="Limit entry price")
    parser.add_argument("--sl", type=float, default=0.0, help="Mandatory Hard Stop Loss price")
    parser.add_argument("--tp", type=float, default=0.0, help="Take Profit price")
    parser.add_argument("--fraction", type=float, default=0.0, help="Partial close fraction (0 < fraction < 1)")
    parser.add_argument("--ttl", type=int, default=15, help="Pending Limit Dead Man's Switch expiry (minutes)")
    parser.add_argument("--ticket", type=int, default=0)
    parser.add_argument("--chart", action="store_true", default=False, help="Render Base-anchored H1+M15+M5 chart")
    parser.add_argument("--at", type=str, default="", help="Target BKK timestamp for zoom-zone (e.g. '2026-11-27 17:00' or '27/11 17:00')")
    parser.add_argument("--tf", type=str, choices=["M15", "M5", "BOTH"], default="BOTH", help="Timeframe(s) to render for zoom-zone")
    parser.add_argument("--bars", type=int, default=60, help="Window bar count around --at for zoom-zone")
    parser.add_argument("--reason", "--note", dest="reason", type=str, default="")
    parser.add_argument("--entry-tier", dest="entry_tier", type=str, default="", help="Telemetry: setup entry_tier label")
    parser.add_argument("--entry-pattern", dest="entry_pattern", type=str, default="", help="Telemetry: zone_limit / micro_limit / m5_sub / market")
    parser.add_argument("--risk-tier", dest="risk_tier", type=str, choices=["normal", "high"], default="normal", help="Risk tier: normal (2%%) or high (3%% A+ key zone, requires R:R >= 2.0 & A+ entry-tier)")
    parser.add_argument("--poll", type=float, default=20.0, help="Radar poll interval in seconds")
    parser.add_argument("--max-wait", type=float, default=900.0, help="Max wait seconds before heartbeat wakeup")
    parser.add_argument("--proximity-atr", type=float, default=0.80, help="ATR multiple proximity threshold to wake AI")
    parser.add_argument("--limit-approach-atr", type=float, default=0.35, help="ATR multiple before Pending Limit to wake AI for pre-fill check")
    parser.add_argument("--displacement-atr", type=float, default=1.0, help="ATR multiple move from start price to wake AI when flat")
    parser.add_argument("--guard-ticket", type=int, default=0, help="Pending ticket already verified by AI on approach")
    parser.add_argument("--sniper-m5", action="store_true", default=False, help="Wait full M5 interval when already at zone")
    parser.add_argument("--sync-next-m5", action="store_true", default=False, help="Wait until exact next M5 candle close while keeping watchdog active")

    args = parser.parse_args()

    if args.action == "context":
        res = build_gold_ai_context(include_chart=args.chart, event_tag="MANUAL_CONTEXT", note=args.reason)
    elif args.action == "zoom-zone":
        res = render_gold_zoom_chart(
            center_time_bkk=args.at,
            tf=args.tf,
            bars_window=args.bars,
            focus_price=args.price,
            note=args.reason or "Historical H1 Zone Inspection",
        )
    elif args.action == "place-market":
        res = ai_place_market(
            direction=args.direction,
            sl=args.sl,
            tp=args.tp,
            reason=args.reason or "AI Market Entry",
            entry_tier=args.entry_tier or None,
            entry_pattern=args.entry_pattern or None,
            risk_tier=args.risk_tier,
        )
    elif args.action == "place-limit":
        res = ai_place_limit(
            direction=args.direction,
            price=args.price,
            sl=args.sl,
            tp=args.tp,
            ttl_minutes=args.ttl,
            reason=args.reason or "AI Limit Entry",
            entry_tier=args.entry_tier or None,
            entry_pattern=args.entry_pattern or None,
            risk_tier=args.risk_tier,
        )
    elif args.action == "modify-sltp":
        res = ai_modify_sltp(ticket=args.ticket, sl=args.sl, tp=args.tp, reason=args.reason or "AI Modify SL/TP")
    elif args.action == "close-partial":
        res = ai_close_partial(ticket=args.ticket, fraction=args.fraction, reason=args.reason)
    elif args.action == "trail-sl":
        res = ai_trail_sl(ticket=args.ticket, new_sl=args.sl, reason=args.reason)
    elif args.action == "cancel-limit":
        res = ai_cancel_limits(ticket=args.ticket, reason=args.reason or "AI Cancel Limit")
    elif args.action == "close":
        res = ai_close_position(ticket=args.ticket, reason=args.reason or "AI Early Close")
    elif args.action == "wait-for-trigger":
        res = wait_for_trigger(
            poll_sec=args.poll,
            max_wait_sec=args.max_wait,
            proximity_atr=args.proximity_atr,
            limit_approach_atr=args.limit_approach_atr,
            displacement_atr=args.displacement_atr,
            guard_ticket=args.guard_ticket,
            sniper_m5=args.sniper_m5,
            sync_next_m5=args.sync_next_m5,
        )
    else:
        res = {"error": f"Unknown action: {args.action}"}

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
