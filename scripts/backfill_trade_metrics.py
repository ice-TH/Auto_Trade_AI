"""
Phase 1.4 — Backfill historical trade metrics in data_store/autotrade.db.
Read-only MT5 access (never places or modifies any orders).

Features:
- Idempotent: never overwrites populated fields unless --overwrite is passed.
- Strict No-Look-Ahead Bias: regime ADX/CHOP computed ONLY from bars closed <= entry_time.
- Strict No-Guess 1R: if true sl_price is unavailable from DB / order_audit.jsonl / MT5 order history,
  leaves mfe_r / mae_r / post_exit_mfe_r / sl_usd / planned_rr as NULL (still stores raw pts in payload_json).
- Optional --apply-version-map to map legacy_unknown rows using approved git-history timeline.
"""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from config.settings import settings
from src.analysis.trade_reviewer import (
    compute_entry_regime,
    compute_m1_excursions,
    get_session_code,
    normalize_exit_reason,
)
from src.execution.order_registry import infer_entry_pattern, load_audit
from src.storage.database import migrate_trade_history_schema
from src.storage.models import Base, JournalTradeModel, TradeHistoryModel

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    mt5 = None
    MT5_AVAILABLE = False

LEGACY_EXIT_REASONS = {"SL_HIT", "TP_HIT", "MANUAL_OR_TARGET", "MANUAL_CLOSE"}
STANDARD_EXIT_REASONS = {"TP", "SL", "BE", "MANUAL", "EMERGENCY_CANCEL"}


def map_legacy_version(ref_dt_utc: Optional[datetime], symbol: str = "") -> str:
    """
    Approved git-history / order_registry.CHANGELOG version mapping for legacy trades.
    Only applied when --apply-version-map is explicitly requested.
    """
    if ref_dt_utc is None:
        return "legacy_unknown"
    dt = ref_dt_utc if ref_dt_utc.tzinfo else ref_dt_utc.replace(tzinfo=timezone.utc)
    if dt < datetime(2026, 11, 24, 0, 0, tzinfo=timezone.utc):
        return "legacy_v0_demo"
    if dt < datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc):
        return "v20261124-1"
    if dt < datetime(2026, 12, 1, 3, 6, tzinfo=timezone.utc):
        return "v20261127-1"
    if dt < datetime(2026, 12, 1, 5, 39, tzinfo=timezone.utc):
        return "v20261201-v2"
    if dt < datetime(2026, 12, 1, 5, 51, tzinfo=timezone.utc):
        return "v20261201-v3"
    return "v20261201-v4"


