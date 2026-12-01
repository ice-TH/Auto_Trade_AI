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

AUDIT_PATH = Path(__file__).resolve().parents[2] / "data_store" / "order_audit.jsonl"

# (start UTC, version, note). Add a new row whenever trading behaviour changes,
# then bump nothing else: STRATEGY_VERSION and the order comment follow automatically.
# v1 spans earlier, undated tuning (compact M5 zones, SELL TP spread/swing front-run, etc.).
CHANGELOG = [
    (datetime(2000, 1, 1, tzinfo=timezone.utc), "v1", "baseline (earlier undated tuning)"),
    (datetime(2026, 12, 1, 3, 6, tzinfo=timezone.utc), "v2", "Cent lot 0.06 -> 0.12"),
    (datetime(2026, 12, 1, 5, 39, tzinfo=timezone.utc), "v3", "AI M5 zone limit entry 70% -> 50% (zone mid)"),
    (datetime(2026, 12, 1, 5, 51, tzinfo=timezone.utc), "v4", "AI hint min SL aligned to $2.00; rule path TP cap 2.5R + wick SL buffer"),
]
STRATEGY_VERSION = CHANGELOG[-1][1]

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
    """'AI Trader LMT v3' style label; version taken from the comment tag, else inferred (marked *)."""
    text = (comment or "").strip()
    low = text.lower()
    source = next((label for key, label in _SOURCES if key in low), "Manual/Unknown")
    if "aitrader" in low:
        source += " LMT" if "lmt" in low else (" MKT" if "mkt" in low else "")
    m = re.search(r"\bv(\d+)\b", text)
    if m:
        return f"{source} v{m.group(1)}"
    if entry_time is not None:
        return f"{source} {version_for(entry_time)}*"
    return source


def record_order(ticket: Any, source: str, kind: str, direction: str, entry: float,
                 sl: float, tp: float, rr: float, reason: str = "") -> None:
    if not ticket:
        return
    rec = {
        "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ticket": int(ticket),
        "source": source,
        "kind": kind,
        "direction": direction,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "rr": rr,
        "version": STRATEGY_VERSION,
        "reason": (reason or "")[:300],
    }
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
