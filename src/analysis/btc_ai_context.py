"""
BTC/USD AI Trader Context & Base-Anchored Chart Renderer (Mode 2 - Standalone).
Completely isolated from XAU/USD Gold AI Trader modules (`gold_ai_context.py` / `ai_trader_bridge.py`).
Reuses pure scale-invariant functions from `gold_strategy.py` and `zones.py` with ATR-scaled BTC parameters:
- Profiles:
  * `m15_sniper` (default): M15 structure + H1 bias + M5 sub-bars, BE at +1.2R, best in London/NY session
  * `h1_swing`: H1 structure + Strict H4 trend alignment + M15 sub-bars, BE at +1.0R, 24/7 operation
- Fibo Confluence Filter: `GOLDEN_ZONE_CONFLUENCE` (61.8%-78.6%), `TREND_PULLBACK_FIBO` (38.2%-61.8%),
  and `HTF_ROLE_REVERSAL` (drops `NEARBY_GOLDEN_ZONE_SHIFT` per real MT5 BTC backtest evidence).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.patches as patches
import matplotlib.pyplot as plt

from config.settings import settings
from src.analysis.indicators import calculate_atr, calculate_ema, calculate_sma
from src.analysis.swings import analyze_market_structure
from src.analysis.zones import build_sr_zones
from src.analysis.gold_strategy import (
    MAX_ZONE_RETESTS,
    calculate_fibonacci_retracement,
    check_fibo_confluence,
    combine_overlapping_zones,
    detect_demand_supply_zones,
    detect_trading_session,
    detect_zigzag_pivots,
)
from src.data.base import Bar, TimeFrame
from src.data.mt5_adapter import MT5DataAdapter
from src.execution.mt5_client import MT5Client, mt5_client
from src.risk.news_guard import (
    TZ_BANGKOK,
    is_news_blackout,
    is_spread_acceptable,
    is_volatility_spike,
    to_bangkok,
)

logger = logging.getLogger("btc_ai_context")

# ATR-Scaled Quantitative Thresholds for BTC/USD
MIN_BTC_SL_ATR_MULT = 0.60
MAX_BTC_SL_ATR_MULT = 2.40
MIN_BTC_RR_RATIO = 1.50
MAX_BTC_SPREAD_USD = 18.00
MIN_SELL_HEADROOM_ATR = 1.50
MIN_BUY_HEADROOM_ATR = 1.00

BTC_PROFILES: Dict[str, Dict[str, Any]] = {
    "m15_sniper": {
        "name": "m15_sniper",
        "main_tf": TimeFrame.M15,
        "htf": TimeFrame.H1,
        "sub_tf": TimeFrame.M5,
        "main_label": "15m",
        "htf_label": "1H",
        "sub_label": "5m",
        "sub_minutes": 5,
        "default_atr": 220.0,
        "zz_legs": 8,
        "zz_dev_pct": 0.8,
        "be_trigger_r": 1.20,
        "strict_htf_trend": False,
        "default_ttl_min": 30,
        "recommended_session": "LONDON_NY_HIGH_LIQUIDITY (14:00-03:00 BKK)",
    },
    "h1_swing": {
        "name": "h1_swing",
        "main_tf": TimeFrame.H1,
        "htf": TimeFrame.H4,
        "sub_tf": TimeFrame.M15,
        "main_label": "1H",
        "htf_label": "4H",
        "sub_label": "15m",
        "sub_minutes": 15,
        "default_atr": 420.0,
        "zz_legs": 8,
        "zz_dev_pct": 1.5,
        "be_trigger_r": 1.00,
        "strict_htf_trend": True,
        "default_ttl_min": 90,
        "recommended_session": "24_7_STRICT_H4_TREND",
    },
}


def get_btc_profile(profile: str = "m15_sniper") -> Dict[str, Any]:
    key = str(profile or "m15_sniper").strip().lower()
    if key not in BTC_PROFILES:
        raise ValueError(f"Unsupported BTC profile '{profile}'. Choose from: {list(BTC_PROFILES.keys())}")
    return BTC_PROFILES[key]


def compute_btc_sl_bounds(atr: float, spread: float = 6.40) -> Tuple[float, float]:
    """Compute dynamic ATR-scaled [min_sl_usd, max_sl_usd] for BTC/USD Hard Risk Gate."""
    safe_atr = max(float(atr or 0.0), 50.0)
    safe_sp = max(float(spread or 0.0), 1.0)
    min_sl = round(max(safe_atr * MIN_BTC_SL_ATR_MULT, safe_sp * 3.0), 2)
    max_sl = round(max(safe_atr * MAX_BTC_SL_ATR_MULT, min_sl + 50.0), 2)
    return min_sl, max_sl


def summarize_btc_candles(bars: List[Bar], atr: float, limit: int = 15) -> List[Dict[str, Any]]:
    if not bars:
        return []
    safe_atr = atr if (atr and atr > 0) else 100.0
    out: List[Dict[str, Any]] = []
    for b in bars[-limit:]:
        rng = max(b.high - b.low, 0.0)
        body = abs(b.close - b.open)
        upper_wick = b.high - max(b.open, b.close)
        lower_wick = min(b.open, b.close) - b.low
        out.append({
            "bkk_time": to_bangkok(b.open_time).strftime("%Y-%m-%d %H:%M"),
            "open": round(b.open, 2),
            "high": round(b.high, 2),
            "low": round(b.low, 2),
            "close": round(b.close, 2),
            "dir": "BULL" if b.close >= b.open else "BEAR",
            "body_usd": round(body, 2),
            "range_usd": round(rng, 2),
            "upper_wick_pct": round((upper_wick / rng) * 100.0, 1) if rng > 0 else 0.0,
            "lower_wick_pct": round((lower_wick / rng) * 100.0, 1) if rng > 0 else 0.0,
            "range_x_atr": round(rng / safe_atr, 2),
            "confirmed": bool(b.is_confirmed),
        })
    return out


def _get_recent_closed_btc_trades(limit: int = 5) -> List[Dict[str, Any]]:
    try:
        from src.storage.database import SessionLocal
        from src.storage.models import TradeHistoryModel
        db = SessionLocal()
        try:
            rows = (
                db.query(TradeHistoryModel)
                .filter(TradeHistoryModel.symbol.ilike("%BTC%"))
                .order_by(TradeHistoryModel.close_time.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "ticket": r.ticket,
                    "symbol": r.symbol,
                    "direction": r.direction,
                    "close_price": r.close_price,
                    "profit_usd": r.profit_usd,
                    "outcome": r.outcome,
                    "exit_reason": r.exit_reason,
                    "close_time": r.close_time.isoformat() if r.close_time else None,
                }
                for r in rows
            ]
        finally:
            db.close()
    except Exception as exc:
        logger.debug(f"Could not read recent BTC trade history: {exc}")
        return []


def evaluate_btc_approach_momentum(bars_sub: List[Bar], main_atr: float) -> Dict[str, Any]:
    """
    Knife Guard / Rocket Surge detector on sub-bars (M5 for m15_sniper, M15 for h1_swing).
    """
    sub_atr = max(main_atr * 0.60, 30.0)
    if not bars_sub:
        return {
            "buy_side_status": "SAFE_TO_LIMIT",
            "sell_side_status": "SAFE_TO_LIMIT",
            "max_recent_sub_range_x_atr": 0.0,
            "live_sub_range_x_atr": 0.0,
            "reason": "No sub-bars available — default safe",
        }

    recent_2 = bars_sub[-2:] if len(bars_sub) >= 2 else bars_sub[-1:]
    recent_3 = bars_sub[-3:] if len(bars_sub) >= 3 else recent_2
    live_b = bars_sub[-1]
    live_rng = max(live_b.high - live_b.low, 0.0)
    live_x_atr = round(live_rng / sub_atr, 2)
    max_recent_x_atr = round(max((max(b.high - b.low, 0.0) / sub_atr) for b in recent_2), 2)

    def _is_bear_impulse(b: Bar) -> bool:
        rng = max(b.high - b.low, 0.01)
        body = b.open - b.close
        return (body > 0) and ((rng / sub_atr) >= 1.50) and ((body / rng) >= 0.65)

    def _is_bull_impulse(b: Bar) -> bool:
        rng = max(b.high - b.low, 0.01)
        body = b.close - b.open
        return (body > 0) and ((rng / sub_atr) >= 1.50) and ((body / rng) >= 0.65)

    drop_3 = recent_3[0].open - recent_3[-1].close
    bear_streak_3 = all(b.close < b.open for b in recent_3) and len(recent_3) == 3
    severe_drop_3 = (drop_3 >= main_atr * 1.80) and (bear_streak_3 or drop_3 >= main_atr * 2.30)

    surge_3 = recent_3[-1].close - recent_3[0].open
    bull_streak_3 = all(b.close > b.open for b in recent_3) and len(recent_3) == 3
    severe_surge_3 = (surge_3 >= main_atr * 1.80) and (bull_streak_3 or surge_3 >= main_atr * 2.30)

    fast_bear = any(_is_bear_impulse(b) for b in recent_2) or severe_drop_3
    fast_bull = any(_is_bull_impulse(b) for b in recent_2) or severe_surge_3

    buy_status = "FAST_IMPULSE_WAIT" if fast_bear else "SAFE_TO_LIMIT"
    sell_status = "FAST_IMPULSE_WAIT" if fast_bull else "SAFE_TO_LIMIT"

    reasons = []
    if fast_bear:
        reasons.append(f"แรงเทขายทุบเร็ว (max_range={max_recent_x_atr:.2f}x sub_ATR, 3-bar drop=${drop_3:.1f}) ชะลอรับมีดก่อนดัก Buy")
    if fast_bull:
        reasons.append(f"แรงซื้อพุ่งกระชาก (max_range={max_recent_x_atr:.2f}x sub_ATR, 3-bar surge=${surge_3:.1f}) ชะลอขวางจรวดก่อนดัก Sell")
    if not reasons:
        reasons.append(f"ความเร็วแท่งย่อยปกติ (max_range={max_recent_x_atr:.2f}x sub_ATR < 1.50) วาง Limit ดักโซนได้ทันที")

    return {
        "buy_side_status": buy_status,
        "sell_side_status": sell_status,
        "max_recent_sub_range_x_atr": max_recent_x_atr,
        "live_sub_range_x_atr": live_x_atr,
        "three_bar_drop_usd": round(drop_3, 2),
        "three_bar_surge_usd": round(surge_3, 2),
        "reason": "; ".join(reasons),
    }


def extract_fresh_sub_zones(
    bars_sub: List[Bar],
    curr_price: float,
    main_atr: float,
    sub_label: str = "5m",
) -> Dict[str, Any]:
    if not bars_sub or len(bars_sub) < 15:
        return {
            "sub_demand_zones": [],
            "sub_supply_zones": [],
            "nearest_sub_demand": None,
            "nearest_sub_supply": None,
        }

    sub_atr = max(main_atr * 0.60, 30.0)
    raw = detect_demand_supply_zones(bars_sub, min_bars=15, timeframe_label=sub_label, atr_val=sub_atr)
    fresh_demands = [
        z for z in raw.get("demand_zones", [])
        if int(z.get("retest_count", 0)) <= 1 and not z.get("is_broken")
    ]
    fresh_supplies = [
        z for z in raw.get("supply_zones", [])
        if int(z.get("retest_count", 0)) <= 1 and not z.get("is_broken")
    ]

    valid_d = [
        z for z in fresh_demands
        if curr_price <= 0 or float(z["zone_low"]) <= (curr_price + 0.25 * sub_atr)
    ]
    valid_s = [
        z for z in fresh_supplies
        if curr_price <= 0 or float(z["zone_high"]) >= (curr_price - 0.25 * sub_atr)
    ]

    def _dist(z: Dict[str, Any]) -> float:
        zl, zh = float(z["zone_low"]), float(z["zone_high"])
        if zl <= curr_price <= zh:
            return 0.0
        return min(abs(curr_price - zl), abs(curr_price - zh))

    nearest_d = min(valid_d, key=_dist) if (valid_d and curr_price > 0) else (valid_d[-1] if valid_d else None)
    nearest_s = min(valid_s, key=_dist) if (valid_s and curr_price > 0) else (valid_s[-1] if valid_s else None)

    return {
        "sub_demand_zones": fresh_demands[-3:],
        "sub_supply_zones": fresh_supplies[-3:],
        "nearest_sub_demand": nearest_d,
        "nearest_sub_supply": nearest_s,
    }


def _zone_has_golden_confluence(zone: Dict[str, Any], fibo_data: Optional[Dict[str, Any]]) -> bool:
    conf = zone.get("fibo_confluence") or {}
    if conf.get("has_confluence"):
        return True
    if not isinstance(fibo_data, dict):
        return False
    zl, zh = float(zone["zone_low"]), float(zone["zone_high"])
    for key in ("fibo_650", "fibo_618"):
        val = fibo_data.get(key)
        if val is not None and zl <= float(val) <= zh:
            return True
    return False


def _zone_has_ok_fibo_or_htf_rr(
    zone: Dict[str, Any],
    fibo_data: Optional[Dict[str, Any]],
) -> Tuple[bool, Optional[float], str]:
    if zone.get("is_htf_role_reversal"):
        return True, None, "HTF_ROLE_REVERSAL"
    conf = zone.get("fibo_confluence") or {}
    zl, zh = float(zone["zone_low"]), float(zone["zone_high"])
    if conf.get("has_ok_fibo") or conf.get("fibo_tier") in ("GOLDEN_ZONE", "TREND_PULLBACK"):
        tlv = conf.get("fibo_target_level") or conf.get("overlap_mid")
        if tlv is not None and zl <= float(tlv) <= zh:
            return True, round(float(tlv), 2), "TREND_PULLBACK_FIBO"
        return True, None, "TREND_PULLBACK_FIBO"

    if isinstance(fibo_data, dict):
        f382 = fibo_data.get("fibo_382")
        f500 = fibo_data.get("fibo_500")
        f618 = fibo_data.get("fibo_618")
        if f500 is not None and zl <= float(f500) <= zh:
            return True, round(float(f500), 2), "TREND_PULLBACK_FIBO"
        if f382 is not None and zl <= float(f382) <= zh:
            return True, round(float(f382), 2), "TREND_PULLBACK_FIBO"
        if f382 is not None and f618 is not None:
            pb_low = min(float(f382), float(f618))
            pb_high = max(float(f382), float(f618))
            ov_low = max(zl, pb_low)
            ov_high = min(zh, pb_high)
            if ov_high >= ov_low:
                return True, round((ov_low + ov_high) / 2.0, 2), "TREND_PULLBACK_FIBO"
    return False, None, "NO_FIBO_SUPPORT"


def _evaluate_btc_zone_limit_candidate(
    zone: Dict[str, Any],
    direction: str,
    curr_price: float,
    safe_atr: float,
    moat: float,
    spread: float,
    fibo_data: Optional[Dict[str, Any]],
    opp_zone: Optional[Dict[str, Any]],
    entry_tier: str,
) -> Dict[str, Any]:
    """
    ATR-scaled BTC Limit candidate evaluator.
    Note: `NEARBY_GOLDEN_ZONE_SHIFT` is intentionally excluded per real MT5 BTC backtest evidence.
    """
    zl, zh = float(zone["zone_low"]), float(zone["zone_high"])
    width = max(zh - zl, 0.0)
    zmid = round((zl + zh) / 2.0, 2)
    conf = zone.get("fibo_confluence") or {}
    has_conf = _zone_has_golden_confluence(zone, fibo_data)
    has_ok_fibo, pb_target, support_tag = _zone_has_ok_fibo_or_htf_rr(zone, fibo_data)
    min_sl, max_sl = compute_btc_sl_bounds(safe_atr, spread)
    fibo_supported = bool(has_conf or has_ok_fibo or entry_tier != "NO_FIBO_SUPPORT")
    gate_reason = "OK"

    if entry_tier == "GOLDEN_ZONE_CONFLUENCE":
        ov_low = float(conf.get("overlap_low", zl))
        ov_high = float(conf.get("overlap_high", zh))
        f65 = conf.get("fibo_650") or (fibo_data.get("fibo_650") if isinstance(fibo_data, dict) else None)
        f618 = fibo_data.get("fibo_618") if isinstance(fibo_data, dict) else None
        if f65 is not None and ov_low <= float(f65) <= ov_high and zl <= float(f65) <= zh:
            raw_entry = round(float(f65), 2)
        elif f618 is not None and ov_low <= float(f618) <= ov_high and zl <= float(f618) <= zh:
            raw_entry = round(float(f618), 2)
        elif conf.get("overlap_mid") is not None:
            raw_entry = round(float(conf["overlap_mid"]), 2)
        else:
            raw_entry = zmid
        confirmation_policy = "IMMEDIATE_LIMIT_RELAXED"
    elif entry_tier in ("TREND_PULLBACK_FIBO", "HTF_ROLE_REVERSAL"):
        if pb_target is not None and zl <= pb_target <= zh:
            raw_entry = pb_target
        else:
            raw_entry = round(zl + width * 0.35, 2) if direction == "BUY" else round(zh - width * 0.35, 2)
        confirmation_policy = (
            "LIMIT_HTF_ROLE_REVERSAL" if support_tag == "HTF_ROLE_REVERSAL" else "LIMIT_FIBO_PULLBACK_WITH_KNIFE_GUARD"
        )
    else:
        raw_entry = round(zl + width * 0.35, 2) if direction == "BUY" else round(zh - width * 0.35, 2)
        confirmation_policy = "BLOCKED_SHALLOW_NO_FIBO"
        fibo_supported = False
        gate_reason = "ไม่มีแนว Fibo 38.2%-78.6% หรือ HTF Role Reversal รองรับ (โซนตื้น ห้ามตั้ง Blind Limit)"

    if direction == "BUY":
        sl = round(zl - moat, 2)
        safe_bound = round(sl + max_sl, 2)
        entry = round(min(raw_entry, safe_bound, zh), 2)
        if (entry - sl) < min_sl:
            sl = round(entry - min_sl, 2)
        sl_dist = round(entry - sl, 2)
        clamped_to_sl_cap = (raw_entry - entry) > (safe_atr * 0.60)
        if clamped_to_sl_cap:
            gate_reason = f"โซนกว้างเกินเพดาน SL 2.4x ATR (${max_sl:.1f}) — ให้รอ micro_buy_limit บนฐานย่อยแทน"
        tp_cap = (
            round(float(opp_zone["zone_low"]) - safe_atr * 0.25, 2)
            if opp_zone and float(opp_zone["zone_low"]) > entry
            else round(entry + sl_dist * 2.2, 2)
        )
        tp = round(min(entry + sl_dist * 2.0, tp_cap), 2)
        rr = round((tp - entry) / sl_dist, 2) if sl_dist > 0 else 0.0
        side_valid = bool(curr_price <= 0 or entry < curr_price)
        return {
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "sl_distance_usd": sl_dist,
            "min_sl_usd": min_sl,
            "max_sl_usd": max_sl,
            "rr_ratio": rr,
            "clamped_to_sl_cap": clamped_to_sl_cap,
            "below_current_price": side_valid,
            "passes_hard_gate": bool(
                fibo_supported
                and (not clamped_to_sl_cap)
                and side_valid
                and (min_sl - 0.5 <= sl_dist <= max_sl + 0.5)
                and (rr >= MIN_BTC_RR_RATIO)
                and (zl <= entry <= zh)
            ),
            "gate_reason": gate_reason,
            "entry_tier": entry_tier,
            "has_fibo_confluence": has_conf,
            "has_ok_fibo": bool(has_conf or has_ok_fibo),
            "confirmation_policy": confirmation_policy,
            "zone_low": round(zl, 2),
            "zone_high": round(zh, 2),
            "zone_label": zone.get("label"),
        }

    sl = round(zh + moat + max(spread, 0.0), 2)
    safe_bound = round(sl - max_sl, 2)
    entry = round(max(raw_entry, safe_bound, zl), 2)
    if (sl - entry) < min_sl:
        sl = round(entry + min_sl, 2)
    sl_dist = round(sl - entry, 2)
    clamped_to_sl_cap = (entry - raw_entry) > (safe_atr * 0.60)
    if clamped_to_sl_cap:
        gate_reason = f"โซนกว้างเกินเพดาน SL 2.4x ATR (${max_sl:.1f}) — ให้รอ micro_sell_limit บนฐานย่อยแทน"
    tp_cap = (
        round(float(opp_zone["zone_high"]) + safe_atr * 0.25, 2)
        if opp_zone and float(opp_zone["zone_high"]) < entry
        else round(entry - sl_dist * 2.2, 2)
    )
    tp = round(max(entry - sl_dist * 2.0, tp_cap), 2)
    rr = round((entry - tp) / sl_dist, 2) if sl_dist > 0 else 0.0
    side_valid = bool(curr_price <= 0 or entry > curr_price)
    return {
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "sl_distance_usd": sl_dist,
        "min_sl_usd": min_sl,
        "max_sl_usd": max_sl,
        "rr_ratio": rr,
        "clamped_to_sl_cap": clamped_to_sl_cap,
        "above_current_price": side_valid,
        "passes_hard_gate": bool(
            fibo_supported
            and (not clamped_to_sl_cap)
            and side_valid
            and (min_sl - 0.5 <= sl_dist <= max_sl + 0.5)
            and (rr >= MIN_BTC_RR_RATIO)
            and (zl <= entry <= zh)
        ),
        "gate_reason": gate_reason,
        "entry_tier": entry_tier,
        "has_fibo_confluence": has_conf,
        "has_ok_fibo": bool(has_conf or has_ok_fibo),
        "confirmation_policy": confirmation_policy,
        "zone_low": round(zl, 2),
        "zone_high": round(zh, 2),
        "zone_label": zone.get("label"),
    }


def select_btc_fibo_candidate(
    primary_zone: Optional[Dict[str, Any]],
    direction: str,
    curr_price: float,
    safe_atr: float,
    moat: float,
    spread: float,
    fibo_data: Optional[Dict[str, Any]],
    opp_zone: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """
    3-Tier BTC Limit-First Selection (without `NEARBY_GOLDEN_ZONE_SHIFT`):
    1) `GOLDEN_ZONE_CONFLUENCE`: primary zone overlaps Fibo 61.8%-78.6% (or 65% OTE).
    2) `HTF_ROLE_REVERSAL` / `TREND_PULLBACK_FIBO`: primary zone overlaps Fibo 38.2%-61.8% or HTF Role Reversal.
    3) `NO_FIBO_SUPPORT`: blocked (`passes_hard_gate=False`).
    """
    if not primary_zone:
        return None
    if _zone_has_golden_confluence(primary_zone, fibo_data):
        return _evaluate_btc_zone_limit_candidate(
            zone=primary_zone,
            direction=direction,
            curr_price=curr_price,
            safe_atr=safe_atr,
            moat=moat,
            spread=spread,
            fibo_data=fibo_data,
            opp_zone=opp_zone,
            entry_tier="GOLDEN_ZONE_CONFLUENCE",
        )
    prim_ok, _, prim_tag = _zone_has_ok_fibo_or_htf_rr(primary_zone, fibo_data)
    if prim_ok:
        tier_name = "HTF_ROLE_REVERSAL" if prim_tag == "HTF_ROLE_REVERSAL" else "TREND_PULLBACK_FIBO"
        return _evaluate_btc_zone_limit_candidate(
            zone=primary_zone,
            direction=direction,
            curr_price=curr_price,
            safe_atr=safe_atr,
            moat=moat,
            spread=spread,
            fibo_data=fibo_data,
            opp_zone=opp_zone,
            entry_tier=tier_name,
        )
    return _evaluate_btc_zone_limit_candidate(
        zone=primary_zone,
        direction=direction,
        curr_price=curr_price,
        safe_atr=safe_atr,
        moat=moat,
        spread=spread,
        fibo_data=fibo_data,
        opp_zone=opp_zone,
        entry_tier="NO_FIBO_SUPPORT",
    )


def build_btc_limit_entry_candidates(
    curr_price: float,
    curr_atr: float,
    spread: float,
    nearest_demand: Optional[Dict[str, Any]],
    nearest_supply: Optional[Dict[str, Any]],
    fibo_buy: Optional[Dict[str, Any]],
    fibo_sell: Optional[Dict[str, Any]],
    bars_sub: List[Bar],
    nearest_sub_demand: Optional[Dict[str, Any]] = None,
    nearest_sub_supply: Optional[Dict[str, Any]] = None,
    trend_indicators: Optional[Dict[str, Any]] = None,
    strict_htf_trend: bool = False,
    htf_label: str = "1H",
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "buy_limit_zone": None,
        "micro_buy_limit": None,
        "sub_buy_limit_zone": None,
        "sell_limit_zone": None,
        "micro_sell_limit": None,
        "sub_sell_limit_zone": None,
    }
    safe_atr = max(curr_atr, 50.0)
    min_sl, max_sl = compute_btc_sl_bounds(safe_atr, spread)
    moat = max(round(safe_atr * 0.20, 2), max(spread, 1.0) * 1.5)
    micro_moat = max(round(safe_atr * 0.15, 2), max(spread, 1.0) * 1.2)

    ti = trend_indicators or {}
    main_tr = str(ti.get("main_trend", "NEUTRAL")).upper()
    htf_tr = str(ti.get("htf_trend", "NEUTRAL")).upper()
    strong_bull = (htf_tr == "BULLISH" and main_tr == "BULLISH")
    strong_bear = (htf_tr == "BEARISH" and main_tr == "BEARISH")
    main_struct = ti.get("main_structure") or {}
    choch_bear = str(main_struct.get("live_break", "NONE")).upper() == "CHOCH_BEAR"
    choch_bull = str(main_struct.get("live_break", "NONE")).upper() == "CHOCH_BULL"

    if nearest_demand:
        zl, zh = float(nearest_demand["zone_low"]), float(nearest_demand["zone_high"])
        is_hq_d = (
            (htf_label in str(nearest_demand.get("timeframe", "")))
            or _zone_has_golden_confluence(nearest_demand, fibo_buy)
            or bool(nearest_demand.get("is_htf_role_reversal"))
        )
        buy_cand = select_btc_fibo_candidate(
            primary_zone=nearest_demand,
            direction="BUY",
            curr_price=curr_price,
            safe_atr=safe_atr,
            moat=moat,
            spread=spread,
            fibo_data=fibo_buy,
            opp_zone=nearest_supply,
        )
        if buy_cand:
            if strict_htf_trend and (htf_tr == "BEARISH" or strong_bear):
                buy_cand["passes_hard_gate"] = False
                buy_cand["gate_reason"] = f"โปรไฟล์ Swing บังคับตามเทรนด์ใหญ่ ({htf_label}={htf_tr}) ห้ามดัก Buy สวนขาลง"
                buy_cand["confirmation_policy"] = "BLOCKED_STRICT_HTF_TREND"
            elif strong_bear and not is_hq_d:
                buy_cand["passes_hard_gate"] = False
                buy_cand["gate_reason"] = "ห้ามวาง Blind Buy Limit สวนเทรนด์ขาลงบนโซนย่อยที่ไม่มี Golden Zone / HTF RR"
                buy_cand["confirmation_policy"] = "BLOCKED_COUNTER_TREND_WEAK_ZONE"
            elif choch_bear and not is_hq_d:
                buy_cand["passes_hard_gate"] = False
                buy_cand["gate_reason"] = "เพิ่งเกิด CHoCH ขาลง — ห้ามตั้ง Blind Buy Limit บนโซนย่อย"
                buy_cand["confirmation_policy"] = "BLOCKED_CHOCH_COUNTER_TREND"
        out["buy_limit_zone"] = buy_cand

        # Micro-Structure Buy Limit when inside/near wide zone (> 2.0x ATR)
        in_or_near = curr_price > 0 and (zl - 0.20 * safe_atr) <= curr_price <= (zh + 0.80 * safe_atr)
        if in_or_near and bars_sub and ((zh - zl) > safe_atr * 2.0 or (buy_cand and buy_cand.get("clamped_to_sl_cap"))):
            recent_sub = bars_sub[-8:] if len(bars_sub) >= 3 else bars_sub
            local_low = min(b.low for b in recent_sub)
            if (zl - safe_atr * 0.25) <= local_low < (curr_price - max(spread * 1.5, 15.0)):
                m_sl = round(local_low - micro_moat, 2)
                m_max_entry = round(m_sl + max_sl, 2)
                ideal_pb = round(local_low + (curr_price - local_low) * 0.55, 2)
                max_below = round(curr_price - max(spread * 1.2, 10.0), 2)
                m_entry = round(min(ideal_pb, m_max_entry, max_below, zh + safe_atr * 0.15), 2)
                if (m_entry - m_sl) < min_sl:
                    m_sl = round(m_entry - min_sl, 2)
                m_sl_dist = round(m_entry - m_sl, 2)
                m_tp_cap = (
                    round(float(nearest_supply["zone_low"]) - safe_atr * 0.25, 2)
                    if nearest_supply and float(nearest_supply["zone_low"]) > m_entry
                    else round(m_entry + m_sl_dist * 2.2, 2)
                )
                m_tp = round(min(m_entry + m_sl_dist * 2.0, m_tp_cap), 2)
                m_rr = round((m_tp - m_entry) / m_sl_dist, 2) if m_sl_dist > 0 else 0.0
                ct_block_micro = strict_htf_trend and (htf_tr == "BEARISH" or strong_bear)
                out["micro_buy_limit"] = {
                    "anchor_sub_low": round(local_low, 2),
                    "entry": m_entry,
                    "sl": m_sl,
                    "tp": m_tp,
                    "sl_distance_usd": m_sl_dist,
                    "rr_ratio": m_rr,
                    "below_current_price": bool(m_entry < curr_price),
                    "passes_hard_gate": bool(
                        (not ct_block_micro)
                        and (m_entry < curr_price)
                        and (min_sl - 0.5 <= m_sl_dist <= max_sl + 0.5)
                        and (m_rr >= MIN_BTC_RR_RATIO)
                    ),
                    "note": f"ดักย่อฐานย่อยในโซนกว้าง (SL ใต้ Low ย่อย ${local_low:.2f})",
                }

    if nearest_supply:
        zl, zh = float(nearest_supply["zone_low"]), float(nearest_supply["zone_high"])
        is_hq_s = (
            (htf_label in str(nearest_supply.get("timeframe", "")))
            or _zone_has_golden_confluence(nearest_supply, fibo_sell)
            or bool(nearest_supply.get("is_htf_role_reversal"))
        )
        sell_cand = select_btc_fibo_candidate(
            primary_zone=nearest_supply,
            direction="SELL",
            curr_price=curr_price,
            safe_atr=safe_atr,
            moat=moat,
            spread=spread,
            fibo_data=fibo_sell,
            opp_zone=nearest_demand,
        )
        if sell_cand:
            if strict_htf_trend and (htf_tr == "BULLISH" or strong_bull):
                sell_cand["passes_hard_gate"] = False
                sell_cand["gate_reason"] = f"โปรไฟล์ Swing บังคับตามเทรนด์ใหญ่ ({htf_label}={htf_tr}) ห้ามดัก Sell สวนขาขึ้น"
                sell_cand["confirmation_policy"] = "BLOCKED_STRICT_HTF_TREND"
            elif strong_bull and not is_hq_s:
                sell_cand["passes_hard_gate"] = False
                sell_cand["gate_reason"] = "ห้ามวาง Blind Sell Limit สวนเทรนด์ขาขึ้นบนโซนย่อยที่ไม่มี Golden Zone / HTF RR"
                sell_cand["confirmation_policy"] = "BLOCKED_COUNTER_TREND_WEAK_ZONE"
            elif choch_bull and not is_hq_s:
                sell_cand["passes_hard_gate"] = False
                sell_cand["gate_reason"] = "เพิ่งเกิด CHoCH ขาขึ้น — ห้ามตั้ง Blind Sell Limit บนโซนย่อย"
                sell_cand["confirmation_policy"] = "BLOCKED_CHOCH_COUNTER_TREND"
        out["sell_limit_zone"] = sell_cand

        in_or_near = curr_price > 0 and (zl - 0.80 * safe_atr) <= curr_price <= (zh + 0.20 * safe_atr)
        if in_or_near and bars_sub and ((zh - zl) > safe_atr * 2.0 or (sell_cand and sell_cand.get("clamped_to_sl_cap"))):
            recent_sub = bars_sub[-8:] if len(bars_sub) >= 3 else bars_sub
            local_high = max(b.high for b in recent_sub)
            if (curr_price + max(spread * 1.5, 15.0)) < local_high <= (zh + safe_atr * 0.25):
                m_sl = round(local_high + micro_moat + max(spread, 0.0), 2)
                m_min_entry = round(m_sl - max_sl, 2)
                ideal_rt = round(local_high - (local_high - curr_price) * 0.55, 2)
                min_above = round(curr_price + max(spread * 1.2, 10.0), 2)
                m_entry = round(max(ideal_rt, m_min_entry, min_above, zl - safe_atr * 0.15), 2)
                if (m_sl - m_entry) < min_sl:
                    m_sl = round(m_entry + min_sl, 2)
                m_sl_dist = round(m_sl - m_entry, 2)
                m_tp_cap = (
                    round(float(nearest_demand["zone_high"]) + safe_atr * 0.25, 2)
                    if nearest_demand and float(nearest_demand["zone_high"]) < m_entry
                    else round(m_entry - m_sl_dist * 2.2, 2)
                )
                m_tp = round(max(m_entry - m_sl_dist * 2.0, m_tp_cap), 2)
                m_rr = round((m_entry - m_tp) / m_sl_dist, 2) if m_sl_dist > 0 else 0.0
                ct_block_micro = strict_htf_trend and (htf_tr == "BULLISH" or strong_bull)
                out["micro_sell_limit"] = {
                    "anchor_sub_high": round(local_high, 2),
                    "entry": m_entry,
                    "sl": m_sl,
                    "tp": m_tp,
                    "sl_distance_usd": m_sl_dist,
                    "rr_ratio": m_rr,
                    "above_current_price": bool(m_entry > curr_price),
                    "passes_hard_gate": bool(
                        (not ct_block_micro)
                        and (m_entry > curr_price)
                        and (min_sl - 0.5 <= m_sl_dist <= max_sl + 0.5)
                        and (m_rr >= MIN_BTC_RR_RATIO)
                    ),
                    "note": f"ดักเด้งต้านย่อยในโซนกว้าง (SL เหนือ High ย่อย ${local_high:.2f})",
                }

    if nearest_sub_demand:
        zl, zh = float(nearest_sub_demand["zone_low"]), float(nearest_sub_demand["zone_high"])
        sl = round(zl - micro_moat, 2)
        max_safe_entry = round(sl + max_sl, 2)
        max_below_curr = round(curr_price - max(spread * 1.2, 10.0), 2) if curr_price > 0 else zh
        raw_entry = round(zl + (zh - zl) * 0.70, 2)
        entry = round(min(raw_entry, max_safe_entry, max_below_curr, zh), 2)
        if (entry - sl) < min_sl:
            sl = round(entry - min_sl, 2)
        sl_dist = round(entry - sl, 2)
        opp_s = [
            float(s["zone_low"]) for s in (nearest_sub_supply, nearest_supply)
            if s and float(s["zone_low"]) > entry
        ]
        tp_cap = round(min(opp_s) - safe_atr * 0.20, 2) if opp_s else round(entry + sl_dist * 2.2, 2)
        tp = round(min(entry + sl_dist * 2.0, tp_cap), 2)
        rr = round((tp - entry) / sl_dist, 2) if sl_dist > 0 else 0.0
        ct_block = strict_htf_trend and (htf_tr == "BEARISH" or strong_bear)
        out["sub_buy_limit_zone"] = {
            "pattern": nearest_sub_demand.get("pattern"),
            "zone_low": zl,
            "zone_high": zh,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "sl_distance_usd": sl_dist,
            "rr_ratio": rr,
            "below_current_price": bool(curr_price <= 0 or entry < curr_price),
            "passes_hard_gate": bool(
                (not ct_block)
                and (curr_price <= 0 or entry < curr_price)
                and (min_sl - 0.5 <= sl_dist <= max_sl + 0.5)
                and (rr >= MIN_BTC_RR_RATIO)
                and (entry > sl)
            ),
        }

    if nearest_sub_supply:
        zl, zh = float(nearest_sub_supply["zone_low"]), float(nearest_sub_supply["zone_high"])
        sl = round(zh + micro_moat + max(spread, 0.0), 2)
        min_safe_entry = round(sl - max_sl, 2)
        min_above_curr = round(curr_price + max(spread * 1.2, 10.0), 2) if curr_price > 0 else zl
        raw_entry = round(zh - (zh - zl) * 0.70, 2)
        entry = round(max(raw_entry, min_safe_entry, min_above_curr, zl), 2)
        if (sl - entry) < min_sl:
            sl = round(entry + min_sl, 2)
        sl_dist = round(sl - entry, 2)
        opp_d = [
            float(d["zone_high"]) for d in (nearest_sub_demand, nearest_demand)
            if d and float(d["zone_high"]) < entry
        ]
        tp_cap = round(max(opp_d) + safe_atr * 0.20, 2) if opp_d else round(entry - sl_dist * 2.2, 2)
        tp = round(max(entry - sl_dist * 2.0, tp_cap), 2)
        rr = round((entry - tp) / sl_dist, 2) if sl_dist > 0 else 0.0
        ct_block = strict_htf_trend and (htf_tr == "BULLISH" or strong_bull)
        out["sub_sell_limit_zone"] = {
            "pattern": nearest_sub_supply.get("pattern"),
            "zone_low": zl,
            "zone_high": zh,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "sl_distance_usd": sl_dist,
            "rr_ratio": rr,
            "above_current_price": bool(curr_price <= 0 or entry > curr_price),
            "passes_hard_gate": bool(
                (not ct_block)
                and (curr_price <= 0 or entry > curr_price)
                and (min_sl - 0.5 <= sl_dist <= max_sl + 0.5)
                and (rr >= MIN_BTC_RR_RATIO)
                and (entry < sl)
            ),
        }

    return out


def scan_btc_setup(
    profile: str = "m15_sniper",
    adapter: Optional[MT5DataAdapter] = None,
    client: Optional[MT5Client] = None,
    bars_override: Optional[Dict[str, List[Bar]]] = None,
    quote_override: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Scan BTC/USD structure for AI Trader Mode using backtest-validated Gold concepts.
    """
    prof = get_btc_profile(profile)
    adp = adapter or MT5DataAdapter()
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected and bars_override is None:
        cli.connect()

    symbol = "BTCUSDm"
    if bars_override is None and adp._ensure_connected():
        symbol = adp._resolve_symbol("BTCUSD") or "BTCUSDm"

    if bars_override is not None:
        bars_htf = bars_override.get("HTF", [])
        bars_main = bars_override.get("MAIN", [])
        bars_sub = bars_override.get("SUB", [])
    else:
        bars_htf = adp.get_bars(symbol, prof["htf"], limit=150) or []
        bars_main = adp.get_bars(symbol, prof["main_tf"], limit=200) or []
        bars_sub = adp.get_bars(symbol, prof["sub_tf"], limit=120) or []

    if not bars_main:
        return {"error": f"No {prof['main_label']} bars available for {symbol}", "symbol": symbol, "profile": prof["name"]}

    curr_price = round(bars_sub[-1].close if bars_sub else bars_main[-1].close, 2)
    spread = 6.40
    if quote_override is not None:
        curr_price = float(quote_override.get("price", curr_price))
        spread = float(quote_override.get("spread", spread))
    elif cli.is_connected:
        q = cli.get_symbol_quote(symbol)
        if "error" not in q:
            bid = float(q.get("bid") or curr_price)
            ask = float(q.get("ask") or curr_price)
            curr_price = round((bid + ask) / 2.0, 2)
            spread = round(max(ask - bid, 0.0), 2)

    atr_list = calculate_atr(bars_main, 14)
    curr_atr = round(max(float(atr_list[-1]["value"]), curr_price * 0.001), 2) if atr_list else prof["default_atr"]
    live_bar_range = round((bars_sub[-1].high - bars_sub[-1].low) if bars_sub else (bars_main[-1].high - bars_main[-1].low), 2)

    ema15_l = calculate_ema(bars_main, 15) if len(bars_main) >= 15 else []
    ma50_l = calculate_sma(bars_main, 50) if len(bars_main) >= 50 else []
    htf_ema50_l = calculate_ema(bars_htf, 50) if len(bars_htf) >= 50 else []

    ema15_v = round(ema15_l[-1]["value"], 2) if ema15_l else None
    ma50_v = round(ma50_l[-1]["value"], 2) if ma50_l else None
    htf_ema50_v = round(htf_ema50_l[-1]["value"], 2) if htf_ema50_l else None

    main_trend = (
        "BULLISH" if (ema15_v and ma50_v and ema15_v > ma50_v)
        else ("BEARISH" if (ema15_v and ma50_v and ema15_v < ma50_v) else "NEUTRAL")
    )
    htf_trend = (
        "BULLISH" if (htf_ema50_v and curr_price > htf_ema50_v + curr_atr * 0.5)
        else ("BEARISH" if (htf_ema50_v and curr_price < htf_ema50_v - curr_atr * 0.5) else "NEUTRAL")
    )
    main_structure = analyze_market_structure(bars_main, n_fractal=3) if len(bars_main) >= 15 else {}

    sr_main = build_sr_zones(symbol, bars_main, n_fractal=4, atr_multiplier=0.4)
    sr_htf = build_sr_zones(symbol, bars_htf, n_fractal=3, atr_multiplier=0.4) if len(bars_htf) >= 20 else []
    htf_rr = [z for z in sr_htf if z.is_role_reversed and z.is_active]

    main_supports = [
        {
            "type": "DEMAND",
            "pattern": f"{prof['main_label']}_SUPPORT",
            "timeframe": prof["main_label"],
            "label": f"{prof['main_label']} Support",
            "zone_high": round(z.price_high, 2),
            "zone_low": round(z.price_low, 2),
            "zone_mid": round(z.price_mid, 2),
            "created_time": z.last_tested_time.isoformat() if getattr(z, "last_tested_time", None) else None,
            "is_broken": z.is_broken,
            "retest_count": z.touch_count,
            "confluence": 1,
        }
        for z in sr_main
        if z.zone_type == "SUPPORT" and not z.is_broken and z.is_active and z.touch_count <= MAX_ZONE_RETESTS
    ]
    main_resistances = [
        {
            "type": "SUPPLY",
            "pattern": f"{prof['main_label']}_RESISTANCE",
            "timeframe": prof["main_label"],
            "label": f"{prof['main_label']} Resistance",
            "zone_high": round(z.price_high, 2),
            "zone_low": round(z.price_low, 2),
            "zone_mid": round(z.price_mid, 2),
            "created_time": z.last_tested_time.isoformat() if getattr(z, "last_tested_time", None) else None,
            "is_broken": z.is_broken,
            "retest_count": z.touch_count,
            "confluence": 1,
        }
        for z in sr_main
        if z.zone_type == "RESISTANCE" and not z.is_broken and z.is_active and z.touch_count <= MAX_ZONE_RETESTS
    ]

    ds_main = detect_demand_supply_zones(bars_main, min_bars=15, timeframe_label=prof["main_label"], atr_val=curr_atr)
    ds_htf = (
        detect_demand_supply_zones(bars_htf, min_bars=15, timeframe_label=prof["htf_label"], atr_val=curr_atr * 2.0)
        if len(bars_htf) >= 15
        else {"demand_zones": [], "supply_zones": []}
    )

    demands = sorted(
        combine_overlapping_zones(ds_main["demand_zones"] + ds_htf["demand_zones"] + main_supports, curr_atr),
        key=lambda d: abs(curr_price - float(d["zone_high"])),
    )
    supplies = sorted(
        combine_overlapping_zones(ds_main["supply_zones"] + ds_htf["supply_zones"] + main_resistances, curr_atr),
        key=lambda s: abs(curr_price - float(s["zone_low"])),
    )

    zz = detect_zigzag_pivots(bars_main, pivot_legs=prof["zz_legs"], min_deviation_pct=prof["zz_dev_pct"]) if len(bars_main) >= 20 else []
    if len(zz) < 2 and len(bars_main) >= 15:
        zz = detect_zigzag_pivots(bars_main, pivot_legs=5, min_deviation_pct=prof["zz_dev_pct"] * 0.65)

    major_fibo_up: Dict[str, Any] = {}
    minor_fibo_up: Dict[str, Any] = {}
    major_fibo_down: Dict[str, Any] = {}
    minor_fibo_down: Dict[str, Any] = {}

    if len(zz) >= 2:
        last_p, prev_p = zz[-1], zz[-2]
        bars_since = bars_main[last_p.index:] if last_p.index < len(bars_main) else []
        if last_p.pivot_type == -1:
            proj_high = max((b.high for b in bars_since), default=last_p.price)
            if (proj_high - last_p.price) >= (curr_atr * 2.0):
                minor_fibo_up = calculate_fibonacci_retracement(proj_high, last_p.price, label="Minor", direction="UP")
            if (prev_p.price - last_p.price) >= (curr_atr * 2.0):
                minor_fibo_down = calculate_fibonacci_retracement(prev_p.price, last_p.price, label="Minor", direction="DOWN")
        else:
            proj_low = min((b.low for b in bars_since), default=last_p.price)
            if (last_p.price - proj_low) >= (curr_atr * 2.0):
                minor_fibo_down = calculate_fibonacci_retracement(last_p.price, proj_low, label="Minor", direction="DOWN")
            if (last_p.price - prev_p.price) >= (curr_atr * 2.0):
                minor_fibo_up = calculate_fibonacci_retracement(last_p.price, prev_p.price, label="Minor", direction="UP")

        high_pivs = [p for p in zz if p.pivot_type == 1]
        low_pivs = [p for p in zz if p.pivot_type == -1]
        if high_pivs and low_pivs:
            mh = max(high_pivs, key=lambda p: p.price)
            ml = min(low_pivs, key=lambda p: p.price)
            if (mh.price - ml.price) >= (curr_atr * 4.0):
                major_fibo_up = calculate_fibonacci_retracement(mh.price, ml.price, label="Major", direction="UP")
                major_fibo_down = calculate_fibonacci_retracement(mh.price, ml.price, label="Major", direction="DOWN")

    major_fibo_up = major_fibo_up or minor_fibo_up
    major_fibo_down = major_fibo_down or minor_fibo_down
    rr_tol = curr_atr * 0.25

    for d in demands:
        maj_c = check_fibo_confluence(d["zone_high"], d["zone_low"], major_fibo_up) if major_fibo_up else {"has_confluence": False, "has_ok_fibo": False, "fibo_tier": "NONE"}
        min_c = check_fibo_confluence(d["zone_high"], d["zone_low"], minor_fibo_up) if minor_fibo_up else {"has_confluence": False, "has_ok_fibo": False, "fibo_tier": "NONE"}
        conf = dict(
            min_c if min_c.get("has_confluence")
            else (maj_c if maj_c.get("has_confluence")
                  else (min_c if min_c.get("has_ok_fibo")
                        else (maj_c if maj_c.get("has_ok_fibo") else (min_c if minor_fibo_up else maj_c))))
        )
        conf["double_confluence"] = bool(maj_c.get("has_confluence") and min_c.get("has_confluence"))
        d["fibo_confluence"] = conf
        d["is_htf_role_reversal"] = any(
            rr.zone_type == "RESISTANCE" and max(float(d["zone_low"]), rr.price_low - rr_tol) <= min(float(d["zone_high"]), rr.price_high + rr_tol)
            for rr in htf_rr
        )

    for s in supplies:
        maj_c = check_fibo_confluence(s["zone_high"], s["zone_low"], major_fibo_down) if major_fibo_down else {"has_confluence": False, "has_ok_fibo": False, "fibo_tier": "NONE"}
        min_c = check_fibo_confluence(s["zone_high"], s["zone_low"], minor_fibo_down) if minor_fibo_down else {"has_confluence": False, "has_ok_fibo": False, "fibo_tier": "NONE"}
        conf = dict(
            min_c if min_c.get("has_confluence")
            else (maj_c if maj_c.get("has_confluence")
                  else (min_c if min_c.get("has_ok_fibo")
                        else (maj_c if maj_c.get("has_ok_fibo") else (min_c if minor_fibo_down else maj_c))))
        )
        conf["double_confluence"] = bool(maj_c.get("has_confluence") and min_c.get("has_confluence"))
        s["fibo_confluence"] = conf
        s["is_htf_role_reversal"] = any(
            rr.zone_type == "SUPPORT" and max(float(s["zone_low"]), rr.price_low - rr_tol) <= min(float(s["zone_high"]), rr.price_high + rr_tol)
            for rr in htf_rr
        )

    below_demands = [d for d in demands if float(d["zone_low"]) <= curr_price + curr_atr * 0.20]
    above_supplies = [s for s in supplies if float(s["zone_high"]) >= curr_price - curr_atr * 0.20]
    nearest_demand = below_demands[0] if below_demands else (demands[0] if demands else None)
    nearest_supply = above_supplies[0] if above_supplies else (supplies[0] if supplies else None)

    mom = evaluate_btc_approach_momentum(bars_sub, curr_atr)
    status = "WAIT_FOR_ZONE"
    if mom["buy_side_status"] == "FAST_IMPULSE_WAIT":
        status = "REJECTED_FALLING_KNIFE"
    elif mom["sell_side_status"] == "FAST_IMPULSE_WAIT":
        status = "REJECTED_ROCKET_SURGE"
    elif nearest_demand and (float(nearest_demand["zone_low"]) <= curr_price <= float(nearest_demand["zone_high"]) + 0.35 * curr_atr):
        status = "NEAR_DEMAND_ZONE"
    elif nearest_supply and (float(nearest_supply["zone_low"]) - 0.35 * curr_atr <= curr_price <= float(nearest_supply["zone_high"])):
        status = "NEAR_SUPPLY_ZONE"

    return {
        "symbol": symbol,
        "mt5_symbol": symbol,
        "profile": prof["name"],
        "current_price": curr_price,
        "current_atr": curr_atr,
        "spread": spread,
        "live_bar_range": live_bar_range,
        "status": status,
        "session_info": detect_trading_session(),
        "trend_indicators": {
            "main_timeframe": prof["main_label"],
            "htf_timeframe": prof["htf_label"],
            "main_trend": main_trend,
            "htf_trend": htf_trend,
            "ema15": ema15_v,
            "sma50": ma50_v,
            "htf_ema50": htf_ema50_v,
            "main_structure": main_structure,
        },
        "demand_zones": demands,
        "supply_zones": supplies,
        "nearest_demand": nearest_demand,
        "nearest_supply": nearest_supply,
        "fibo_buy": minor_fibo_up or major_fibo_up,
        "fibo_sell": minor_fibo_down or major_fibo_down,
        "major_fibo": major_fibo_up or major_fibo_down,
        "bars_htf": bars_htf,
        "bars_main": bars_main,
        "bars_sub": bars_sub,
    }


