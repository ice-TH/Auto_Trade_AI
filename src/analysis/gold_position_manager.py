"""
Gold Position Manager (Unified 1.0R Auto Break-Even Guard)
Monitors open positions for XAU/USD.
1. Primary Rule [XAU-RULE-21]: When floating profit reaches >= +1.0x Initial Risk (1.0R),
   automatically moves Stop Loss to Entry Price +/- (Live Spread + $0.15) to guarantee a Risk-Free Trade.
2. Fallback Rule: If a manual position had no initial SL (or abnormal risk), falls back to $9.00 profit distance.
"""

from datetime import datetime, timezone
import logging
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session

from config.settings import settings
from src.execution.mt5_client import MT5Client, mt5_client
from src.execution.order_registry import load_audit
from src.storage.database import SessionLocal, init_db
from src.storage.models import OpenPositionTelemetryModel

logger = logging.getLogger("gold_position_manager")

FALLBACK_TRIGGER_USD = 9.00
FALLBACK_BUFFER_USD = 0.80
MFE_MAE_WRITE_EPSILON = 0.01


def _resolve_initial_sl(pos: Dict[str, Any], existing_sl: Optional[float], audit_map: Dict[int, Dict[str, Any]]) -> Optional[float]:
    if existing_sl is not None and existing_sl > 0:
        return float(existing_sl)
    ticket = int(pos.get("ticket") or 0)
    audit_rec = audit_map.get(ticket)
    if audit_rec and float(audit_rec.get("sl") or 0.0) > 0:
        return float(audit_rec["sl"])
    curr_sl = float(pos.get("sl") or 0.0)
    open_px = float(pos.get("open_price") or 0.0)
    direction = str(pos.get("direction", "BUY")).upper()
    if curr_sl > 0 and open_px > 0:
        # Only use current SL as initial SL if it is still on the loss side of entry (not yet moved to BE)
        if (direction == "BUY" and curr_sl < open_px) or (direction == "SELL" and curr_sl > open_px):
            return curr_sl
    return None


