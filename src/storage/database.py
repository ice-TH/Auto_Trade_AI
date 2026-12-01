from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session
from config.settings import settings
from src.storage.models import Base

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if "sqlite" in settings.database_url else {}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

TRADE_HISTORY_TELEMETRY_MIGRATIONS = [
    ("open_time", "DATETIME"),
    ("strategy_version", "VARCHAR(32)"),
    ("entry_tier", "VARCHAR(64)"),
    ("entry_pattern", "VARCHAR(32)"),
    ("session", "VARCHAR(32)"),
    ("regime_adx_m15", "FLOAT"),
    ("regime_adx_h1", "FLOAT"),
    ("regime_chop_m15", "FLOAT"),
    ("regime_label", "VARCHAR(24)"),
    ("sl_usd", "FLOAT"),
    ("tp_usd", "FLOAT"),
    ("planned_rr", "FLOAT"),
    ("lot", "FLOAT"),
    ("risk_pct", "FLOAT"),
    ("risk_usd", "FLOAT"),
    ("r_multiple", "FLOAT"),
    ("mfe_r", "FLOAT"),
    ("mae_r", "FLOAT"),
    ("be_triggered", "BOOLEAN"),
    ("post_exit_mfe_r", "FLOAT"),
    ("ai_entry_reason", "TEXT"),
]


def migrate_trade_history_schema(target_engine=None) -> int:
    """
    Idempotently add Phase 1 telemetry columns to SQLite trade_history and stamp
    legacy rows missing strategy_version with 'legacy_unknown'.
    Returns number of columns added.
    """
    eng = target_engine or engine
    if "sqlite" not in str(eng.url):
        return 0
    added = 0
    with eng.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(trade_history)")).fetchall()
        if not rows:
            return 0
        existing_cols = {r[1] for r in rows}
        for col_name, col_type in TRADE_HISTORY_TELEMETRY_MIGRATIONS:
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE trade_history ADD COLUMN {col_name} {col_type}"))
                existing_cols.add(col_name)
                added += 1
        if "strategy_version" in existing_cols:
            conn.execute(
                text(
                    "UPDATE trade_history SET strategy_version = 'legacy_unknown' "
                    "WHERE strategy_version IS NULL OR TRIM(strategy_version) = ''"
                )
            )
    return added


def _migrate_sqlite_columns():
    """Idempotently add newer columns (like account_login and telemetry fields) to existing SQLite tables."""
    if "sqlite" not in settings.database_url:
        return
    migrations = [
        ("plans", "account_login", "VARCHAR(32)"),
        ("audit_logs", "account_login", "VARCHAR(32)"),
        ("trade_history", "account_login", "VARCHAR(32)"),
        ("portfolios", "account_login", "VARCHAR(32)"),
    ]
    with engine.begin() as conn:
        for table_name, col_name, col_type in migrations:
            rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            if not rows:
                continue
            existing_cols = {r[1] for r in rows}
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"))
    migrate_trade_history_schema(engine)

def init_db():
    """Create all database tables and apply lightweight SQLite column migrations."""
    Base.metadata.create_all(bind=engine)
    _migrate_sqlite_columns()

def get_db():
    """Dependency helper for FastAPI endpoints."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
