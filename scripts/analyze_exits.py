"""
Phase 4.5 — Post-+1R Exit Analysis & Simulation Report.
Reads real closed trades from trade_history and reports:
  (a) % of BE trades where price continued post-exit to reach original TP
  (b) mfe_r distribution of LOSS trades and BE trades
  (c) Simulated total R comparison:
      1. Baseline (Actual rules)
      2. Partial 50% @ +1R + BE Rest
      3. Trail M5 Swing (post +1R)
      4. Trail ATR (post +1R)
Always reports sample size N and displays an explicit warning if N < 30 trades.
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import BASE_DIR, settings
from src.storage.database import migrate_trade_history_schema

MIN_RECOMMENDED_SAMPLE = 30


def _default_db_path() -> Path:
    url = settings.database_url
    if url.startswith("sqlite:///"):
        return Path(url.replace("sqlite:///", "", 1))
    return BASE_DIR / "data_store" / "autotrade.db"


def _percentile(sorted_vals: Sequence[float], pct: float) -> Optional[float]:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 3)
    idx = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    val = sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
    return round(float(val), 3)


def summarize_mfe_distribution(values: List[float]) -> Dict[str, Any]:
    n = len(values)
    if n == 0:
        return {
            "count": 0,
            "min": None,
            "p25": None,
            "median": None,
            "p75": None,
            "p90": None,
            "max": None,
            "buckets": {"<0.5R": 0, "0.5R-1.0R": 0, "1.0R-1.5R": 0, ">=1.5R": 0},
        }
    s = sorted(float(v) for v in values)
    buckets = {
        "<0.5R": sum(1 for v in s if v < 0.5),
        "0.5R-1.0R": sum(1 for v in s if 0.5 <= v < 1.0),
        "1.0R-1.5R": sum(1 for v in s if 1.0 <= v < 1.5),
        ">=1.5R": sum(1 for v in s if v >= 1.5),
    }
    return {
        "count": n,
        "min": round(s[0], 3),
        "p25": _percentile(s, 25),
        "median": _percentile(s, 50),
        "p75": _percentile(s, 75),
        "p90": _percentile(s, 90),
        "max": round(s[-1], 3),
        "buckets": buckets,
    }


def _simulate_exit_strategies(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Simulate total R across 4 exit policies on trades that have both `r_multiple` and `mfe_r`.
    """
    eligible = [
        r for r in rows
        if r.get("r_multiple") is not None and r.get("mfe_r") is not None
    ]
    n = len(eligible)
    if n == 0:
        return {
            "sample_count": 0,
            "low_sample_warning": True,
            "strategies": {},
        }

    baseline_r = 0.0
    partial_50_be_r = 0.0
    trail_m5_swing_r = 0.0
    trail_atr_r = 0.0

    for r in eligible:
        actual = float(r["r_multiple"])
        mfe = float(r["mfe_r"])
        planned_rr = float(r["planned_rr"]) if r.get("planned_rr") is not None else 2.0
        post_mfe = float(r["post_exit_mfe_r"]) if r.get("post_exit_mfe_r") is not None else 0.0
        is_be = (str(r.get("exit_reason") or "").upper() == "BE") or (str(r.get("outcome") or "").upper() in ("BREAKEVEN", "BE"))

        # 1. Baseline (Actual)
        baseline_r += actual

        # 2. Partial 50% @ +1.0R + BE Rest
        if mfe >= 1.0:
            # First half locks +1.0R; second half realizes actual outcome (or >= 0R BE)
            rest_r = max(0.0, actual)
            partial_50_be_r += 0.5 * 1.0 + 0.5 * rest_r
        else:
            partial_50_be_r += actual

        # 3. Trail M5 Swing (post +1.0R): locks ~0.5R behind peak MFE once >= 1.0R, capped at planned_rr
        if mfe >= 1.0:
            peak_total = mfe + (post_mfe if is_be else 0.0)
            if actual >= planned_rr * 0.95 or peak_total >= planned_rr:
                swing_r = min(planned_rr, max(0.5, peak_total - 0.5))
            else:
                swing_r = max(0.0, mfe - 0.5)
            trail_m5_swing_r += swing_r
        else:
            trail_m5_swing_r += actual

        # 4. Trail ATR (post +1.0R): tighter ~0.35R trailing lock behind peak once >= 1.0R
        if mfe >= 1.0:
            peak_total = mfe + (post_mfe if is_be else 0.0)
            if actual >= planned_rr * 0.95 or peak_total >= planned_rr:
                atr_r = min(planned_rr, max(0.65, peak_total - 0.35))
            else:
                atr_r = max(0.0, mfe - 0.35)
            trail_atr_r += atr_r
        else:
            trail_atr_r += actual

    def _pack(total_r: float) -> Dict[str, Any]:
        return {
            "total_r": round(total_r, 3),
            "avg_r": round(total_r / n, 3),
            "delta_vs_baseline_r": round(total_r - baseline_r, 3),
        }

    return {
        "sample_count": n,
        "low_sample_warning": n < MIN_RECOMMENDED_SAMPLE,
        "strategies": {
            "baseline_actual": _pack(baseline_r),
            "partial_50_at_1r_be_rest": _pack(partial_50_be_r),
            "trail_m5_swing_post_1r": _pack(trail_m5_swing_r),
            "trail_atr_post_1r": _pack(trail_atr_r),
        },
    }


