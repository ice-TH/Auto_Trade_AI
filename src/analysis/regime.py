"""
Phase 3 — Quantitative Market Regime Filter (Advisory Mode).
Computes strictly from CLOSED bars (is_confirmed = True, zero Look-ahead Bias):
- ADX(14) on M15 and H1
- Choppiness Index(14) on M15
- EMA(15) slope on M15 expressed in xATR per 5 closed bars
- Current ATR(14) percentile vs last 100 closed M15 bars
- regime_label: TREND / RANGE_CHOP / TRANSITION (using configurable initial unvalidated defaults)
"""

from typing import Any, Dict, List, Optional, Sequence

from config.settings import settings
from src.analysis.regime_math import (
    _bar_field,
    calc_adx,
    calc_choppiness,
    classify_regime_label,
)
from src.analysis.zones import build_sr_zones


def _extract_confirmed_bars(bars: Sequence[Any]) -> List[Any]:
    """
    Keep ONLY closed/confirmed bars (is_confirmed=True).
    If a bar object/dict has no `is_confirmed` attribute/key, include it as closed
    (for compatibility with historical bar lists where only closed bars are passed).
    """
    if bars is None:
        return []
    out: List[Any] = []
    for b in bars:
        if isinstance(b, dict):
            if "is_confirmed" in b and not bool(b["is_confirmed"]):
                continue
        elif hasattr(b, "is_confirmed"):
            if not bool(getattr(b, "is_confirmed")):
                continue
        out.append(b)
    return out


def _calc_ema_series(closes: Sequence[float], period: int = 15) -> List[float]:
    if len(closes) < period:
        return []
    k = 2.0 / (period + 1)
    ema = sum(float(c) for c in closes[:period]) / period
    series = [ema]
    for c in closes[period:]:
        ema = float(c) * k + ema * (1.0 - k)
        series.append(ema)
    return series


def _calc_atr_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> List[float]:
    """Wilder's ATR(period) series."""
    n = len(closes)
    if n < period + 1 or len(highs) != n or len(lows) != n:
        return []
    trs: List[float] = []
    for i in range(1, n):
        h, l, pc = float(highs[i]), float(lows[i]), float(closes[i - 1])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return []
    atr = sum(trs[:period]) / period
    series = [atr]
    for tr in trs[period:]:
        atr = ((atr * (period - 1)) + tr) / period
        series.append(atr)
    return series


def calc_ema_slope_x_atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    ema_period: int = 15,
    atr_period: int = 14,
    lookback_bars: int = 5,
) -> Optional[float]:
    """
    EMA(15) slope over `lookback_bars` (default 5 bars) normalized by current ATR(14):
        (EMA15[-1] - EMA15[-1 - lookback_bars]) / ATR14[-1]
    """
    ema_s = _calc_ema_series(closes, period=ema_period)
    atr_s = _calc_atr_series(highs, lows, closes, period=atr_period)
    if len(ema_s) < lookback_bars + 1 or not atr_s:
        return None
    curr_atr = atr_s[-1]
    if curr_atr <= 0.0:
        return None
    slope = (ema_s[-1] - ema_s[-1 - lookback_bars]) / curr_atr
    return round(slope, 3)


def calc_atr_percentile(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    atr_period: int = 14,
    window: int = 100,
) -> Optional[float]:
    """
    Percentile rank (0.0 to 100.0) of the latest ATR(14) against the most recent
    `window` (up to 100) closed M15 ATR values.
    """
    atr_s = _calc_atr_series(highs, lows, closes, period=atr_period)
    if len(atr_s) < 2:
        return None
    recent = atr_s[-window:]
    curr = recent[-1]
    le_count = sum(1 for v in recent if v <= curr)
    pct = (le_count / len(recent)) * 100.0
    return round(pct, 1)


