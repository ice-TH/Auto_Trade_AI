"""
Phase 1 Automated Tests — Per-Trade Telemetry, STRATEGY_VERSION, Idempotent Migration,
No-Look-Ahead Backfill, CSV Export, and Grouped Report accuracy vs MT5 history.
"""

import csv
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from config.settings import STRATEGY_VERSION, settings
from src.analysis.regime_math import (
    calc_adx,
    calc_choppiness,
    classify_regime_label,
    compute_regime_from_bars,
    filter_closed_bars,
)
from src.analysis.trade_reviewer import (
    compute_m1_excursions,
    get_session_code,
    normalize_exit_reason,
)
from src.execution.order_registry import classify_setup, infer_entry_pattern
from src.storage.database import TRADE_HISTORY_TELEMETRY_MIGRATIONS, migrate_trade_history_schema
from src.storage.models import Base, TradeHistoryModel
from scripts.backfill_trade_metrics import backfill_trades, map_legacy_version
from scripts.export_journal import export_trade_history_csv
from scripts.report_by_group import build_grouped_report


def _make_legacy_db(db_path: Path) -> None:
    """Create a legacy SQLite DB matching pre-Phase-1 schema with 3 sample trades."""
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE trade_history (
            ticket INTEGER PRIMARY KEY,
            order_id INTEGER,
            account_login VARCHAR(32),
            symbol VARCHAR(16) NOT NULL,
            direction VARCHAR(8) NOT NULL,
            volume FLOAT NOT NULL,
            entry_price FLOAT NOT NULL,
            close_price FLOAT NOT NULL,
            sl_price FLOAT,
            tp_price FLOAT,
            profit_usd FLOAT NOT NULL,
            profit_thb FLOAT NOT NULL,
            outcome VARCHAR(16) NOT NULL,
            exit_reason VARCHAR(64),
            root_cause TEXT,
            lesson_learned TEXT,
            case_file VARCHAR(128),
            close_time DATETIME NOT NULL,
            payload_json TEXT
        )
        """
    )
    cur.execute(
        """
        INSERT INTO trade_history
        (ticket, order_id, account_login, symbol, direction, volume, entry_price, close_price,
         sl_price, tp_price, profit_usd, profit_thb, outcome, exit_reason, close_time)
        VALUES
        (9001, 1001, '434552387', 'XAUUSDm', 'BUY', 0.01, 3600.0, 3610.0, 3595.0, 3610.0, 10.0, 350.0, 'WIN', 'TP_HIT', '2026-11-25 13:30:00'),
        (9002, 1002, '434552387', 'XAUUSDm', 'SELL', 0.01, 3620.0, 3625.0, NULL, NULL, -5.0, -175.0, 'LOSS', 'SL_HIT', '2026-11-28 09:15:00'),
        (9003, 1003, '434552387', 'XAUUSDm', 'BUY', 0.01, 3610.0, 3610.2, 3605.0, 3620.0, 0.2, 7.0, 'BREAKEVEN', 'SL_HIT', '2026-12-01 06:10:00')
        """
    )
    conn.commit()
    conn.close()


def _make_bars(start_dt: datetime, count: int, step_sec: int, base_px: float = 3600.0, trend: float = 0.5):
    bars = []
    px = base_px
    for i in range(count):
        t = start_dt + timedelta(seconds=i * step_sec)
        o = px
        c = px + trend
        h = max(o, c) + 0.8
        l = min(o, c) - 0.6
        bars.append({"time": t.timestamp(), "open": o, "high": h, "low": l, "close": c, "is_confirmed": True})
        px = c
    return bars


def test_strategy_version_format_and_comment_length():
    assert re.match(r"^v\d{8}-\d+$", STRATEGY_VERSION), f"Invalid STRATEGY_VERSION format: {STRATEGY_VERSION}"
    assert settings.strategy_version == STRATEGY_VERSION

    comment_mkt = f"AITrader MKT {STRATEGY_VERSION}"
    comment_lmt = f"AITrader LMT {STRATEGY_VERSION}"
    assert len(comment_mkt) <= 31
    assert len(comment_lmt) <= 31

    assert classify_setup(comment_lmt, None) == f"AI Trader LMT {STRATEGY_VERSION}"
    assert classify_setup("AITrader LMT [2.0R] v4", None) == "AI Trader LMT v4"
    assert infer_entry_pattern("MKT", "confirmed breakout") == "market"
    assert infer_entry_pattern("LMT", "micro_buy_limit inside demand") == "micro_limit"
    assert infer_entry_pattern("LMT", "m5_buy_limit_zone FRESH RBR") == "m5_sub"
    assert infer_entry_pattern("LMT", "Demand 15m Golden Zone") == "zone_limit"


def test_migration_is_idempotent_and_stamps_legacy_unknown(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    _make_legacy_db(db_path)
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})

    added_first = migrate_trade_history_schema(eng)
    assert added_first == len(TRADE_HISTORY_TELEMETRY_MIGRATIONS)

    # Running migration a second time must not fail and must add 0 columns
    added_second = migrate_trade_history_schema(eng)
    assert added_second == 0

    with eng.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(trade_history)")).fetchall()}
        for col_name, _ in TRADE_HISTORY_TELEMETRY_MIGRATIONS:
            assert col_name in cols

        rows = conn.execute(text("SELECT ticket, strategy_version, profit_usd FROM trade_history ORDER BY ticket")).fetchall()
        assert len(rows) == 3
        for _, sv, _ in rows:
            assert sv == "legacy_unknown"


def test_no_lookahead_bias_in_regime_computation():
    entry_dt = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    # 40 closed M15 bars ending cleanly at 10:00 (last bar opens 09:45, closes 10:00)
    m15_base = _make_bars(entry_dt - timedelta(minutes=15 * 40), count=40, step_sec=900, base_px=3600.0, trend=0.4)
    # 40 closed H1 bars ending cleanly at 10:00 (last bar opens 09:00, closes 10:00)
    h1_base = _make_bars(entry_dt - timedelta(hours=40), count=40, step_sec=3600, base_px=3580.0, trend=0.8)

    res_clean = compute_regime_from_bars(m15_base, h1_base, entry_dt)
    assert res_clean["regime_adx_m15"] is not None
    assert res_clean["regime_adx_h1"] is not None
    assert res_clean["regime_chop_m15"] is not None
    assert res_clean["regime_label"] in ("TREND", "RANGE_CHOP", "TRANSITION")

    # Append unclosed bar at entry_dt (opens 10:00, closes 10:15) + extreme future spike bars
    future_m15 = list(m15_base) + [
        {"time": entry_dt.timestamp(), "open": 3620.0, "high": 3999.0, "low": 3200.0, "close": 3950.0, "is_confirmed": True},
        {"time": (entry_dt + timedelta(minutes=15)).timestamp(), "open": 3950.0, "high": 4200.0, "low": 3100.0, "close": 3150.0, "is_confirmed": True},
    ]
    future_h1 = list(h1_base) + [
        {"time": entry_dt.timestamp(), "open": 3620.0, "high": 4100.0, "low": 3000.0, "close": 3050.0, "is_confirmed": True},
    ]
    res_with_future = compute_regime_from_bars(future_m15, future_h1, entry_dt)
    assert res_with_future == res_clean, "Look-ahead bias detected: future/unclosed bars changed regime output!"

    # Also verify unconfirmed flag is excluded even if timestamp is earlier
    unconfirmed_bar = dict(m15_base[-1], is_confirmed=False)
    closed_filtered = filter_closed_bars(m15_base[:-1] + [unconfirmed_bar], entry_dt, 900)
    assert len(closed_filtered) == len(m15_base) - 1


def test_backfill_does_not_overwrite_and_never_guesses_missing_sl(tmp_path: Path):
    db_path = tmp_path / "backfill.db"
    _make_legacy_db(db_path)
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    migrate_trade_history_schema(eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)

    # Pre-populate custom values on ticket 9001 to verify backfill does NOT overwrite
    db = SessionCls()
    r9001 = db.query(TradeHistoryModel).filter_by(ticket=9001).first()
    r9001.mfe_r = 2.75
    r9001.ai_entry_reason = "PRE_EXISTING_REASON_DO_NOT_OVERWRITE"
    r9001.strategy_version = "v20261125-custom"
    db.commit()

    def mock_rates(symbol: str, tf: str, dt_from: datetime, dt_to: datetime):
        if tf == "M1":
            # Entry 3600/3620/3610 -> produce deterministic M1 bars
            return [
                {"time": dt_from.timestamp(), "open": 3600.0, "high": 3616.0, "low": 3598.0, "close": 3612.0},
                {"time": (dt_from + timedelta(minutes=1)).timestamp(), "open": 3612.0, "high": 3618.0, "low": 3608.0, "close": 3615.0},
            ]
        if tf == "M15":
            return _make_bars(dt_to - timedelta(minutes=15 * 40), count=40, step_sec=900, base_px=3600.0, trend=0.5)
        if tf == "H1":
            return _make_bars(dt_to - timedelta(hours=40), count=40, step_sec=3600, base_px=3580.0, trend=0.7)
        return []

    deal_lookup = {
        9001: {"open_time": datetime(2026, 11, 25, 13, 0, tzinfo=timezone.utc), "position_id": 1001, "entry_order": 1001, "sl_price": 3595.0, "tp_price": 3610.0, "comment": "[tp 3610]"},
        9002: {"open_time": datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc), "position_id": 1002, "entry_order": 1002, "sl_price": None, "tp_price": None, "comment": "[sl 3625]"},
        9003: {"open_time": datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "position_id": 1003, "entry_order": 1003, "sl_price": 3605.0, "tp_price": 3620.0, "comment": "[sl 3610.2]"},
    }
    audit_map = {
        1001: {"version": "v999", "reason": "SHOULD_NOT_OVERWRITE", "entry_tier": "GOLDEN_ZONE_CONFLUENCE", "kind": "LMT"},
        1003: {"version": "v4", "reason": "Mode 2 micro_buy_limit", "entry_tier": "TREND_PULLBACK_FIBO", "kind": "LMT"},
    }

    res1 = backfill_trades(db, rates_provider=mock_rates, deal_lookup=deal_lookup, audit_map=audit_map)
    assert res1["total_scanned"] == 3
    assert res1["updated_rows"] == 3
    assert res1["sl_missing_no_r_guess"] == 1

    # Check ticket 9001: pre-existing fields preserved!
    r9001 = db.query(TradeHistoryModel).filter_by(ticket=9001).first()
    assert r9001.mfe_r == 2.75
    assert r9001.ai_entry_reason == "PRE_EXISTING_REASON_DO_NOT_OVERWRITE"
    assert r9001.strategy_version == "v20261125-custom"
    assert r9001.exit_reason == "TP"
    assert r9001.session == "LONDON_NY_OVERLAP"
    assert r9001.regime_adx_m15 is not None
    assert json.loads(r9001.payload_json)["legacy_exit_reason"] == "TP_HIT"

    # Check ticket 9002: missing SL -> R fields strictly NULL, raw pts preserved in payload_json
    r9002 = db.query(TradeHistoryModel).filter_by(ticket=9002).first()
    assert r9002.sl_price is None
    assert r9002.mfe_r is None
    assert r9002.mae_r is None
    assert r9002.post_exit_mfe_r is None
    assert r9002.sl_usd is None
    assert r9002.exit_reason == "SL"
    assert r9002.regime_adx_m15 is not None
    p9002 = json.loads(r9002.payload_json)
    assert p9002["mfe_pts"] is not None

    # Check ticket 9003: BE exit_reason, be_triggered=True, MFE/MAE in R computed
    r9003 = db.query(TradeHistoryModel).filter_by(ticket=9003).first()
    assert r9003.exit_reason == "BE"
    assert r9003.be_triggered is True
    assert r9003.entry_pattern == "micro_limit"
    assert r9003.sl_usd == 5.0
    assert r9003.planned_rr == 2.0
    assert r9003.mfe_r == round((3618.0 - 3610.0) / 5.0, 3)

    # Re-run backfill: 0 rows should change (idempotent!)
    res2 = backfill_trades(db, rates_provider=mock_rates, deal_lookup=deal_lookup, audit_map=audit_map)
    assert res2["updated_rows"] == 0
    assert res2["skipped_no_changes"] == 3
    db.close()


def test_report_by_group_matches_mt5_history_and_export_csv(tmp_path: Path):
    db_path = tmp_path / "report_test.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)

    # Simulate exact MT5 closed deals history: 2 WINs (+20, +15), 1 LOSS (-10), 1 BE (+0.5)
    mt5_deals = [
        dict(ticket=1, account_login="434552387", symbol="XAUUSDm", direction="BUY", volume=0.01, lot=0.01,
             entry_price=3600.0, close_price=3610.0, sl_price=3595.0, tp_price=3610.0,
             profit_usd=20.0, profit_thb=700.0, r_multiple=2.0, outcome="WIN", exit_reason="TP",
             strategy_version="v20261201-1", entry_tier="GOLDEN_ZONE_CONFLUENCE", entry_pattern="zone_limit",
             session="LONDON_NY_OVERLAP", regime_label="TREND", close_time=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)),
        dict(ticket=2, account_login="434552387", symbol="XAUUSDm", direction="BUY", volume=0.01, lot=0.01,
             entry_price=3605.0, close_price=3612.5, sl_price=3600.0, tp_price=3612.5,
             profit_usd=15.0, profit_thb=525.0, r_multiple=1.5, outcome="WIN", exit_reason="TP",
             strategy_version="v20261201-1", entry_tier="GOLDEN_ZONE_CONFLUENCE", entry_pattern="micro_limit",
             session="LONDON_NY_OVERLAP", regime_label="TREND", close_time=datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)),
        dict(ticket=3, account_login="434552387", symbol="XAUUSDm", direction="SELL", volume=0.01, lot=0.01,
             entry_price=3620.0, close_price=3625.0, sl_price=3625.0, tp_price=3610.0,
             profit_usd=-10.0, profit_thb=-350.0, r_multiple=-1.0, outcome="LOSS", exit_reason="SL",
             strategy_version="v20261201-1", entry_tier="TREND_PULLBACK_FIBO", entry_pattern="market",
             session="NEW_YORK", regime_label="RANGE_CHOP", close_time=datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc)),
        dict(ticket=4, account_login="434552387", symbol="XAUUSDm", direction="BUY", volume=0.01, lot=0.01,
             entry_price=3610.0, close_price=3610.25, sl_price=3605.0, tp_price=3620.0,
             profit_usd=0.5, profit_thb=17.5, r_multiple=0.05, outcome="BREAKEVEN", exit_reason="BE",
             strategy_version="v20261201-1", entry_tier="GOLDEN_ZONE_CONFLUENCE", entry_pattern="zone_limit",
             session="LONDON_NY_OVERLAP", regime_label="TRANSITION", close_time=datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)),
    ]

    db = SessionCls()
    for d in mt5_deals:
        db.add(TradeHistoryModel(**d))
    db.commit()
    db.close()

    report = build_grouped_report(db_path=db_path)
    assert report["total_trades"] == 4
    bucket = report["buckets"]["434552387 | XAUUSDm"]
    ov = bucket["overall"]
    assert ov["trades"] == 4
    assert ov["wins"] == 2
    assert ov["losses"] == 1
    assert ov["breakevens"] == 1
    assert ov["win_rate_pct"] == 50.0
    assert ov["total_pnl_usd"] == pytest.approx(25.5, abs=1e-6)
    # Gross profit = 20 + 15 + 0.5 = 35.5, Gross loss = 10.0 -> PF = 3.55
    assert ov["profit_factor"] == pytest.approx(3.55, abs=1e-2)
    # Avg R = (2.0 + 1.5 - 1.0 + 0.05) / 4 = 0.6375
    assert ov["avg_r"] == pytest.approx(0.6375, abs=1e-3)

    # Check all 6 dimensions exist and direction sums match
    by_dim = bucket["by_dimension"]
    for dim in ("strategy_version", "entry_tier", "entry_pattern", "session", "regime_label", "direction"):
        assert dim in by_dim
    assert by_dim["direction"]["BUY"]["trades"] == 3
    assert by_dim["direction"]["SELL"]["trades"] == 1
    assert by_dim["regime_label"]["TREND"]["trades"] == 2
    assert by_dim["regime_label"]["RANGE_CHOP"]["losses"] == 1

    # Export CSV and verify row count & headers
    csv_out = tmp_path / "exported.csv"
    exp = export_trade_history_csv(db_path=db_path, output_path=csv_out)
    assert exp["row_count"] == 4
    with csv_out.open("r", encoding="utf-8-sig", newline="") as f:
        reader = list(csv.DictReader(f))
    assert len(reader) == 4
    for required_col in ("strategy_version", "entry_tier", "entry_pattern", "session", "regime_label", "mfe_r", "mae_r", "post_exit_mfe_r", "ai_entry_reason"):
        assert required_col in reader[0]


def test_map_legacy_version_timeline():
    assert map_legacy_version(datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)) == "legacy_v0_demo"
    assert map_legacy_version(datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)) == "v20261124-1"
    assert map_legacy_version(datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)) == "v20261127-1"
    assert map_legacy_version(datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)) == "v20261201-v2"
    assert map_legacy_version(datetime(2026, 12, 1, 5, 45, tzinfo=timezone.utc)) == "v20261201-v3"
    assert map_legacy_version(datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc)) == "v20261201-v4"
    assert map_legacy_version(None) == "legacy_unknown"