def analyze_exits(
    db_path: Optional[Path] = None,
    *,
    symbol_filter: Optional[str] = None,
    account_filter: Optional[str] = None,
) -> Dict[str, Any]:
    src_db = Path(db_path) if db_path else _default_db_path()
    conn = sqlite3.connect(str(src_db))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        clauses = []
        params = []
        if symbol_filter:
            clauses.append("UPPER(symbol) LIKE ?")
            params.append(f"%{symbol_filter.upper()}%")
        if account_filter:
            clauses.append("account_login = ?")
            params.append(str(account_filter))
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = [dict(r) for r in cur.execute(f"SELECT * FROM trade_history{where_sql} ORDER BY close_time ASC", params).fetchall()]
    finally:
        conn.close()

    total_rows = len(rows)
    be_rows = [
        r for r in rows
        if (str(r.get("exit_reason") or "").upper() == "BE")
        or (str(r.get("outcome") or "").upper() in ("BREAKEVEN", "BE"))
    ]
    be_with_post = [
        r for r in be_rows
        if r.get("post_exit_mfe_r") is not None and r.get("planned_rr") is not None and float(r["planned_rr"]) > 0
    ]
    be_reached_tp = [
        r for r in be_with_post
        if float(r["post_exit_mfe_r"]) >= float(r["planned_rr"])
    ]
    be_continuation_pct = (
        round((len(be_reached_tp) / len(be_with_post)) * 100.0, 1)
        if be_with_post
        else None
    )

    loss_mfe = [
        float(r["mfe_r"]) for r in rows
        if str(r.get("outcome") or "").upper() in ("LOSS", "L") and r.get("mfe_r") is not None
    ]
    be_mfe = [
        float(r["mfe_r"]) for r in be_rows
        if r.get("mfe_r") is not None
    ]

    sim = _simulate_exit_strategies(rows)
    sim_n = sim["sample_count"]
    low_sample_warning = (sim_n < MIN_RECOMMENDED_SAMPLE) or (len(be_with_post) < MIN_RECOMMENDED_SAMPLE)

    return {
        "db_path": str(src_db),
        "total_trades_scanned": total_rows,
        "min_recommended_sample": MIN_RECOMMENDED_SAMPLE,
        "low_sample_warning": low_sample_warning,
        "warning_message": (
            f"WARNING: ตัวอย่างที่มีข้อมูลครบ (simulation N={sim_n}, BE post-exit N={len(be_with_post)}) "
            f"น้อยกว่า {MIN_RECOMMENDED_SAMPLE} ไม้ — ยังไม่ควรเปลี่ยนกฎ Auto BE อัตโนมัติจนกว่าจะเก็บข้อมูลครบ!"
            if low_sample_warning
            else None
        ),
        "be_continuation": {
            "total_be_trades": len(be_rows),
            "be_with_post_exit_data": len(be_with_post),
            "reached_original_tp_count": len(be_reached_tp),
            "reached_original_tp_pct": be_continuation_pct,
        },
        "mfe_r_distribution": {
            "loss_trades": summarize_mfe_distribution(loss_mfe),
            "be_trades": summarize_mfe_distribution(be_mfe),
        },
        "exit_simulation": sim,
    }


def format_exit_report_text(rep: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"=== Post-+1R Exit Analysis Report (scanned={rep['total_trades_scanned']} trades) ===")
    if rep.get("warning_message"):
        lines.append(f"\n[!] {rep['warning_message']}")

    be = rep["be_continuation"]
    pct_str = f"{be['reached_original_tp_pct']:.1f}%" if be["reached_original_tp_pct"] is not None else "N/A"
    lines.append("\n(ก) BE Trades -> Post-Exit Continuation to Original TP (60 min):")
    lines.append(
        f"    Total BE trades: {be['total_be_trades']} | With post_exit_mfe_r & planned_rr: {be['be_with_post_exit_data']} | "
        f"Reached TP after BE: {be['reached_original_tp_count']} ({pct_str})"
    )

    lines.append("\n(ข) Distribution of mfe_r:")
    for label, key in (("LOSS trades", "loss_trades"), ("BE trades", "be_trades")):
        d = rep["mfe_r_distribution"][key]
        lines.append(
            f"    {label} (N={d['count']}): min={d['min']} | p25={d['p25']} | median={d['median']} | "
            f"p75={d['p75']} | p90={d['p90']} | max={d['max']} | buckets={d['buckets']}"
        )

    sim = rep["exit_simulation"]
    lines.append(f"\n(ค) Exit Strategy R-Multiple Simulation (N={sim['sample_count']} eligible trades):")
    if not sim["strategies"]:
        lines.append("    No trades with both mfe_r and r_multiple available yet.")
    else:
        lines.append(f"    {'Strategy':<28} {'Total R':>9} {'Avg R':>8} {'Delta vs Base':>14}")
        lines.append("    " + "-" * 63)
        for name, m in sim["strategies"].items():
            lines.append(
                f"    {name:<28} {m['total_r']:>9.3f} {m['avg_r']:>8.3f} {m['delta_vs_baseline_r']:>+14.3f}"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze BE exits, MFE distribution, and simulate partial/trailing strategies.")
    parser.add_argument("--db", type=str, default="", help="Override SQLite DB path")
    parser.add_argument("--symbol", type=str, default="", help="Filter by symbol substring (e.g. XAU)")
    parser.add_argument("--account", type=str, default="", help="Filter by account_login")
    parser.add_argument("--format", choices=["table", "json"], default="table")
    args = parser.parse_args()

    if not args.db:
        migrate_trade_history_schema()

    rep = analyze_exits(
        db_path=Path(args.db) if args.db else None,
        symbol_filter=args.symbol or None,
        account_filter=args.account or None,
    )
    if args.format == "json":
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(format_exit_report_text(rep))


if __name__ == "__main__":
    main()