def update_open_position_excursions(
    gold_positions: List[Dict[str, Any]],
    *,
    db_session: Optional[Session] = None,
    audit_map: Optional[Dict[int, Dict[str, Any]]] = None,
) -> Dict[int, Dict[str, Any]]:
    """
    Track live floating_r_multiple, mfe_r, mae_r for open Gold positions.
    Writes to SQLite open_position_telemetry ONLY when values actually change (>= 0.01R)
    to minimize disk I/O during 20s Watchdog polling.
    """
    if not gold_positions:
        return {}

    own_db = db_session is None
    if own_db:
        try:
            init_db()
            db = SessionLocal()
        except Exception as exc:
            logger.debug(f"Could not open DB for MFE/MAE tracking: {exc}")
            return {}
    else:
        db = db_session

    audits = audit_map if audit_map is not None else load_audit()
    results: Dict[int, Dict[str, Any]] = {}
    dirty = False

    try:
        for pos in gold_positions:
            ticket = int(pos.get("ticket") or 0)
            if ticket <= 0:
                continue
            symbol = str(pos.get("symbol") or "XAUUSDc")
            direction = str(pos.get("direction") or "BUY").upper()
            open_px = float(pos.get("open_price") or 0.0)
            curr_px = float(pos.get("current_price") or 0.0)
            if open_px <= 0 or curr_px <= 0:
                continue

            row = db.query(OpenPositionTelemetryModel).filter_by(ticket=ticket).first()
            init_sl = _resolve_initial_sl(pos, row.initial_sl if row else None, audits)
            init_risk = abs(open_px - init_sl) if (init_sl and init_sl > 0) else 0.0
            if init_risk <= 0.10:
                results[ticket] = {
                    "floating_r_multiple": None,
                    "mfe_r": round(float(row.mfe_r), 3) if row else None,
                    "mae_r": round(float(row.mae_r), 3) if row else None,
                    "initial_sl": init_sl,
                    "db_written": False,
                }
                continue

            gain = (curr_px - open_px) if direction == "BUY" else (open_px - curr_px)
            floating_r = round(gain / init_risk, 3)
            fav_r = max(0.0, floating_r)
            adv_r = max(0.0, -floating_r)

            db_written = False
            if row is None:
                row = OpenPositionTelemetryModel(
                    ticket=ticket,
                    symbol=symbol,
                    direction=direction,
                    entry_price=open_px,
                    initial_sl=init_sl,
                    mfe_r=fav_r,
                    mae_r=adv_r,
                    updated_at=datetime.now(timezone.utc),
                )
                db.add(row)
                dirty = True
                db_written = True
                new_mfe, new_mae = fav_r, adv_r
            else:
                new_mfe = round(max(float(row.mfe_r or 0.0), fav_r), 3)
                new_mae = round(max(float(row.mae_r or 0.0), adv_r), 3)
                if (
                    abs(new_mfe - float(row.mfe_r or 0.0)) >= MFE_MAE_WRITE_EPSILON
                    or abs(new_mae - float(row.mae_r or 0.0)) >= MFE_MAE_WRITE_EPSILON
                ):
                    row.mfe_r = new_mfe
                    row.mae_r = new_mae
                    row.updated_at = datetime.now(timezone.utc)
                    dirty = True
                    db_written = True

            results[ticket] = {
                "floating_r_multiple": round(floating_r, 2),
                "mfe_r": round(new_mfe, 2),
                "mae_r": round(new_mae, 2),
                "initial_sl": init_sl,
                "db_written": db_written,
            }

        if dirty:
            db.commit()
    except Exception as exc:
        logger.debug(f"MFE/MAE tracking error: {exc}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        if own_db:
            db.close()

    return results


def manage_gold_positions(
    client: Optional[MT5Client] = None,
    min_r_multiple: Optional[float] = None,
    db_session: Optional[Session] = None,
) -> Dict[str, Any]:
    """
    Check all open XAU/USD positions and apply unified Break-Even SL protection
    (default trigger from settings.xau_be_trigger_r, e.g. 1.30R) + live MFE/MAE tracking.
    """
    effective_min_r = float(settings.xau_be_trigger_r) if min_r_multiple is None else float(min_r_multiple)
    cli = client or mt5_client
    if cli is mt5_client and not cli.is_connected:
        conn = cli.connect()
        if not conn.get("connected") and not cli.simulated_positions:
            return {"status": "SKIPPED", "reason": "MT5 not connected", "actions_taken": []}

    open_positions = cli.get_open_positions()
    gold_positions = [
        p for p in open_positions
        if "XAU" in str(p.get("symbol", "")).upper() or "GOLD" in str(p.get("symbol", "")).upper()
    ]

    if not gold_positions:
        return {"status": "NO_POSITIONS", "actions_taken": [], "active_positions_count": 0}

    actions = []

    # 0. Phase 4.2: Live MFE/MAE tracking (delta-only DB write, zero impact on BE logic)
    excursions: Dict[int, Dict[str, Any]] = {}
    if settings.enable_open_position_mfe_tracking:
        excursions = update_open_position_excursions(gold_positions, db_session=db_session)

    # 1. Unified R-Multiple Breakeven Engine (matches Web Dashboard behavior)
    locked_results = cli.check_and_apply_breakeven_locks(min_r_multiple=effective_min_r)
    locked_tickets = set()
    for lr in locked_results:
        sym = str(lr.get("symbol", "")).upper()
        if "XAU" in sym or "GOLD" in sym:
            tkt = lr["ticket"]
            locked_tickets.add(tkt)
            actions.append(
                f"🛡️ Auto Break-Even [{lr['direction']} #{tkt}]: กำไรแตะ +{lr['r_multiple']:.2f}R (>= {effective_min_r:.2f}R) "
                f"-> ปรับ SL จาก ${lr['previous_sl']:.2f} มาบังหน้าทุนที่ ${lr['new_sl']:.2f} (Risk-Free)"
            )

    # 2. Fallback protection for any manual position opened without initial SL (sl == 0)
    for pos in gold_positions:
        ticket = pos["ticket"]
        if ticket in locked_tickets:
            continue
        direction = str(pos.get("direction", "")).upper()
        open_price = float(pos.get("open_price", 0.0))
        current_price = float(pos.get("current_price", 0.0))
        current_sl = float(pos.get("sl", 0.0))
        current_tp = float(pos.get("tp", 0.0))

        # Only trigger fallback when initial SL was missing
        if current_sl > 0:
            continue

        if direction == "BUY":
            profit_distance = current_price - open_price
            target_be_sl = round(open_price + FALLBACK_BUFFER_USD, 2)
            if profit_distance >= FALLBACK_TRIGGER_USD:
                res = cli.modify_position_sltp(ticket=ticket, sl=target_be_sl, tp=current_tp)
                if res.get("success"):
                    actions.append(
                        f"🛡️ Fallback Break-Even [BUY #{ticket}]: กำไร +${profit_distance:.2f} "
                        f"-> ตั้ง SL บังทุนที่ ${target_be_sl:.2f}"
                    )
        elif direction == "SELL":
            profit_distance = open_price - current_price
            target_be_sl = round(open_price - FALLBACK_BUFFER_USD, 2)
            if profit_distance >= FALLBACK_TRIGGER_USD:
                res = cli.modify_position_sltp(ticket=ticket, sl=target_be_sl, tp=current_tp)
                if res.get("success"):
                    actions.append(
                        f"🛡️ Fallback Break-Even [SELL #{ticket}]: กำไร +${profit_distance:.2f} "
                        f"-> ตั้ง SL บังทุนที่ ${target_be_sl:.2f}"
                    )

    return {
        "status": "COMPLETED",
        "active_positions_count": len(gold_positions),
        "actions_taken": actions,
        "excursions": excursions,
    }
