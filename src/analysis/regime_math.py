"""
Pure-math Regime Indicators (Wilder ADX, Choppiness Index) with strict No-Look-Ahead filtering.
Shared by Phase 1 historical backfill/telemetry and Phase 3 live Regime Filter.
"""

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple


def _bar_field(bar: Any, key: str) -> float:
    if isinstance(bar, dict):
        return float(bar[key])
    try:
        return float(bar[key])
    except (TypeError, KeyError, IndexError):
        return float(getattr(bar, key))


def _bar_time_unix(bar: Any) -> Optional[float]:
    raw = None
    if isinstance(bar, dict):
        raw = bar.get("time") if "time" in bar else bar.get("timestamp")
    else:
        try:
            raw = bar["time"]
        except (TypeError, KeyError, IndexError):
            raw = getattr(bar, "timestamp", getattr(bar, "time", None))
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return float(raw)


def filter_closed_bars(
    bars: Sequence[Any],
    ref_dt_utc: datetime,
    bar_duration_sec: int,
) -> List[Any]:
    """
    Strictly keep ONLY bars that have completely CLOSED at or before `ref_dt_utc`
    (i.e. bar_open_time + bar_duration_sec <= ref_dt_utc) and, if an `is_confirmed`
    attribute/key exists, require it to be truthy.
    Guarantees zero Look-ahead Bias.
    """
    if bars is None or len(bars) == 0:
        return []
    ref_utc = ref_dt_utc if ref_dt_utc.tzinfo else ref_dt_utc.replace(tzinfo=timezone.utc)
    ref_ts = ref_utc.timestamp()
    out: List[Any] = []
    for b in bars:
        if isinstance(b, dict) and "is_confirmed" in b and not b["is_confirmed"]:
            continue
        if hasattr(b, "is_confirmed") and not getattr(b, "is_confirmed"):
            continue
        open_ts = _bar_time_unix(b)
        if open_ts is None:
            continue
        if open_ts + bar_duration_sec <= ref_ts:
            out.append(b)
    return out


def calc_adx(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> Optional[float]:
    """
    Wilder's ADX(period). Requires at least `2 * period + 1` closed bars for stable DX smoothing.
    """
    n = len(closes)
    if n < 2 * period + 1 or len(highs) != n or len(lows) != n:
        return None

    tr_list: List[float] = []
    plus_dm_list: List[float] = []
    minus_dm_list: List[float] = []

    for i in range(1, n):
        h, l = float(highs[i]), float(lows[i])
        ph, pl, pc = float(highs[i - 1]), float(lows[i - 1]), float(closes[i - 1])
        tr = max(h - l, abs(h - pc), abs(l - pc))
        up_move = h - ph
        down_move = pl - l
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr_list.append(tr)
        plus_dm_list.append(plus_dm)
        minus_dm_list.append(minus_dm)

    # Initial Wilder sums over first `period` intervals
    atr_s = sum(tr_list[:period])
    pdm_s = sum(plus_dm_list[:period])
    mdm_s = sum(minus_dm_list[:period])

    dx_list: List[float] = []

    def _dx(tr_v: float, p_v: float, m_v: float) -> float:
        if tr_v <= 0.0:
            return 0.0
        pdi = 100.0 * (p_v / tr_v)
        mdi = 100.0 * (m_v / tr_v)
        denom = pdi + mdi
        if denom <= 0.0:
            return 0.0
        return 100.0 * abs(pdi - mdi) / denom

    dx_list.append(_dx(atr_s, pdm_s, mdm_s))

    for i in range(period, len(tr_list)):
        atr_s = atr_s - (atr_s / period) + tr_list[i]
        pdm_s = pdm_s - (pdm_s / period) + plus_dm_list[i]
        mdm_s = mdm_s - (mdm_s / period) + minus_dm_list[i]
        dx_list.append(_dx(atr_s, pdm_s, mdm_s))

    if len(dx_list) < period:
        return None

    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return round(adx, 2)


def calc_choppiness(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> Optional[float]:
    """
    Choppiness Index(period) on the most recent `period` intervals.
    Requires at least `period + 1` closed bars.
    CHOP = 100 * log10(sum(TR, period) / (max(high, period) - min(low, period))) / log10(period)
    """
    n = len(closes)
    if n < period + 1 or len(highs) != n or len(lows) != n or period < 2:
        return None

    tr_sum = 0.0
    start_idx = n - period
    for i in range(start_idx, n):
        h, l = float(highs[i]), float(lows[i])
        pc = float(closes[i - 1])
        tr_sum += max(h - l, abs(h - pc), abs(l - pc))

    max_h = max(float(h) for h in highs[start_idx:n])
    min_l = min(float(l) for l in lows[start_idx:n])
    hl_range = max_h - min_l
    if hl_range <= 0.0 or tr_sum <= 0.0:
        return None

    chop = 100.0 * math.log10(tr_sum / hl_range) / math.log10(period)
    chop = max(0.0, min(100.0, chop))
    return round(chop, 2)


def classify_regime_label(
    adx_m15: Optional[float],
    chop_m15: Optional[float],
    *,
    trend_adx_min: float = 25.0,
    trend_chop_max: float = 50.0,
    chop_adx_max: float = 20.0,
    chop_index_min: float = 61.8,
) -> Optional[str]:
    """
    Classify market regime into TREND / RANGE_CHOP / TRANSITION.
    Default thresholds are initial unvalidated defaults (configurable in Phase 3).
    """
    if adx_m15 is None or chop_m15 is None:
        return None
    if adx_m15 >= trend_adx_min and chop_m15 < trend_chop_max:
        return "TREND"
    if chop_m15 > chop_index_min or (adx_m15 < chop_adx_max and chop_m15 >= trend_chop_max):
        return "RANGE_CHOP"
    return "TRANSITION"


def compute_regime_from_bars(
    m15_bars: Sequence[Any],
    h1_bars: Sequence[Any],
    ref_dt_utc: datetime,
    period: int = 14,
) -> Dict[str, Any]:
    """
    Compute regime_adx_m15, regime_adx_h1, regime_chop_m15, regime_label using strictly
    closed bars at or before `ref_dt_utc` (zero Look-ahead Bias).
    """
    closed_m15 = filter_closed_bars(m15_bars, ref_dt_utc, bar_duration_sec=15 * 60)
    closed_h1 = filter_closed_bars(h1_bars, ref_dt_utc, bar_duration_sec=60 * 60)

    adx_m15 = None
    chop_m15 = None
    if len(closed_m15) >= period + 1:
        h15 = [_bar_field(b, "high") for b in closed_m15]
        l15 = [_bar_field(b, "low") for b in closed_m15]
        c15 = [_bar_field(b, "close") for b in closed_m15]
        chop_m15 = calc_choppiness(h15, l15, c15, period=period)
        if len(closed_m15) >= 2 * period + 1:
            adx_m15 = calc_adx(h15, l15, c15, period=period)

    adx_h1 = None
    if len(closed_h1) >= 2 * period + 1:
        hh1 = [_bar_field(b, "high") for b in closed_h1]
        lh1 = [_bar_field(b, "low") for b in closed_h1]
        ch1 = [_bar_field(b, "close") for b in closed_h1]
        adx_h1 = calc_adx(hh1, lh1, ch1, period=period)

    label = classify_regime_label(adx_m15, chop_m15)
    return {
        "regime_adx_m15": adx_m15,
        "regime_adx_h1": adx_h1,
        "regime_chop_m15": chop_m15,
        "regime_label": label,
    }
