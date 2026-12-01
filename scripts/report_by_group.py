"""
Phase 1.5 — Grouped Trade Performance Report from trade_history.
Summarizes: trades, win_rate, avg_r, profit_factor (PF), expectancy (R & USD), total_pnl_usd
grouped by: strategy_version, entry_tier, entry_pattern, session, regime_label, direction.
Buckets cleanly by (account_login, symbol) so XAUUSDc / XAUUSDm / BTCUSDm are never mixed silently.
"""

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import BASE_DIR, settings
from src.storage.database import migrate_trade_history_schema

GROUP_DIMENSIONS: Sequence[str] = (
    "strategy_version",
    "entry_tier",
    "entry_pattern",
    "session",
    "regime_label",
    "direction",
)


def _default_db_path() -> Path:
    url = settings.database_url
    if url.startswith("sqlite:///"):
        return Path(url.replace("sqlite:///", "", 1))
    return BASE_DIR / "data_store" / "autotrade.db"


def compute_group_metrics(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compute standardized performance metrics for a list of trade_history row dicts.
    """
    n = len(rows)
    if n == 0:
        return {
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "breakevens": 0,
            "win_rate_pct": 0.0,
            "avg_r": None,
            "r_sample_count": 0,
            "profit_factor": None,
            "expectancy_r": None,
            "expectancy_usd": 0.0,
            "total_pnl_usd": 0.0,
        }

    wins = sum(1 for r in rows if str(r.get("outcome") or "").upper() in ("WIN", "W"))
    losses = sum(1 for r in rows if str(r.get("outcome") or "").upper() in ("LOSS", "L"))
    bes = sum(1 for r in rows if str(r.get("outcome") or "").upper() in ("BREAKEVEN", "BE"))

    pnls = [float(r.get("profit_usd") or 0.0) for r in rows]
    total_pnl = round(sum(pnls), 2)
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    if gross_loss > 0:
        pf: Optional[float] = round(gross_profit / gross_loss, 2)
    elif gross_profit > 0:
        pf = float("inf")
    else:
        pf = 0.0

    win_rate_pct = round((wins / n) * 100.0, 1)
    expectancy_usd = round(total_pnl / n, 3)

    r_vals = [float(r["r_multiple"]) for r in rows if r.get("r_multiple") is not None]
    if r_vals:
        avg_r: Optional[float] = round(sum(r_vals) / len(r_vals), 3)
        expectancy_r: Optional[float] = avg_r
    else:
        avg_r = None
        expectancy_r = None

    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "breakevens": bes,
        "win_rate_pct": win_rate_pct,
        "avg_r": avg_r,
        "r_sample_count": len(r_vals),
        "profit_factor": pf,
        "expectancy_r": expectancy_r,
        "expectancy_usd": expectancy_usd,
        "total_pnl_usd": total_pnl,
    }


def build_grouped_report(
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
        sql = f"SELECT * FROM trade_history{where_sql} ORDER BY close_time ASC, ticket ASC"
        all_rows = [dict(r) for r in cur.execute(sql, params).fetchall()]
    finally:
        conn.close()

    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in all_rows:
        acct = str(row.get("account_login") or "UNKNOWN")
        sym = str(row.get("symbol") or "UNKNOWN")
        buckets[f"{acct} | {sym}"].append(row)

    report_buckets: Dict[str, Any] = {}
    for bucket_key, b_rows in sorted(buckets.items()):
        dim_tables: Dict[str, Dict[str, Any]] = {}
        for dim in GROUP_DIMENSIONS:
            grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for r in b_rows:
                val = r.get(dim)
                label = str(val).strip() if (val is not None and str(val).strip() != "") else "(NULL)"
                grouped[label].append(r)
            dim_tables[dim] = {
                k: compute_group_metrics(v)
                for k, v in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            }
        report_buckets[bucket_key] = {
            "overall": compute_group_metrics(b_rows),
            "by_dimension": dim_tables,
        }

    return {
        "db_path": str(src_db),
        "total_trades": len(all_rows),
        "buckets": report_buckets,
    }


def _fmt_num(val: Optional[float], suffix: str = "") -> str:
    if val is None:
        return "N/A"
    if val == float("inf"):
        return "INF"
    return f"{val:.2f}{suffix}"


def format_report_text(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"=== Trade Performance Report ({report['total_trades']} total trades) ===")
    if not report["buckets"]:
        lines.append("No trades matched the selected filters.")
        return "\n".join(lines)

    for bucket_key, b_data in report["buckets"].items():
        ov = b_data["overall"]
        lines.append("")
        lines.append(f"## Bucket: {bucket_key}")
        lines.append(
            f"   Overall: trades={ov['trades']} (W:{ov['wins']} L:{ov['losses']} BE:{ov['breakevens']}) | "
            f"WR={ov['win_rate_pct']:.1f}% | AvgR={_fmt_num(ov['avg_r'])} (n={ov['r_sample_count']}) | "
            f"PF={_fmt_num(ov['profit_factor'])} | Exp($)={_fmt_num(ov['expectancy_usd'])} | "
            f"TotalPnL=${ov['total_pnl_usd']:.2f}"
        )
        for dim, groups in b_data["by_dimension"].items():
            lines.append(f"\n   [Group by: {dim}]")
            header = f"   {'Value':<26} {'N':>4} {'W/L/BE':>10} {'WR%':>6} {'AvgR':>7} {'PF':>6} {'Exp($)':>8} {'PnL($)':>9}"
            lines.append(header)
            lines.append("   " + "-" * (len(header) - 3))
            for val_label, m in groups.items():
                wlb = f"{m['wins']}/{m['losses']}/{m['breakevens']}"
                lines.append(
                    f"   {val_label[:26]:<26} {m['trades']:>4} {wlb:>10} "
                    f"{m['win_rate_pct']:>5.1f}% {_fmt_num(m['avg_r']):>7} "
                    f"{_fmt_num(m['profit_factor']):>6} {_fmt_num(m['expectancy_usd']):>8} "
                    f"{m['total_pnl_usd']:>9.2f}"
                )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Grouped performance report from trade_history.")
    parser.add_argument("--db", type=str, default="", help="Path to SQLite DB (default: data_store/autotrade.db)")
    parser.add_argument("--symbol", type=str, default="", help="Filter by symbol substring (e.g. XAU)")
    parser.add_argument("--account", type=str, default="", help="Filter by account_login")
    parser.add_argument("--format", choices=["table", "json"], default="table")
    args = parser.parse_args()

    if not args.db:
        migrate_trade_history_schema()

    report = build_grouped_report(
        db_path=Path(args.db) if args.db else None,
        symbol_filter=args.symbol or None,
        account_filter=args.account or None,
    )
    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_report_text(report))


if __name__ == "__main__":
    main()