def detect_sideway_range(
    m15_closed: Sequence[Any],
    *,
    n_fractal: int = 3,
    atr_multiplier: float = 0.5,
    min_width_atr: float = 1.0,
    max_width_atr: float = 6.0,
    lookback_containment: int = 12,
    min_inside_ratio: float = 0.75,
) -> Optional[Dict[str, Any]]:
    """
    Detect a structural Sideway Range Box on closed M15 bars using Fractal Support & Resistance
    (`build_sr_zones` from src.analysis.zones). Guarantees zero Look-ahead Bias because
    both Fractal swings and S/R touches are evaluated strictly on closed bars.
    """
    if len(m15_closed) < max(30, 2 * n_fractal + 15):
        return None
    sample = m15_closed[0]
    if not (hasattr(sample, "symbol") and hasattr(sample, "open_time") and hasattr(sample, "timeframe")):
        return None

    bars_list = list(m15_closed)
    zones = build_sr_zones(sample.symbol, bars_list, n_fractal=n_fractal, atr_multiplier=atr_multiplier)
    if not zones:
        return None

    h15 = [float(b.high) for b in bars_list]
    l15 = [float(b.low) for b in bars_list]
    c15 = [float(b.close) for b in bars_list]
    atr_s = _calc_atr_series(h15, l15, c15, period=14)
    atr = atr_s[-1] if atr_s and atr_s[-1] > 0 else 0.0
    if atr <= 0.0:
        return None

    curr_close = c15[-1]
    sups = [z for z in zones if z.is_active and not z.is_broken and z.zone_type == "SUPPORT" and z.price_low <= curr_close]
    ress = [z for z in zones if z.is_active and not z.is_broken and z.zone_type == "RESISTANCE" and z.price_high >= curr_close]
    if not sups or not ress:
        return None

    sup = max(sups, key=lambda z: z.price_mid)
    res = min(ress, key=lambda z: z.price_mid)
    r_low = float(sup.price_low)
    r_high = float(res.price_high)
    width = r_high - r_low
    if width < min_width_atr * atr or width > max_width_atr * atr:
        return None

    recent = bars_list[-lookback_containment:]
    inside_cnt = sum(1 for b in recent if r_low <= float(b.close) <= r_high)
    inside_ratio = inside_cnt / float(len(recent))
    if inside_ratio < min_inside_ratio:
        return None

    # Require two-sided oscillation inside the box over the last 16 closed bars
    osc_bars = bars_list[-16:]
    upper_band = r_high - 0.35 * width
    lower_band = r_low + 0.35 * width
    hit_up = any(float(b.high) >= upper_band for b in osc_bars)
    hit_dn = any(float(b.low) <= lower_band for b in osc_bars)
    if not (hit_up and hit_dn):
        return None

    pos_pct = round(max(0.0, min(100.0, ((curr_close - r_low) / width) * 100.0)), 1)
    if pos_pct <= 25.0:
        pos_zone = "LOWER_EDGE"
    elif pos_pct >= 75.0:
        pos_zone = "UPPER_EDGE"
    else:
        pos_zone = "MIDDLE"

    # Anchor start_time to where the current consolidation inside [r_low, r_high] actually began
    start_bar_idx = len(bars_list) - 1
    out_streak = 0
    for j in range(len(bars_list) - 1, -1, -1):
        c_val = float(bars_list[j].close)
        if r_low - 0.35 * atr <= c_val <= r_high + 0.35 * atr:
            start_bar_idx = j
            out_streak = 0
        else:
            out_streak += 1
            if out_streak >= 2:
                break
    start_dt = bars_list[start_bar_idx].open_time

    return {
        "source": "FRACTAL_SR",
        "range_low": round(r_low, 2),
        "range_high": round(r_high, 2),
        "width_usd": round(width, 2),
        "width_x_atr": round(width / atr, 2),
        "position_pct": pos_pct,
        "position_zone": pos_zone,
        "inside_ratio": round(inside_ratio, 2),
        "sup_touches": int(sup.touch_count),
        "res_touches": int(res.touch_count),
        "start_time": start_dt.isoformat() if start_dt else None,
    }


