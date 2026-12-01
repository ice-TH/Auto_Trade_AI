"""
Phase 1.5 — Export trade_history table to CSV for external analysis (Excel / pandas).
"""

import argparse
import csv
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import BASE_DIR, settings
from src.storage.database import migrate_trade_history_schema

PREFERRED_COLUMNS: List[str] = [
    "ticket",
    "order_id",
    "account_login",
    "symbol",
    "direction",
    "strategy_version",
    "entry_tier",
    "entry_pattern",
    "session",
    "open_time",
    "close_time",
    "volume",
    "lot",
    "entry_price",
    "close_price",
    "sl_price",
    "tp_price",
    "sl_usd",
    "tp_usd",
    "planned_rr",
    "risk_pct",
    "risk_usd",
    "profit_usd",
    "profit_thb",
    "r_multiple",
    "mfe_r",
    "mae_r",
    "post_exit_mfe_r",
    "be_triggered",
    "outcome",
    "exit_reason",
    "regime_adx_m15",
    "regime_adx_h1",
    "regime_chop_m15",
    "regime_label",
    "ai_entry_reason",
    "root_cause",
    "lesson_learned",
    "case_file",
    "payload_json",
]


def _default_db_path() -> Path:
    url = settings.database_url
    if url.startswith("sqlite:///"):
        return Path(url.replace("sqlite:///", "", 1))
    return BASE_DIR / "data_store" / "autotrade.db"


def export_trade_history_csv(
    db_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    *,
    symbol_filter: Optional[str] = None,
    account_filter: Optional[str] = None,
) -> dict:
    src_db = Path(db_path) if db_path else _default_db_path()
    if output_path is None:
        exports_dir = BASE_DIR / "data_store" / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_file = exports_dir / f"trade_history_{ts}.csv"
    else:
        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(src_db))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        col_rows = cur.execute("PRAGMA table_info(trade_history)").fetchall()
        existing_cols = [r[1] for r in col_rows]
        ordered_cols = [c for c in PREFERRED_COLUMNS if c in existing_cols] + [
            c for c in existing_cols if c not in PREFERRED_COLUMNS
        ]

        clauses = []
        params = []
        if symbol_filter:
            clauses.append("UPPER(symbol) LIKE ?")
            params.append(f"%{symbol_filter.upper()}%")
        if account_filter:
            clauses.append("account_login = ?")
            params.append(str(account_filter))

        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT {', '.join(ordered_cols)} FROM trade_history{where_sql} ORDER BY close_time ASC, ticket ASC"
        rows = cur.execute(sql, params).fetchall()

        with out_file.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(ordered_cols)
            for row in rows:
                writer.writerow([row[c] for c in ordered_cols])

        return {
            "status": "SUCCESS",
            "db_path": str(src_db),
            "output_path": str(out_file),
            "row_count": len(rows),
            "column_count": len(ordered_cols),
            "columns": ordered_cols,
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Export trade_history table to CSV.")
    parser.add_argument("--db", type=str, default="", help="Path to SQLite DB (default: data_store/autotrade.db)")
    parser.add_argument("--output", "-o", type=str, default="", help="Output CSV file path")
    parser.add_argument("--symbol", type=str, default="", help="Filter by symbol substring (e.g. XAU)")
    parser.add_argument("--account", type=str, default="", help="Filter by account_login")
    args = parser.parse_args()

    if not args.db:
        migrate_trade_history_schema()

    res = export_trade_history_csv(
        db_path=Path(args.db) if args.db else None,
        output_path=Path(args.output) if args.output else None,
        symbol_filter=args.symbol or None,
        account_filter=args.account or None,
    )
    print(f"Exported {res['row_count']} rows ({res['column_count']} columns) -> {res['output_path']}")


if __name__ == "__main__":
    main()