def _parse_iso_utc(ts_str: Any) -> Optional[datetime]:
    if not ts_str:
        return None
    if isinstance(ts_str, datetime):
        return ts_str if ts_str.tzinfo else ts_str.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _calc_ema_series(closes: List[float], period: int) -> List[float]:
    if not closes:
        return []
    k = 2.0 / (period + 1.0)
    res = [closes[0]]
    for val in closes[1:]:
        res.append(val * k + res[-1] * (1.0 - k))
    return res


def _calc_sma_series(closes: List[float], period: int) -> List[Optional[float]]:
    return [
        None if i + 1 < period else sum(closes[i + 1 - period : i + 1]) / float(period)
        for i in range(len(closes))
    ]


def _draw_btc_candlestick_panel(
    ax: Any,
    bars: List[Bar],
    all_bars_for_ma: List[Bar],
    demands: List[Dict[str, Any]],
    supplies: List[Dict[str, Any]],
    fibo_buy: Dict[str, Any],
    fibo_sell: Dict[str, Any],
    current_price: float,
    panel_title: str,
    planned_trade: Optional[Dict[str, Any]] = None,
) -> None:
    ax.set_facecolor("#131722")
    if not bars:
        ax.text(0.5, 0.5, "No MT5 Bars Available", color="#94a3b8", ha="center", va="center", fontsize=12)
        ax.set_title(panel_title, color="#e2e8f0", fontsize=10.5, fontweight="bold")
        return

    n = len(bars)
    bar_times = [b.open_time if b.open_time.tzinfo else b.open_time.replace(tzinfo=timezone.utc) for b in bars]
    width = 0.62
    for i, b in enumerate(bars):
        is_bull = b.close >= b.open
        col = "#089981" if is_bull else "#f23645"
        ax.plot([i, i], [b.low, b.high], color=col, linewidth=1.1, zorder=3)
        body_low = min(b.open, b.close)
        body_h = max(abs(b.close - b.open), 1.5)
        ax.add_patch(
            patches.Rectangle((i - width / 2.0, body_low), width, body_h, facecolor=col, edgecolor=col, linewidth=0.5, zorder=4)
        )

    full_closes = [b.close for b in all_bars_for_ma] if len(all_bars_for_ma) >= n else [b.close for b in bars]
    ema15 = _calc_ema_series(full_closes, 15)[-n:]
    sma50 = _calc_sma_series(full_closes, 50)[-n:]
    ax.plot(range(n), ema15, color="#f59e0b", linewidth=1.2, linestyle="--", label="EMA 15", alpha=0.9, zorder=5)
    valid_50 = [(idx, val) for idx, val in enumerate(sma50) if val is not None]
    if valid_50:
        x50, y50 = zip(*valid_50)
        ax.plot(x50, y50, color="#38bdf8", linewidth=1.4, label="MA 50", alpha=0.9, zorder=5)

    def _find_anchor_index(created_time_raw: Any) -> int:
        dt = _parse_iso_utc(created_time_raw)
        if dt is None:
            return 0
        for idx, bt in enumerate(bar_times):
            if bt >= dt:
                return idx
        return max(0, n - 2)

    right_ext = n + 3
    visible_low = min(b.low for b in bars)
    visible_high = max(b.high for b in bars)
    pad = max((visible_high - visible_low) * 0.18, 80.0)
    y_min = visible_low - pad * 0.5
    y_max = visible_high + pad * 0.5

    for z in (demands or [])[:3]:
        zl, zh = float(z["zone_low"]), float(z["zone_high"])
        if zh < y_min or zl > y_max:
            continue
        start_x = _find_anchor_index(z.get("created_time"))
        ax.add_patch(
            patches.Rectangle((start_x, zl), right_ext - start_x, max(zh - zl, 2.0), linewidth=1.1, edgecolor="#00c076", facecolor="#00c076", alpha=0.18, clip_on=True, zorder=2)
        )
        ymid = max(min((zl + zh) / 2.0, y_max - 15.0), y_min + 15.0)
        lbl = f"{z.get('pattern', 'DEM')} {z.get('timeframe', '')} [{zl:.0f}-{zh:.0f}]"
        ax.text(right_ext - 0.3, ymid, lbl, color="#34d399", fontsize=7.5, ha="right", va="center", fontweight="bold", clip_on=True, zorder=6)

    for z in (supplies or [])[:3]:
        zl, zh = float(z["zone_low"]), float(z["zone_high"])
        if zh < y_min or zl > y_max:
            continue
        start_x = _find_anchor_index(z.get("created_time"))
        ax.add_patch(
            patches.Rectangle((start_x, zl), right_ext - start_x, max(zh - zl, 2.0), linewidth=1.1, edgecolor="#ef4444", facecolor="#ef4444", alpha=0.18, clip_on=True, zorder=2)
        )
        ymid = max(min((zl + zh) / 2.0, y_max - 15.0), y_min + 15.0)
        lbl = f"{z.get('pattern', 'SUP')} {z.get('timeframe', '')} [{zl:.0f}-{zh:.0f}]"
        ax.text(right_ext - 0.3, ymid, lbl, color="#f87171", fontsize=7.5, ha="right", va="center", fontweight="bold", clip_on=True, zorder=6)

    for fib_obj, tag in ((fibo_buy, "Buy OTE 65%"), (fibo_sell, "Sell OTE 65%")):
        f65 = fib_obj.get("fibo_650") if isinstance(fib_obj, dict) else None
        if f65 and (y_min <= float(f65) <= y_max):
            ax.axhline(float(f65), color="#fbbf24", linestyle=":", linewidth=1.0, alpha=0.75, zorder=3)
            ax.text(0.5, float(f65), f" {tag}: ${float(f65):.1f}", color="#fbbf24", fontsize=7.2, va="bottom", clip_on=True, zorder=6)

    if current_price > 0:
        ax.axhline(current_price, color="#e2e8f0", linestyle="-.", linewidth=0.9, alpha=0.7, zorder=5)

    if planned_trade:
        ep = float(planned_trade.get("entry") or 0.0)
        sl = float(planned_trade.get("sl") or 0.0)
        tp = float(planned_trade.get("tp") or 0.0)
        if ep > 0:
            ax.axhline(ep, color="#3b82f6", linestyle="-", linewidth=1.3, label=f"Entry ${ep:.1f}", zorder=6)
        if sl > 0:
            ax.axhline(sl, color="#ef4444", linestyle="--", linewidth=1.3, label=f"SL ${sl:.1f}", zorder=6)
        if tp > 0:
            ax.axhline(tp, color="#10b981", linestyle="--", linewidth=1.3, label=f"TP ${tp:.1f}", zorder=6)

    step = max(1, n // 6)
    tick_idxs = list(range(0, n, step))
    if (n - 1) not in tick_idxs:
        if tick_idxs and ((n - 1) - tick_idxs[-1]) < max(2, step // 2):
            tick_idxs[-1] = n - 1
        else:
            tick_idxs.append(n - 1)
    ax.set_xticks(tick_idxs)
    ax.set_xticklabels([to_bangkok(bar_times[i]).strftime("%H:%M") for i in tick_idxs], color="#94a3b8", fontsize=8)
    ax.tick_params(colors="#94a3b8")
    ax.yaxis.tick_right()
    ax.grid(True, linestyle="--", alpha=0.14, color="#64748b")
    for spine in ax.spines.values():
        spine.set_color("#2a2e39")

    ax.set_xlim(-1, right_ext + 0.5)
    ax.set_ylim(y_min, y_max)
    ax.legend(loc="upper left", facecolor="#1e222d", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.8)
    ax.set_title(panel_title, color="#f8fafc", fontsize=10.5, fontweight="bold", pad=8)


def render_btc_ai_chart(
    symbol: str,
    bars_main: List[Bar],
    bars_sub: List[Bar],
    setup_data: Dict[str, Any],
    profile: str = "m15_sniper",
    event_tag: str = "CONTEXT",
    planned_trade: Optional[Dict[str, Any]] = None,
    ai_note: str = "",
    extra_audit: Optional[Dict[str, Any]] = None,
    base_screenshots_dir: Optional[Path] = None,
) -> Dict[str, str]:
    prof = get_btc_profile(profile)
    now_bkk = datetime.now(TZ_BANGKOK)
    root_dir = (
        (base_screenshots_dir or settings.screenshots_dir)
        / "btc_ai_trader"
        / now_bkk.strftime("%Y-%m")
        / now_bkk.strftime("%Y-%m-%d")
    )
    root_dir.mkdir(parents=True, exist_ok=True)

    safe_tag = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in event_tag.upper())[:32]
    fname_base = f"{symbol}_{prof['name'].upper()}_{now_bkk.strftime('%H-%M-%S')}_{safe_tag}"
    img_path = root_dir / f"{fname_base}.png"
    json_path = root_dir / f"{fname_base}.json"

    curr_px = float(setup_data.get("current_price") or (bars_sub[-1].close if bars_sub else 0.0))
    curr_atr = float(setup_data.get("current_atr") or prof["default_atr"])
    demands = setup_data.get("demand_zones", [])
    supplies = setup_data.get("supply_zones", [])
    sub_zmap = extract_fresh_sub_zones(bars_sub, curr_px, curr_atr, sub_label=prof["sub_label"])
    sub_demands = sub_zmap["sub_demand_zones"] + list(demands)
    sub_supplies = sub_zmap["sub_supply_zones"] + list(supplies)
    fibo_buy = setup_data.get("fibo_buy") or {}
    fibo_sell = setup_data.get("fibo_sell") or {}

    fig, (ax_main, ax_sub) = plt.subplots(
        1, 2, figsize=(16, 7.2), gridspec_kw={"width_ratios": [1.25, 1.0], "wspace": 0.12}, facecolor="#0d1117"
    )
    try:
        _draw_btc_candlestick_panel(
            ax=ax_main,
            bars=bars_main[-80:],
            all_bars_for_ma=bars_main,
            demands=demands,
            supplies=supplies,
            fibo_buy=fibo_buy,
            fibo_sell=fibo_sell,
            current_price=curr_px,
            panel_title=f"{symbol} [{prof['main_label']} Structure - 80 Bars] | ATR: ${curr_atr:.1f}",
            planned_trade=planned_trade,
        )
        _draw_btc_candlestick_panel(
            ax=ax_sub,
            bars=bars_sub[-40:],
            all_bars_for_ma=bars_sub,
            demands=sub_demands,
            supplies=sub_supplies,
            fibo_buy=fibo_buy,
            fibo_sell=fibo_sell,
            current_price=curr_px,
            panel_title=f"{symbol} [{prof['sub_label']} Execution - 40 Bars] | Last: ${curr_px:.1f} | BKK {now_bkk.strftime('%H:%M:%S')}",
            planned_trade=planned_trade,
        )
        fig.suptitle(
            f"BTC AI TRADER VISUAL AUDIT ({prof['name']}) — {symbol} [{safe_tag}] | Note: {ai_note or 'Structure & Chop Inspection'}",
            color="#f1f5f9",
            fontsize=11.5,
            fontweight="bold",
            y=0.98,
        )
        plt.savefig(img_path, facecolor="#0d1117", bbox_inches="tight", dpi=130)
    finally:
        plt.close(fig)

    audit_payload: Dict[str, Any] = {
        "timestamp_bkk": now_bkk.isoformat(),
        "symbol": symbol,
        "profile": prof["name"],
        "event_tag": safe_tag,
        "image_path": str(img_path.resolve()),
        "current_price": curr_px,
        "spread": setup_data.get("spread"),
        "main_atr": curr_atr,
        "ai_note": ai_note,
        "planned_trade": planned_trade,
        "nearest_demand": setup_data.get("nearest_demand"),
        "nearest_supply": setup_data.get("nearest_supply"),
    }
    if extra_audit:
        audit_payload.update(extra_audit)

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(audit_payload, f, indent=2, ensure_ascii=False)

    return {
        "image_path": str(img_path.resolve()),
        "audit_json_path": str(json_path.resolve()),
    }


def build_btc_ai_context(
    profile: str = "m15_sniper",
    include_chart: bool = False,
    event_tag: str = "CONTEXT",
    planned_trade: Optional[Dict[str, Any]] = None,
    note: str = "",
    adapter: Optional[MT5DataAdapter] = None,
    client: Optional[MT5Client] = None,
    setup_override: Optional[Dict[str, Any]] = None,
    bars_override: Optional[Dict[str, List[Bar]]] = None,
    base_screenshots_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    prof = get_btc_profile(profile)
    adp = adapter or MT5DataAdapter()
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected and bars_override is None and setup_override is None:
        cli.connect()

    setup = (
        setup_override
        if setup_override is not None
        else scan_btc_setup(profile=prof["name"], adapter=adp, client=cli, bars_override=bars_override)
    )
    if "error" in setup:
        return setup

    symbol = setup.get("mt5_symbol") or setup.get("symbol") or "BTCUSDm"
    curr_price = float(setup.get("current_price") or 0.0)
    curr_atr = float(setup.get("current_atr") or prof["default_atr"])
    spread = float(setup.get("spread") or 6.40)
    live_bar_range = float(setup.get("live_bar_range") or 0.0)

    bars_htf = setup.get("bars_htf") or []
    bars_main = setup.get("bars_main") or []
    bars_sub = setup.get("bars_sub") or []

    min_sl, max_sl = compute_btc_sl_bounds(curr_atr, spread)
    window_bars = bars_main[-32:] if len(bars_main) >= 4 else bars_sub[-40:]
    day_high = round(max((b.high for b in window_bars), default=curr_price), 2)
    day_low = round(min((b.low for b in window_bars), default=curr_price), 2)

    demands = setup.get("demand_zones", [])
    supplies = setup.get("supply_zones", [])
    nearest_demand = setup.get("nearest_demand")
    nearest_supply = setup.get("nearest_supply")
    sub_zone_map = extract_fresh_sub_zones(bars_sub, curr_price, curr_atr, sub_label=prof["sub_label"])

    above_supplies = [s for s in supplies if float(s["zone_low"]) > curr_price]
    below_demands = [d for d in demands if float(d["zone_high"]) < curr_price]
    upside_headroom = round((float(above_supplies[0]["zone_low"]) - curr_price), 2) if above_supplies else 99999.0
    floor_candidates = ([float(below_demands[0]["zone_high"])] if below_demands else []) + (
        [day_low] if day_low < curr_price else []
    )
    downside_floor = max(floor_candidates, default=0.0)
    downside_headroom = round(curr_price - downside_floor, 2) if downside_floor > 0 else 99999.0

    in_news, news_msg = is_news_blackout()
    spread_ok, spread_msg = is_spread_acceptable(spread, max_allowed_spread=MAX_BTC_SPREAD_USD)
    vol_spike, vol_msg = is_volatility_spike(live_bar_range, curr_atr, spike_multiplier=1.8)

    login = cli.account_info.get("login") if cli.account_info else settings.mt5_demo_login
    is_cent_blocked = (settings.mt5_cent_login > 0 and login == settings.mt5_cent_login)

    open_positions = [
        p for p in (cli.get_open_positions() or [])
        if "BTC" in str(p.get("symbol", "")).upper()
    ]
    for p in open_positions:
        op = float(p.get("open_price") or 0.0)
        sl = float(p.get("sl") or 0.0)
        cp = float(p.get("current_price") or curr_price)
        init_risk = abs(op - sl) if sl > 0 else 0.0
        gain = (cp - op) if str(p.get("direction", "")).upper() == "BUY" else (op - cp)
        p["floating_r_multiple"] = round(gain / init_risk, 2) if init_risk > 1.0 else None

    pending_orders = [
        o for o in (cli.get_pending_orders() or [])
        if "BTC" in str(o.get("symbol", "")).upper()
    ]

    chart_artifacts = None
    if include_chart:
        chart_artifacts = render_btc_ai_chart(
            symbol=symbol,
            bars_main=bars_main,
            bars_sub=bars_sub,
            setup_data=setup,
            profile=prof["name"],
            event_tag=event_tag,
            planned_trade=planned_trade,
            ai_note=note,
            base_screenshots_dir=base_screenshots_dir,
        )

    return {
        "mode": "BTC_AI_TRADER_RAW_CONTEXT",
        "bkk_time": datetime.now(TZ_BANGKOK).strftime("%Y-%m-%d %H:%M:%S"),
        "symbol": symbol,
        "profile": prof["name"],
        "recommended_session": prof["recommended_session"],
        "market_snapshot": {
            "current_price": curr_price,
            "spread_usd": spread,
            f"atr_{prof['main_label']}": curr_atr,
            "main_atr": curr_atr,
            f"live_{prof['sub_label']}_bar_range": live_bar_range,
            "intraday_high": day_high,
            "intraday_low": day_low,
            "upside_headroom_usd": upside_headroom,
            "upside_headroom_x_atr": round(upside_headroom / curr_atr, 2) if upside_headroom < 90000 and curr_atr > 0 else 99.0,
            "downside_headroom_usd": downside_headroom,
            "downside_headroom_x_atr": round(downside_headroom / curr_atr, 2) if downside_headroom < 90000 and curr_atr > 0 else 99.0,
        },
        "safety_guards": {
            "can_open_new_trade": (not is_cent_blocked) and (not in_news) and spread_ok and (len(open_positions) == 0),
            "cent_account_blocked": is_cent_blocked,
            "news_blackout": {"active": in_news, "detail": news_msg},
            "rollover_blackout": {"active": False, "detail": "BTC/USD trades 24/7 (No Rollover Blackout)"},
            "spread_guard": {"ok": spread_ok, "detail": spread_msg, "max_allowed": MAX_BTC_SPREAD_USD},
            "volatility_spike": {"active": vol_spike, "detail": vol_msg},
            "hard_rules": {
                "demo_only_account": settings.mt5_demo_login,
                "locked_volume_lot": settings.btc_demo_lot,
                "min_sl_distance_usd": min_sl,
                "max_sl_distance_usd": max_sl,
                "sl_atr_band": f"{MIN_BTC_SL_ATR_MULT:.2f}x - {MAX_BTC_SL_ATR_MULT:.2f}x ATR",
                "min_rr_ratio": MIN_BTC_RR_RATIO,
                "auto_breakeven_r": prof["be_trigger_r"],
                "max_open_positions": 1,
                "visual_chart_rule": "Use chart image ONLY to check Sideway/Chop structure; NEVER estimate prices from image — use JSON numbers 100%.",
            },
        },
        "session_and_trend": {
            "session": setup.get("session_info", {}),
            "trend_indicators": setup.get("trend_indicators", {}),
        },
        "structure_map": {
            "nearest_demand": nearest_demand,
            "nearest_supply": nearest_supply,
            "nearest_sub_demand": sub_zone_map["nearest_sub_demand"],
            "nearest_sub_supply": sub_zone_map["nearest_sub_supply"],
            "active_demand_zones": demands[:4],
            "active_supply_zones": supplies[:4],
            "sub_demand_zones": sub_zone_map["sub_demand_zones"],
            "sub_supply_zones": sub_zone_map["sub_supply_zones"],
            "fibo_buy_discount": setup.get("fibo_buy"),
            "fibo_sell_premium": setup.get("fibo_sell"),
            "fibo_major": setup.get("major_fibo"),
            "approach_momentum": evaluate_btc_approach_momentum(bars_sub, curr_atr),
            "limit_entry_candidates": build_btc_limit_entry_candidates(
                curr_price=curr_price,
                curr_atr=curr_atr,
                spread=spread,
                nearest_demand=nearest_demand,
                nearest_supply=nearest_supply,
                fibo_buy=setup.get("fibo_buy"),
                fibo_sell=setup.get("fibo_sell"),
                bars_sub=bars_sub,
                nearest_sub_demand=sub_zone_map["nearest_sub_demand"],
                nearest_sub_supply=sub_zone_map["nearest_sub_supply"],
                trend_indicators=setup.get("trend_indicators"),
                strict_htf_trend=prof["strict_htf_trend"],
                htf_label=prof["htf_label"],
            ),
        },
        "raw_candles": {
            f"{prof['htf_label']}_last_8": summarize_btc_candles(bars_htf, curr_atr * 2.0, limit=8),
            f"{prof['main_label']}_last_15": summarize_btc_candles(bars_main, curr_atr, limit=15),
            f"{prof['sub_label']}_last_18": summarize_btc_candles(bars_sub, curr_atr * 0.6, limit=18),
        },
        "portfolio_state": {
            "account": cli.account_info or {"login": login},
            "open_btc_positions": open_positions,
            "pending_btc_orders": pending_orders,
            "recent_5_closed_btc_trades": _get_recent_closed_btc_trades(limit=5),
        },
        "chart_artifacts": chart_artifacts,
    }