def _describe_regime(label: Optional[str], adx_m15: Optional[float], chop_m15: Optional[float], slope: Optional[float]) -> str:
    if label == "TREND":
        dir_hint = ""
        if slope is not None:
            dir_hint = " (ขาขึ้น)" if slope > 0.15 else (" (ขาลง)" if slope < -0.15 else "")
        return f"TREND{dir_hint}: ตลาดมีทิศทางชัดเจน (ADX_M15={adx_m15}, CHOP={chop_m15}) — ตามเทรนด์ได้"
    if label == "RANGE_CHOP":
        return f"RANGE_CHOP: ตลาดไซด์เวย์/ผันผวนไร้ทิศทาง (ADX_M15={adx_m15}, CHOP={chop_m15}) — ระวัง false break / เลือกรอขอบโซนชัด"
    if label == "TRANSITION":
        return f"TRANSITION: ตลาดกำลังเปลี่ยนถ่ายสภาวะ (ADX_M15={adx_m15}, CHOP={chop_m15}) — ใช้ดุลยพินิจร่วมกับโครงสร้าง M15/H1"
    return "INSUFFICIENT_DATA: แท่งเทียนปิดแล้วไม่เพียงพอสำหรับคำนวณ Regime"


def evaluate_gold_regime(
    bars_m15: Sequence[Any],
    bars_h1: Sequence[Any],
    *,
    period: int = 14,
    trend_adx_min: Optional[float] = None,
    trend_chop_max: Optional[float] = None,
    chop_adx_max: Optional[float] = None,
    chop_index_min: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Evaluate quantitative market regime strictly from CLOSED M15 and H1 bars.
    """
    m15_closed = _extract_confirmed_bars(bars_m15)
    h1_closed = _extract_confirmed_bars(bars_h1)

    adx_m15: Optional[float] = None
    chop_m15: Optional[float] = None
    ema15_slope_x_atr: Optional[float] = None
    atr_percentile_100: Optional[float] = None

    if m15_closed:
        h15 = [_bar_field(b, "high") for b in m15_closed]
        l15 = [_bar_field(b, "low") for b in m15_closed]
        c15 = [_bar_field(b, "close") for b in m15_closed]
        adx_m15 = calc_adx(h15, l15, c15, period=period)
        chop_m15 = calc_choppiness(h15, l15, c15, period=period)
        ema15_slope_x_atr = calc_ema_slope_x_atr(h15, l15, c15, ema_period=15, atr_period=period, lookback_bars=5)
        atr_percentile_100 = calc_atr_percentile(h15, l15, c15, atr_period=period, window=100)

    adx_h1: Optional[float] = None
    if h1_closed:
        hh1 = [_bar_field(b, "high") for b in h1_closed]
        lh1 = [_bar_field(b, "low") for b in h1_closed]
        ch1 = [_bar_field(b, "close") for b in h1_closed]
        adx_h1 = calc_adx(hh1, lh1, ch1, period=period)

    t_adx = settings.regime_trend_adx_min if trend_adx_min is None else trend_adx_min
    t_chop = settings.regime_trend_chop_max if trend_chop_max is None else trend_chop_max
    c_adx = settings.regime_chop_adx_max if chop_adx_max is None else chop_adx_max
    c_chop = settings.regime_chop_index_min if chop_index_min is None else chop_index_min

    label = classify_regime_label(
        adx_m15,
        chop_m15,
        trend_adx_min=t_adx,
        trend_chop_max=t_chop,
        chop_adx_max=c_adx,
        chop_index_min=c_chop,
    )

    sideway_range = detect_sideway_range(m15_closed) if m15_closed else None
    # Structural confirmation: if price is trapped inside a confirmed Fractal S/R box
    # and CHOP >= 52 (not trending), promote TRANSITION -> RANGE_CHOP for sharper Sideway detection.
    if label == "TRANSITION" and sideway_range is not None and chop_m15 is not None and chop_m15 >= 52.0:
        label = "RANGE_CHOP"

    return {
        "regime_label": label,
        "adx_m15": adx_m15,
        "adx_h1": adx_h1,
        "chop_m15": chop_m15,
        "ema15_slope_x_atr": ema15_slope_x_atr,
        "atr_percentile_100": atr_percentile_100,
        "sideway_range": sideway_range if label == "RANGE_CHOP" else None,
        "enforcement": settings.regime_enforcement,
        "thresholds_validated": False,
        "thresholds_note": "Initial unvalidated defaults — advisory only while regime_enforcement='off'",
        "closed_bars_used": {"m15": len(m15_closed), "h1": len(h1_closed)},
        "description": _describe_regime(label, adx_m15, chop_m15, ema15_slope_x_atr),
    }
