"""
Order provenance: strategy version history + local audit log of every order we place.

MT5 history does not keep entry SL/TP for filled limit orders and the broker rewrites the
closing comment (e.g. "[sl 3626.75]"), so we record what we sent at placement time and
tag the order comment with the strategy version so the journal can tell trades apart.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from config.settings import STRATEGY_VERSION, settings

AUDIT_PATH = Path(__file__).resolve().parents[2] / "data_store" / "order_audit.jsonl"

# Historical changelog (start UTC, version, note) used for legacy version provenance.
# Current active STRATEGY_VERSION is sourced from config/settings.py (format: vYYYYMMDD-n).
CHANGELOG = [
    (datetime(2000, 1, 1, tzinfo=timezone.utc), "v1", "baseline (earlier undated tuning)"),
    (datetime(2026, 12, 1, 3, 6, tzinfo=timezone.utc), "v2", "Cent lot 0.06 -> 0.12"),
    (datetime(2026, 12, 1, 5, 39, tzinfo=timezone.utc), "v3", "AI M5 zone limit entry 70% -> 50% (zone mid)"),
    (datetime(2026, 12, 1, 5, 51, tzinfo=timezone.utc), "v4", "AI hint min SL aligned to $2.00; rule path TP cap 2.5R + wick SL buffer"),
]

_SOURCES = (
    ("aitrader", "AI Trader"),
    ("smartbuylimit", "SmartLimit (rule)"),
    ("smartselllimit", "SmartLimit (rule)"),
    ("autogold", "AutoGold (rule)"),
    ("antigravity", "Antigravity AI"),
)


def version_for(when: datetime) -> str:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    ver = CHANGELOG[0][1]
    for start, v, _ in CHANGELOG:
        if when >= start:
            ver = v
    return ver


def classify_setup(comment: str, entry_time: Optional[datetime]) -> str:
    """'AI Trader LMT v20261201-1' style label; version taken from the comment tag, else inferred (marked *)."""
    text = (comment or "").strip()
    low = text.lower()
    source = next((label for key, label in _SOURCES if key in low), "Manual/Unknown")
    if "aitrader" in low:
        source += " LMT" if "lmt" in low else (" MKT" if "mkt" in low else "")
    m = re.search(r"\b(v(?:\d{8}-\d+|\d+))\b", text)
    if m:
        return f"{source} {m.group(1)}"
    if entry_time is not None:
        return f"{source} {version_for(entry_time)}*"
    return source


def infer_entry_pattern(kind: str, reason: str = "") -> str:
    """Infer standardized entry_pattern: zone_limit / micro_limit / m5_sub / market."""
    kind_up = str(kind or "").upper()
    low = str(reason or "").lower()
    if kind_up in ("MKT", "MARKET"):
        return "market"
    if "micro" in low:
        return "micro_limit"
    if "m5_sub" in low or "m5_buy_limit" in low or "m5_sell_limit" in low or "m5 rbr" in low or "m5 dbd" in low or "m5 dbr" in low or "m5 rbd" in low:
        return "m5_sub"
    if kind_up in ("LMT", "LIMIT"):
        return "zone_limit"
    return "market"


def record_order(
    ticket: Any,
    source: str,
    kind: str,
    direction: str,
    entry: float,
    sl: float,
    tp: float,
    rr: float,
    reason: str = "",
    *,
    entry_tier: Optional[str] = None,
    entry_pattern: Optional[str] = None,
    lot: Optional[float] = None,
    sl_usd: Optional[float] = None,
    tp_usd: Optional[float] = None,
    risk_pct: Optional[float] = None,
    risk_usd: Optional[float] = None,
    session: Optional[str] = None,
    regime: Optional[Dict[str, Any]] = None,
) -> None:
    if not ticket:
        return
    rec: Dict[str, Any] = {
        "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ticket": int(ticket),
        "source": source,
        "kind": kind,
        "direction": direction,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "rr": rr,
        "version": settings.strategy_version,
        "reason": (reason or "")[:1000],
    }
    if settings.enable_trade_telemetry:
        rec["entry_tier"] = entry_tier or None
        rec["entry_pattern"] = entry_pattern or infer_entry_pattern(kind, reason)
        if lot is not None:
            rec["lot"] = float(lot)
        if sl_usd is not None:
            rec["sl_usd"] = round(float(sl_usd), 4)
        elif entry and sl:
            rec["sl_usd"] = round(abs(float(entry) - float(sl)), 4)
        if tp_usd is not None:
            rec["tp_usd"] = round(float(tp_usd), 4)
        elif entry and tp:
            rec["tp_usd"] = round(abs(float(tp) - float(entry)), 4)
        if risk_pct is not None:
            rec["risk_pct"] = round(float(risk_pct), 4)
        if risk_usd is not None:
            rec["risk_usd"] = round(float(risk_usd), 4)
        if session:
            rec["session"] = session
        if regime:
            rec["regime"] = regime
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass  # audit must never block trading


def load_audit() -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    try:
        with AUDIT_PATH.open(encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    out[int(r["ticket"])] = r
                except (ValueError, KeyError):
                    continue
    except OSError:
        pass
    return out