def _parse_payload(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _build_mt5_deal_lookup(days_back: int = 120) -> Dict[int, Dict[str, Any]]:
    """
    Read-only fetch of MT5 history deals & orders for currently connected account.
    Returns {closing_deal_ticket: {open_time, position_id, entry_order, sl_price, tp_price, comment}}.
    """
    if not MT5_AVAILABLE or not mt5.initialize():
        return {}
    now = datetime.now()
    deals = list(mt5.history_deals_get(now - timedelta(days=days_back), now + timedelta(days=1)) or [])
    if not deals:
        return {}

    entry_by_pos: Dict[int, Any] = {}
    for d in deals:
        if getattr(d, "entry", None) == 0 and getattr(d, "position_id", None):
            entry_by_pos[int(d.position_id)] = d

    lookup: Dict[int, Dict[str, Any]] = {}
    for d in deals:
        if getattr(d, "entry", None) not in (1, 2) or not getattr(d, "symbol", ""):
            continue
        pos_id = int(getattr(d, "position_id", 0) or 0)
        entry_d = entry_by_pos.get(pos_id)
        sl_p = None
        tp_p = None
        if pos_id:
            try:
                hist_orders = mt5.history_orders_get(ticket=pos_id)
                if hist_orders and len(hist_orders) > 0:
                    o = hist_orders[0]
                    if o.sl and float(o.sl) > 0:
                        sl_p = float(o.sl)
                    if o.tp and float(o.tp) > 0:
                        tp_p = float(o.tp)
            except Exception:
                pass
        lookup[int(d.ticket)] = {
            "open_time": datetime.fromtimestamp(entry_d.time, tz=timezone.utc) if entry_d else None,
            "position_id": pos_id,
            "entry_order": int(getattr(entry_d, "order", 0) or 0) if entry_d else 0,
            "sl_price": sl_p,
            "tp_price": tp_p,
            "comment": str(getattr(d, "comment", "") or ""),
        }
    return lookup


def _default_rates_provider(symbol: str, timeframe: str, dt_from: datetime, dt_to: datetime) -> List[Any]:
    if not MT5_AVAILABLE:
        return []
    tf_map = {
        "M1": getattr(mt5, "TIMEFRAME_M1", 1),
        "M15": getattr(mt5, "TIMEFRAME_M15", 15),
        "H1": getattr(mt5, "TIMEFRAME_H1", 16385),
    }
    tf = tf_map.get(timeframe.upper())
    if tf is None:
        return []
    try:
        rates = mt5.copy_rates_range(symbol, tf, dt_from, dt_to)
        return list(rates) if rates is not None else []
    except Exception:
        return []


def backfill_trades(
    db: Session,
    *,
    rates_provider: Optional[Callable[[str, str, datetime, datetime], List[Any]]] = None,
    deal_lookup: Optional[Dict[int, Dict[str, Any]]] = None,
    audit_map: Optional[Dict[int, Dict[str, Any]]] = None,
    symbol_filter: Optional[str] = None,
    account_filter: Optional[str] = None,
    dry_run: bool = False,
    overwrite: bool = False,
    apply_version_map: bool = False,
) -> Dict[str, Any]:
    """
    Backfill missing telemetry columns on TradeHistoryModel rows without overwriting existing data.
    """
    get_rates = rates_provider or _default_rates_provider
    deals_map = deal_lookup if deal_lookup is not None else _build_mt5_deal_lookup()
    audits = audit_map if audit_map is not None else load_audit()

    query = db.query(TradeHistoryModel).order_by(TradeHistoryModel.close_time.asc())
    if symbol_filter:
        query = query.filter(TradeHistoryModel.symbol.ilike(f"%{symbol_filter}%"))
    if account_filter:
        query = query.filter(TradeHistoryModel.account_login == str(account_filter))

    rows = query.all()
    stats = {
        "total_scanned": len(rows),
        "updated_rows": 0,
        "skipped_no_changes": 0,
        "m1_available": 0,
        "m1_missing": 0,
        "regime_computed": 0,
        "regime_missing": 0,
        "sl_missing_no_r_guess": 0,
        "version_mapped": 0,
        "dry_run": dry_run,
    }

    def _set_if_empty(obj: Any, attr: str, value: Any) -> bool:
        if value is None:
            return False
        curr = getattr(obj, attr, None)
        if overwrite or curr is None or (isinstance(curr, str) and curr.strip() == ""):
            if curr != value:
                if not dry_run:
                    setattr(obj, attr, value)
                return True
        return False

    for rec in rows:
        changed = False
        payload = _parse_payload(rec.payload_json)
        deal_meta = deals_map.get(int(rec.ticket), {})
        pos_id = int(deal_meta.get("position_id") or 0)
        entry_ord = int(deal_meta.get("entry_order") or 0)
        audit_rec = (
            audits.get(pos_id)
            or audits.get(entry_ord)
            or audits.get(int(rec.order_id or 0))
            or audits.get(int(rec.ticket))
        )

        # 1. open_time
        entry_dt = _to_utc(rec.open_time) or _to_utc(deal_meta.get("open_time"))
        if entry_dt is None and audit_rec and audit_rec.get("time_utc"):
            try:
                entry_dt = _to_utc(datetime.fromisoformat(str(audit_rec["time_utc"])))
            except Exception:
                entry_dt = None
        close_dt = _to_utc(rec.close_time)
        if entry_dt is not None:
            changed |= _set_if_empty(rec, "open_time", entry_dt)

        # 2. sl_price / tp_price recovery (from MT5 order history or order_audit.jsonl only; never guessed)
        sl_price = rec.sl_price if (rec.sl_price and rec.sl_price > 0) else None
        tp_price = rec.tp_price if (rec.tp_price and rec.tp_price > 0) else None
        if sl_price is None and deal_meta.get("sl_price"):
            sl_price = float(deal_meta["sl_price"])
            changed |= _set_if_empty(rec, "sl_price", sl_price)
        if sl_price is None and audit_rec and float(audit_rec.get("sl") or 0) > 0:
            sl_price = float(audit_rec["sl"])
            changed |= _set_if_empty(rec, "sl_price", sl_price)
        if tp_price is None and deal_meta.get("tp_price"):
            tp_price = float(deal_meta["tp_price"])
            changed |= _set_if_empty(rec, "tp_price", tp_price)
        if tp_price is None and audit_rec and float(audit_rec.get("tp") or 0) > 0:
            tp_price = float(audit_rec["tp"])
            changed |= _set_if_empty(rec, "tp_price", tp_price)

        # 3. strategy_version
        if rec.strategy_version is None or str(rec.strategy_version).strip() == "":
            ver_val = (audit_rec.get("version") if audit_rec else None) or "legacy_unknown"
            changed |= _set_if_empty(rec, "strategy_version", ver_val)
        if apply_version_map and (rec.strategy_version in (None, "", "legacy_unknown") or overwrite):
            ref_dt_ver = entry_dt or close_dt
            mapped = map_legacy_version(ref_dt_ver, rec.symbol)
            if mapped != rec.strategy_version:
                if not dry_run:
                    rec.strategy_version = mapped
                changed = True
                stats["version_mapped"] += 1

        # 4. audit-sourced fields: entry_tier, entry_pattern, ai_entry_reason, risk_pct, risk_usd
        if audit_rec:
            changed |= _set_if_empty(rec, "entry_tier", audit_rec.get("entry_tier"))
            ep = audit_rec.get("entry_pattern") or infer_entry_pattern(audit_rec.get("kind", ""), audit_rec.get("reason", ""))
            changed |= _set_if_empty(rec, "entry_pattern", ep)
            changed |= _set_if_empty(rec, "ai_entry_reason", audit_rec.get("reason") or None)
            changed |= _set_if_empty(rec, "risk_pct", audit_rec.get("risk_pct"))
            changed |= _set_if_empty(rec, "risk_usd", audit_rec.get("risk_usd"))

        # 5. lot, sl_usd, tp_usd, planned_rr, r_multiple, session
        changed |= _set_if_empty(rec, "lot", float(rec.volume) if rec.volume is not None else None)
        ref_session_dt = entry_dt or close_dt
        if ref_session_dt is not None:
            changed |= _set_if_empty(rec, "session", get_session_code(ref_session_dt))

        if sl_price and sl_price > 0 and rec.entry_price and rec.entry_price > 0:
            sl_dist = round(abs(float(rec.entry_price) - float(sl_price)), 4)
            changed |= _set_if_empty(rec, "sl_usd", sl_dist)
            if tp_price and tp_price > 0:
                tp_dist = round(abs(float(tp_price) - float(rec.entry_price)), 4)
                changed |= _set_if_empty(rec, "tp_usd", tp_dist)
                if sl_dist > 0:
                    changed |= _set_if_empty(rec, "planned_rr", round(tp_dist / sl_dist, 3))
            if sl_dist > 0 and rec.close_price and rec.close_price > 0:
                diff = (float(rec.close_price) - float(rec.entry_price)) if str(rec.direction).upper() == "BUY" else (float(rec.entry_price) - float(rec.close_price))
                changed |= _set_if_empty(rec, "r_multiple", round(diff / sl_dist, 3))
        else:
            stats["sl_missing_no_r_guess"] += 1

        # Also check journal_trades.r_multiple if r_multiple still None (do NOT guess from default risk)
        if rec.r_multiple is None and sl_price and sl_price > 0:
            jm = db.query(JournalTradeModel).filter(JournalTradeModel.mt5_ticket == rec.ticket).first()
            if jm and jm.r_multiple is not None:
                changed |= _set_if_empty(rec, "r_multiple", float(jm.r_multiple))

        # 6. Normalize legacy exit_reason (preserve raw legacy value in payload_json)
        curr_exit = str(rec.exit_reason or "")
        if curr_exit in LEGACY_EXIT_REASONS or curr_exit == "":
            norm_exit = normalize_exit_reason(
                curr_exit,
                rec.outcome,
                entry_price=float(rec.entry_price or 0.0),
                close_price=float(rec.close_price or 0.0),
                direction=str(rec.direction or "BUY"),
                broker_comment=str(deal_meta.get("comment") or ""),
            )
            if norm_exit != curr_exit:
                if "legacy_exit_reason" not in payload and curr_exit:
                    payload["legacy_exit_reason"] = curr_exit
                if not dry_run:
                    rec.exit_reason = norm_exit
                changed = True

        # 7. M1 excursions (mfe_r, mae_r, post_exit_mfe_r, be_triggered)
        need_m1 = overwrite or any(
            getattr(rec, f, None) is None
            for f in ("mfe_r", "mae_r", "post_exit_mfe_r", "be_triggered")
        )
        if need_m1 and entry_dt is not None and close_dt is not None:
            m1_during = get_rates(rec.symbol, "M1", entry_dt, close_dt + timedelta(minutes=1))
            m1_post = get_rates(rec.symbol, "M1", close_dt, close_dt + timedelta(minutes=60))
            if m1_during or m1_post:
                stats["m1_available"] += 1
                exc = compute_m1_excursions(
                    symbol=rec.symbol,
                    direction=rec.direction,
                    entry_price=float(rec.entry_price or 0.0),
                    close_price=float(rec.close_price or 0.0),
                    sl_price=sl_price,
                    entry_dt=entry_dt,
                    close_dt=close_dt,
                    outcome=rec.outcome,
                    exit_reason=rec.exit_reason,
                    m1_during=m1_during,
                    m1_post=m1_post,
                )
                changed |= _set_if_empty(rec, "mfe_r", exc["mfe_r"])
                changed |= _set_if_empty(rec, "mae_r", exc["mae_r"])
                changed |= _set_if_empty(rec, "post_exit_mfe_r", exc["post_exit_mfe_r"])
                changed |= _set_if_empty(rec, "be_triggered", exc["be_triggered"])
                if exc["mfe_pts"] is not None:
                    payload.setdefault("mfe_pts", exc["mfe_pts"])
                if exc["mae_pts"] is not None:
                    payload.setdefault("mae_pts", exc["mae_pts"])
                if exc["post_exit_mfe_pts"] is not None:
                    payload.setdefault("post_exit_mfe_pts", exc["post_exit_mfe_pts"])
            else:
                stats["m1_missing"] += 1
                # Still determine be_triggered from exit_reason/outcome if unambiguous
                if rec.exit_reason == "BE" or str(rec.outcome or "").upper() == "BREAKEVEN":
                    changed |= _set_if_empty(rec, "be_triggered", True)

        # 8. Entry Regime (strictly closed bars before entry_dt)
        need_regime = overwrite or any(
            getattr(rec, f, None) is None
            for f in ("regime_adx_m15", "regime_adx_h1", "regime_chop_m15", "regime_label")
        )
        if need_regime and entry_dt is not None:
            m15_bars = get_rates(rec.symbol, "M15", entry_dt - timedelta(hours=48), entry_dt)
            h1_bars = get_rates(rec.symbol, "H1", entry_dt - timedelta(days=7), entry_dt)
            reg = compute_entry_regime(rec.symbol, entry_dt, m15_bars=m15_bars, h1_bars=h1_bars)
            if any(v is not None for v in reg.values()):
                stats["regime_computed"] += 1
                changed |= _set_if_empty(rec, "regime_adx_m15", reg["regime_adx_m15"])
                changed |= _set_if_empty(rec, "regime_adx_h1", reg["regime_adx_h1"])
                changed |= _set_if_empty(rec, "regime_chop_m15", reg["regime_chop_m15"])
                changed |= _set_if_empty(rec, "regime_label", reg["regime_label"])
            else:
                stats["regime_missing"] += 1

        if payload:
            new_payload_str = json.dumps(payload, ensure_ascii=False)
            if new_payload_str != (rec.payload_json or ""):
                if not dry_run:
                    rec.payload_json = new_payload_str
                changed = True

        if changed:
            stats["updated_rows"] += 1
        else:
            stats["skipped_no_changes"] += 1

    if not dry_run:
        db.commit()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill Phase 1 trade telemetry metrics into trade_history.")
    parser.add_argument("--db", type=str, default="", help="Override SQLite DB path (defaults to settings.database_url)")
    parser.add_argument("--symbol", type=str, default="", help="Filter by symbol substring (e.g. XAU)")
    parser.add_argument("--account", type=str, default="", help="Filter by MT5 account_login")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing to DB")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite already-populated telemetry fields")
    parser.add_argument("--apply-version-map", action="store_true", help="Apply approved git-history strategy_version map to legacy_unknown rows")
    args = parser.parse_args()

    db_url = f"sqlite:///{Path(args.db).resolve()}" if args.db else settings.database_url
    eng = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    migrate_trade_history_schema(eng)

    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = SessionCls()
    try:
        res = backfill_trades(
            db,
            symbol_filter=args.symbol or None,
            account_filter=args.account or None,
            dry_run=args.dry_run,
            overwrite=args.overwrite,
            apply_version_map=args.apply_version_map,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    finally:
        db.close()


if __name__ == "__main__":
    main()
