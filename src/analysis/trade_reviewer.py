"""
Trade Reviewer & Continuous Learning Engine
Synchronizes closed deals from MT5, conducts automated data-driven post-mortem reviews
using actual historical candles (MFE/MAE, ATR vs SL, EMA trend alignment, post-SL sweep),
and updates SQLite trade_history, Markdown cases, and the Active Playbook.
"""

import os
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple
import logging

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    mt5 = None
    MT5_AVAILABLE = False

from config.settings import settings, BASE_DIR
from src.storage.database import SessionLocal
from src.storage.models import TradeHistoryModel, JournalTradeModel, PortfolioModel
from src.execution.mt5_journal_sync import classify_trade_outcome, outcome_to_long_label

logger = logging.getLogger("trade_reviewer")

MEMORY_DIR = BASE_DIR / "memory"
CASES_DIR = MEMORY_DIR / "cases"
PLAYBOOK_FILE = MEMORY_DIR / "playbook.md"

CASES_DIR.mkdir(parents=True, exist_ok=True)


def _calc_ema(values: List[float], period: int) -> Optional[float]:
    if not values or len(values) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def _calc_atr(bars: Any, period: int = 14) -> Optional[float]:
    if bars is None or len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def _get_session_label(dt_utc: datetime) -> str:
    h = dt_utc.hour
    if 0 <= h < 7:
        return "Asian Session"
    if 7 <= h < 12:
        return "London Session"
    if 12 <= h < 16:
        return "London/NY Overlap"
    if 16 <= h < 21:
        return "New York Session"
    return "Late NY / Rollover"


def _format_duration(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    mins = int(seconds // 60)
    if mins < 60:
        return f"{mins} นาที"
    hrs = mins // 60
    rem = mins % 60
    return f"{hrs} ชม. {rem} นาที"


def _analyze_trade_context(
    symbol: str,
    direction: str,
    entry_price: float,
    close_price: float,
    sl_price: Optional[float],
    tp_price: Optional[float],
    entry_dt: datetime,
    close_dt: datetime,
    outcome: str,
    exit_reason: str,
    raw_profit: float,
    profit_usd: float,
    profit_thb: float,
    unit_str: str,
    broker_comment: str = "",
) -> Dict[str, Any]:
    """
    Analyze actual MT5 historical candles around entry and exit to produce
    specific, factual post-mortem root causes and lessons instead of boilerplate.
    """
    hold_secs = max(0.0, (close_dt - entry_dt).total_seconds())
    hold_str = _format_duration(hold_secs)
    session_str = _get_session_label(entry_dt)
    price_diff = (close_price - entry_price) if direction == "BUY" else (entry_price - close_price)

    metrics: Dict[str, Any] = {
        "hold_duration": hold_str,
        "session": session_str,
        "price_move": round(price_diff, 3),
        "mfe_pts": None,
        "mae_pts": None,
        "atr_m15": None,
        "sl_atr_ratio": None,
        "trend_m15": "UNKNOWN",
        "trend_h1": "UNKNOWN",
        "post_exit_reversal": None,
    }

    findings: List[str] = []
    lessons: List[str] = []

    if MT5_AVAILABLE and entry_price > 0:
        try:
            # 1) M15 context before entry (EMA20/50 + ATR14)
            m15_from = entry_dt - timedelta(hours=24)
            m15_bars = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M15, m15_from, entry_dt)
            if m15_bars is not None and len(m15_bars) >= 20:
                closes_m15 = [float(b["close"]) for b in m15_bars]
                ema20_m15 = _calc_ema(closes_m15, 20)
                ema50_m15 = _calc_ema(closes_m15, 50)
                atr_m15 = _calc_atr(m15_bars, 14)
                if atr_m15:
                    metrics["atr_m15"] = round(atr_m15, 3)
                if ema20_m15 and ema50_m15:
                    metrics["trend_m15"] = "BULLISH" if ema20_m15 > ema50_m15 else "BEARISH"
                elif ema20_m15:
                    metrics["trend_m15"] = "BULLISH" if entry_price > ema20_m15 else "BEARISH"

            # 2) H1 context before entry
            h1_from = entry_dt - timedelta(days=5)
            h1_bars = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_H1, h1_from, entry_dt)
            if h1_bars is not None and len(h1_bars) >= 20:
                closes_h1 = [float(b["close"]) for b in h1_bars]
                ema20_h1 = _calc_ema(closes_h1, 20)
                ema50_h1 = _calc_ema(closes_h1, 50)
                if ema20_h1 and ema50_h1:
                    metrics["trend_h1"] = "BULLISH" if ema20_h1 > ema50_h1 else "BEARISH"
                elif ema20_h1:
                    metrics["trend_h1"] = "BULLISH" if entry_price > ema20_h1 else "BEARISH"

            # 3) M5 bars during trade for MFE / MAE
            dur_from = entry_dt - timedelta(minutes=5)
            dur_to = close_dt + timedelta(minutes=5)
            m5_during = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M5, dur_from, dur_to)
            if m5_during is not None and len(m5_during) > 0:
                highs = [float(b["high"]) for b in m5_during]
                lows = [float(b["low"]) for b in m5_during]
                if direction == "BUY":
                    mfe = max(0.0, max(highs) - entry_price)
                    mae = max(0.0, entry_price - min(lows))
                else:
                    mfe = max(0.0, entry_price - min(lows))
                    mae = max(0.0, max(highs) - entry_price)
                metrics["mfe_pts"] = round(mfe, 3)
                metrics["mae_pts"] = round(mae, 3)

            # 4) Post-exit M5 bars (30 mins after close) to detect Stop Hunt / Liquidity Sweep
            post_bars = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M5, close_dt, close_dt + timedelta(minutes=30))
            if post_bars is not None and len(post_bars) >= 2:
                if direction == "BUY":
                    rebound = max(float(b["high"]) for b in post_bars) - close_price
                    further_against = close_price - min(float(b["low"]) for b in post_bars)
                else:
                    rebound = close_price - min(float(b["low"]) for b in post_bars)
                    further_against = max(float(b["high"]) for b in post_bars) - close_price

                ref_dist = abs(entry_price - close_price) if abs(entry_price - close_price) > 0 else (metrics["atr_m15"] or 1.0)
                if rebound > ref_dist * 0.8 and rebound > further_against * 1.3:
                    metrics["post_exit_reversal"] = "SWEEP_REVERSAL"
                elif further_against > ref_dist * 0.5:
                    metrics["post_exit_reversal"] = "CONTINUED_AGAINST"
                else:
                    metrics["post_exit_reversal"] = "CHOPPY"
        except Exception as e:
            logger.debug(f"Context analysis candle fetch error for {symbol}: {e}")

    # SL distance vs ATR
    sl_dist = abs(entry_price - sl_price) if (sl_price and sl_price > 0 and entry_price > 0) else abs(entry_price - close_price)
    if metrics["atr_m15"] and metrics["atr_m15"] > 0 and sl_dist > 0:
        metrics["sl_atr_ratio"] = round(sl_dist / metrics["atr_m15"], 2)

    # Diagnose specific reasons for LOSS
    if outcome == "LOSS":
        # Trend alignment check
        expected_trend = "BULLISH" if direction == "BUY" else "BEARISH"
        if metrics["trend_h1"] != "UNKNOWN" and metrics["trend_m15"] != "UNKNOWN":
            if metrics["trend_h1"] != expected_trend and metrics["trend_m15"] != expected_trend:
                findings.append(f"เข้าสวนเทรนด์หลักทั้ง H1 ({metrics['trend_h1']}) และ M15 ({metrics['trend_m15']})")
                lessons.append("ห้ามเปิดสวนเทรนด์เมื่อทั้ง H1 และ M15 ชี้ไปทิศตรงข้าม ต้องรอโครงสร้างกลับตัวชัดเจนก่อน")
            elif metrics["trend_h1"] != expected_trend:
                findings.append(f"เข้าสวนเทรนด์ H1 ({metrics['trend_h1']}) แม้ M15 จะเริ่มเปลี่ยนทิศ")
                lessons.append("การเทรดสวนเทรนด์ H1 ต้องลดขนาด Lot หรือเก็บกำไรเร็วกว่าปกติ")

        # MFE vs Loss check (was it winning before reversing?)
        loss_dist = abs(entry_price - close_price)
        if metrics["mfe_pts"] is not None and loss_dist > 0:
            if metrics["mfe_pts"] >= loss_dist * 0.7:
                findings.append(f"ราคาเคยวิ่งบวกสูงสุด +{metrics['mfe_pts']:.2f} จุด (เกือบถึงเป้า) ก่อนกลับตัวมาชน SL")
                lessons.append("เมื่อราคาวิ่งบวกเกิน 0.7R–1R ควรเลื่อน SL กันทุน (Breakeven) หรือแบ่งปิดกำไรบางส่วน")
            elif metrics["mfe_pts"] <= loss_dist * 0.2:
                findings.append(f"เข้าแล้วโดนลากทันที (MFE เพียง {metrics['mfe_pts']:.2f} จุด) จุดเข้าเร็วเกินไปหรือไล่ราคา")
                lessons.append("รอแท่งเทียนคอนเฟิร์ม (Rejection/BOS) ที่โซนสำคัญก่อนเข้า เพื่อลดโอกาสโดนลากทันที")

        # Post-SL behavior (Stop Hunt vs True Reversal)
        if metrics["post_exit_reversal"] == "SWEEP_REVERSAL":
            findings.append("หลังชน SL ราคาดีดกลับไปในทิศทางที่คาดการณ์ไว้ทันทีภายใน 30 นาที (โดน Liquidity Sweep / Stop Hunt)")
            lessons.append("SL แคบเกินไปหรือวางตรงจุดสภาพคล่องพอดี ควรเผื่อ Buffer หลัง Swing High/Low เพิ่มอีกอย่างน้อย 0.3–0.5 ATR")
        elif metrics["post_exit_reversal"] == "CONTINUED_AGAINST":
            findings.append("หลังชน SL ราคายังวิ่งสวนทางต่ออย่างรุนแรง (อ่านทิศทาง/โมเมนตัมผิด)")
            lessons.append("ทบทวนเงื่อนไขโครงสร้างตลาดก่อนเข้า และไม่ควรถัวเฉลี่ยเมื่อโมเมนตัมสวนทางชัดเจน")

        # SL vs ATR check
        if metrics["sl_atr_ratio"] is not None and metrics["sl_atr_ratio"] < 0.7:
            findings.append(f"ระยะ SL แคบกว่าความผันผวนตลาด (SL = {metrics['sl_atr_ratio']:.2f}x ของ ATR M15 ที่ {metrics['atr_m15']:.2f})")
            lessons.append("ตั้งระยะ SL อย่างน้อย 1.0x ของ ATR M15 เพื่อไม่ให้โดน Noise ของตลาดสะบัดออกง่าย")

        # Hold time check
        if hold_secs < 600:
            findings.append(f"โดนตัดขาดทุนเร็วมากภายใน {hold_str} ช่วง {session_str}")
        elif hold_secs > 7200:
            findings.append(f"ถือออเดอร์นาน ({hold_str}) ในภาวะตลาดไซด์เวย์/หมดแรงส่งจนไหลชน SL")
            lessons.append("หากราคาไม่วิ่งตามแผนภายใน 1–2 ชม. ควรพิจารณาปิดลดความเสี่ยงหรือขยับ SL")

        if not findings:
            findings.append(f"ราคาเคลื่อนที่สวนทางจาก {entry_price:.2f} ไปปิดที่ {close_price:.2f} ({exit_reason}) ภายใน {hold_str} ช่วง {session_str}")
        if not lessons:
            lessons.append(f"ตรวจสอบจุดเข้าและระยะ SL ของ {symbol} ในช่วง {session_str} ให้สอดคล้องกับโครงสร้างราคาและ ATR")

        root_cause = (
            f"[{direction} {symbol} | เข้า {entry_price:.2f} -> ปิด {close_price:.2f} | ถือ {hold_str} | {session_str} | "
            f"ผล {raw_profit:.2f} {unit_str} (${profit_usd:.2f})] สาเหตุ: " + " ; ".join(findings)
        )
        lesson = " | ".join(dict.fromkeys(lessons))

    elif outcome == "WIN":
        win_notes = [f"เข้า {entry_price:.2f} -> ปิด {close_price:.2f} (+{abs(price_diff):.2f} จุด) ภายใน {hold_str} ช่วง {session_str}"]
        expected_trend = "BULLISH" if direction == "BUY" else "BEARISH"
        if metrics["trend_h1"] == expected_trend:
            win_notes.append(f"สอดคล้องกับเทรนด์หลัก H1 ({metrics['trend_h1']})")
        if metrics["mae_pts"] is not None:
            win_notes.append(f"โดนลากสูงสุด (MAE) เพียง {metrics['mae_pts']:.2f} จุด")
        root_cause = f"[{direction} {symbol} | กำไร +{raw_profit:.2f} {unit_str} (+${profit_usd:.2f} / +{profit_thb:.2f} บาท)] " + " ; ".join(win_notes)
        lesson = f"Setup {direction} ช่วง {session_str} ทำงานได้ดี (H1={metrics['trend_h1']}, M15={metrics['trend_m15']}) ควรเก็บเป็นต้นแบบจุดเข้าที่มีความแม่นยำสูง"

    else:
        root_cause = (
            f"[{direction} {symbol} | เข้า {entry_price:.2f} -> ปิด {close_price:.2f} | ถือ {hold_str} | {session_str}] "
            f"ปิดเสมอตัว (Breakeven: {raw_profit:.2f} {unit_str})"
        )
        if metrics["mfe_pts"] is not None and metrics["mfe_pts"] > 0:
            root_cause += f" โดยราคาเคยวิ่งบวกสูงสุด +{metrics['mfe_pts']:.2f} จุด"
        lesson = "กันทุนรักษาพอร์ตได้ตามแผน หากราคาวิ่งบวกชัดเจนควรพิจารณาจุดแบ่งทำกำไรบางส่วน"

    return {
        "root_cause": root_cause,
        "lesson_learned": lesson,
        "metrics": metrics,
    }


def _write_case_markdown(
    case_path: Path,
    case_file_name: str,
    ticket: int,
    order_id: int,
    symbol: str,
    direction: str,
    volume: float,
    entry_price: float,
    close_price: float,
    sl_price: Optional[float],
    tp_price: Optional[float],
    entry_dt: datetime,
    close_dt: datetime,
    raw_profit: float,
    profit_usd: float,
    profit_thb: float,
    unit_str: str,
    outcome: str,
    exit_reason: str,
    broker_comment: str,
    analysis: Dict[str, Any],
) -> None:
    m = analysis.get("metrics", {})
    sl_str = f"`{sl_price:.2f}`" if sl_price else "`N/A`"
    tp_str = f"`{tp_price:.2f}`" if tp_price else "`N/A`"
    mfe_str = f"`+{m['mfe_pts']:.2f}`" if m.get("mfe_pts") is not None else "`N/A`"
    mae_str = f"`-{m['mae_pts']:.2f}`" if m.get("mae_pts") is not None else "`N/A`"
    atr_str = f"`{m['atr_m15']:.2f}`" if m.get("atr_m15") is not None else "`N/A`"
    sl_atr_str = f"`{m['sl_atr_ratio']:.2f}x`" if m.get("sl_atr_ratio") is not None else "`N/A`"

    case_content = f"""# Case Study: {case_file_name.replace('.md', '')}

## 1. Trade Parameters
- **Ticket:** `{ticket}` | **Order:** `{order_id}`
- **Symbol:** `{symbol}` | **Direction:** `{direction}`
- **Volume:** `{volume} Lot`
- **Entry Price:** `${entry_price:.2f}` | **Close Price:** `${close_price:.2f}`
- **SL / TP:** {sl_str} / {tp_str}
- **Entry Time:** `{entry_dt.strftime('%Y-%m-%d %H:%M:%S UTC')}` ({m.get('session', 'N/A')})
- **Close Time:** `{close_dt.strftime('%Y-%m-%d %H:%M:%S UTC')}` (**Hold:** {m.get('hold_duration', 'N/A')})
- **Profit/Loss:** `{raw_profit:.2f} {unit_str}` (`${profit_usd:.2f} USD` / `{profit_thb:.2f} THB`)
- **Outcome:** **{outcome}** (`{exit_reason}`)
- **Broker Comment:** `{broker_comment}`

---

## 2. Market Context & Execution Diagnostics
- **Trend Alignment at Entry:** H1=`{m.get('trend_h1', 'UNKNOWN')}` | M15=`{m.get('trend_m15', 'UNKNOWN')}`
- **MFE / MAE (M5):** MFE {mfe_str} pts | MAE {mae_str} pts
- **Volatility (ATR M15):** {atr_str} | **SL / ATR Ratio:** {sl_atr_str}
- **Post-Exit Price Action (30m):** `{m.get('post_exit_reversal') or 'N/A'}`

---

## 3. Root Cause Analysis
- **Root Cause:** {analysis['root_cause']}

---

## 4. Extracted Rule & Actionable Lesson
- **Lesson:** {analysis['lesson_learned']}
"""
    with open(case_path, "w", encoding="utf-8") as f:
        f.write(case_content)


def _pair_deal_metadata(d: Any, all_deals: List[Any]) -> Tuple[str, float, Optional[float], Optional[float], datetime]:
    """Pair a closing deal with its entry deal and original order to get accurate direction, entry_price, SL, TP, and entry_time."""
    pos_id = getattr(d, "position_id", None)
    entry_deal = None
    if pos_id:
        for cand in all_deals:
            if getattr(cand, "position_id", None) == pos_id and getattr(cand, "entry", None) == 0:
                entry_deal = cand
                break

    order_sl = None
    order_tp = None
    order_type = None
    if pos_id and MT5_AVAILABLE:
        hist_orders = mt5.history_orders_get(ticket=pos_id)
        if hist_orders and len(hist_orders) > 0:
            ord_obj = hist_orders[0]
            if ord_obj.sl and float(ord_obj.sl) > 0:
                order_sl = float(ord_obj.sl)
            if ord_obj.tp and float(ord_obj.tp) > 0:
                order_tp = float(ord_obj.tp)
            order_type = int(ord_obj.type)

    if order_type is not None:
        direction = "BUY" if order_type in (0, 2, 4) else "SELL"
    elif entry_deal is not None:
        direction = "BUY" if int(entry_deal.type) == 0 else "SELL"
    else:
        # For a closing deal (DEAL_ENTRY_OUT), type=1 (SELL) closes a BUY position and type=0 (BUY) closes a SELL position
        direction = "BUY" if int(d.type) == 1 else "SELL"

    entry_price = float(entry_deal.price) if entry_deal else float(d.price)
    entry_dt = datetime.fromtimestamp(entry_deal.time, tz=timezone.utc) if entry_deal else datetime.fromtimestamp(d.time, tz=timezone.utc)
    return direction, entry_price, order_sl, order_tp, entry_dt


def sync_and_review_all(days_back: int = 30) -> Dict[str, Any]:
    """
    Fetch closed deals from MT5 for the last `days_back` days,
    store in database if missing, and generate data-driven post-mortem analysis.
    """
    if not MT5_AVAILABLE:
        return {"status": "ERROR", "message": "MT5 module not available"}

    if not mt5.initialize():
        return {"status": "ERROR", "message": "Failed to connect to MT5"}

    now = datetime.now()
    deals = mt5.history_deals_get(now - timedelta(days=days_back), now + timedelta(days=1)) or []
    acc_info = mt5.account_info()
    current_login_str = str(acc_info.login) if acc_info else "UNKNOWN"
    is_cent = (acc_info.currency.upper() == "USC") if acc_info else False

    if not deals:
        return {"status": "SUCCESS", "synced_count": 0, "message": "No deals found"}

    db = SessionLocal()
    synced_deals = []

    try:
        default_risk_usd = 10.0
        primary_port = db.query(PortfolioModel).filter(
            PortfolioModel.account_login == current_login_str
        ).order_by(PortfolioModel.created_at.asc()).first()
        if not primary_port:
            primary_port = db.query(PortfolioModel).order_by(PortfolioModel.id.asc()).first()
        if primary_port and primary_port.initial_capital and primary_port.risk_per_trade_percent:
            port_risk = primary_port.initial_capital * (primary_port.risk_per_trade_percent / 100.0)
            if primary_port.currency == "USC":
                port_risk = port_risk / 100.0
            elif primary_port.currency == "THB":
                port_risk = port_risk / 35.0
            if port_risk > 0:
                default_risk_usd = round(port_risk, 2)

        all_deals_list = list(deals)
        for d in all_deals_list:
            if not d.symbol:
                continue

            deal_entry = getattr(d, "entry", None)
            if deal_entry is not None and deal_entry not in (1, 2):  # DEAL_ENTRY_OUT=1, DEAL_ENTRY_INOUT=2
                continue

            existing = db.query(TradeHistoryModel).filter(TradeHistoryModel.ticket == d.ticket).first()
            if existing:
                continue

            direction, entry_price, sl_price, tp_price, entry_dt = _pair_deal_metadata(d, all_deals_list)
            close_price = float(d.price)
            close_dt = datetime.fromtimestamp(d.time, tz=timezone.utc)

            raw_profit = float(d.profit) + float(getattr(d, "swap", 0.0)) + float(getattr(d, "commission", 0.0))
            profit_usd = raw_profit / 100.0 if is_cent else raw_profit
            profit_thb = profit_usd * 35.0

            jq = db.query(JournalTradeModel).filter(JournalTradeModel.mt5_ticket == d.ticket)
            if primary_port:
                jq = jq.filter(JournalTradeModel.portfolio_id == primary_port.id)
            journal_match = jq.first()
            if journal_match and journal_match.r_multiple is not None:
                r_multiple = float(journal_match.r_multiple)
            else:
                r_multiple = round(profit_usd / default_risk_usd, 2) if default_risk_usd > 0 else 0.0

            outcome = outcome_to_long_label(classify_trade_outcome(r_multiple))
            exit_reason = "SL_HIT" if "sl" in str(d.comment).lower() else ("TP_HIT" if "tp" in str(d.comment).lower() else "MANUAL_OR_TARGET")

            date_str = close_dt.strftime("%Y%m%d")
            clean_sym = d.symbol.replace("m", "").replace(".", "")
            case_file_name = f"CASE_{date_str}_{clean_sym}_{d.ticket}.md"
            unit_str = "USC" if is_cent else "USD"

            analysis = _analyze_trade_context(
                symbol=d.symbol,
                direction=direction,
                entry_price=entry_price,
                close_price=close_price,
                sl_price=sl_price,
                tp_price=tp_price,
                entry_dt=entry_dt,
                close_dt=close_dt,
                outcome=outcome,
                exit_reason=exit_reason,
                raw_profit=raw_profit,
                profit_usd=profit_usd,
                profit_thb=profit_thb,
                unit_str=unit_str,
                broker_comment=str(d.comment or ""),
            )

            new_record = TradeHistoryModel(
                ticket=d.ticket,
                order_id=d.order,
                account_login=current_login_str,
                symbol=d.symbol,
                direction=direction,
                volume=d.volume,
                entry_price=entry_price,
                close_price=close_price,
                sl_price=sl_price,
                tp_price=tp_price,
                profit_usd=round(profit_usd, 2),
                profit_thb=round(profit_thb, 2),
                outcome=outcome,
                exit_reason=exit_reason,
                root_cause=analysis["root_cause"],
                lesson_learned=analysis["lesson_learned"],
                case_file=case_file_name,
                close_time=close_dt,
            )
            db.add(new_record)
            synced_deals.append({
                "ticket": d.ticket,
                "symbol": d.symbol,
                "direction": direction,
                "profit": round(profit_usd, 2),
                "outcome": outcome,
                "case_file": case_file_name,
                "root_cause": analysis["root_cause"],
            })

            sym_clean = d.symbol.upper()
            if "BTC" in sym_clean:
                target_sub_dir = CASES_DIR / "BTCUSD"
            elif "XAU" in sym_clean or "GOLD" in sym_clean:
                target_sub_dir = CASES_DIR / "XAUUSD"
            else:
                target_sub_dir = CASES_DIR / "EQUITIES"

            target_sub_dir.mkdir(parents=True, exist_ok=True)
            case_path = target_sub_dir / case_file_name
            _write_case_markdown(
                case_path=case_path,
                case_file_name=case_file_name,
                ticket=d.ticket,
                order_id=d.order,
                symbol=d.symbol,
                direction=direction,
                volume=d.volume,
                entry_price=entry_price,
                close_price=close_price,
                sl_price=sl_price,
                tp_price=tp_price,
                entry_dt=entry_dt,
                close_dt=close_dt,
                raw_profit=raw_profit,
                profit_usd=profit_usd,
                profit_thb=profit_thb,
                unit_str=unit_str,
                outcome=outcome,
                exit_reason=exit_reason,
                broker_comment=str(d.comment or ""),
                analysis=analysis,
            )

        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error syncing closed deals: {e}")
        return {"status": "ERROR", "message": str(e)}
    finally:
        db.close()

    return {
        "status": "SUCCESS",
        "synced_count": len(synced_deals),
        "deals": synced_deals,
    }


def reanalyze_generic_losses(days_back: int = 30) -> Dict[str, Any]:
    """
    Upgrade existing LOSS records for the currently connected MT5 account that still have
    generic boilerplate text ('ต้องระวังความผันผวนและสภาพคล่องของ') using actual MT5 candles.
    """
    if not MT5_AVAILABLE or not mt5.initialize():
        return {"status": "ERROR", "message": "MT5 not available"}

    acc_info = mt5.account_info()
    if not acc_info:
        return {"status": "ERROR", "message": "No MT5 account"}

    current_login_str = str(acc_info.login)
    is_cent = acc_info.currency.upper() == "USC"
    unit_str = "USC" if is_cent else "USD"

    now = datetime.now()
    all_deals = list(mt5.history_deals_get(now - timedelta(days=days_back), now + timedelta(days=1)) or [])
    deals_by_ticket = {d.ticket: d for d in all_deals}

    db = SessionLocal()
    updated = []
    try:
        records = db.query(TradeHistoryModel).filter(
            TradeHistoryModel.account_login == current_login_str,
            TradeHistoryModel.outcome == "LOSS",
        ).all()

        for rec in records:
            if rec.lesson_learned and "ต้องระวังความผันผวนและสภาพคล่องของ" not in rec.lesson_learned:
                continue
            d = deals_by_ticket.get(rec.ticket)
            if not d:
                continue

            direction, entry_price, sl_price, tp_price, entry_dt = _pair_deal_metadata(d, all_deals)
            close_price = float(d.price)
            close_dt = datetime.fromtimestamp(d.time, tz=timezone.utc)
            raw_profit = float(d.profit) + float(getattr(d, "swap", 0.0)) + float(getattr(d, "commission", 0.0))
            profit_usd = raw_profit / 100.0 if is_cent else raw_profit
            profit_thb = profit_usd * 35.0

            analysis = _analyze_trade_context(
                symbol=d.symbol,
                direction=direction,
                entry_price=entry_price,
                close_price=close_price,
                sl_price=sl_price,
                tp_price=tp_price,
                entry_dt=entry_dt,
                close_dt=close_dt,
                outcome=rec.outcome,
                exit_reason=rec.exit_reason or "SL_HIT",
                raw_profit=raw_profit,
                profit_usd=profit_usd,
                profit_thb=profit_thb,
                unit_str=unit_str,
                broker_comment=str(d.comment or ""),
            )

            rec.direction = direction
            rec.entry_price = entry_price
            rec.close_price = close_price
            rec.sl_price = sl_price
            rec.tp_price = tp_price
            rec.root_cause = analysis["root_cause"]
            rec.lesson_learned = analysis["lesson_learned"]

            sym_clean = d.symbol.upper()
            sub = "BTCUSD" if "BTC" in sym_clean else ("XAUUSD" if ("XAU" in sym_clean or "GOLD" in sym_clean) else "EQUITIES")
            case_file_name = rec.case_file or f"CASE_{close_dt.strftime('%Y%m%d')}_{d.symbol.replace('m','').replace('.','')}_{d.ticket}.md"
            case_path = CASES_DIR / sub / case_file_name
            case_path.parent.mkdir(parents=True, exist_ok=True)
            _write_case_markdown(
                case_path=case_path,
                case_file_name=case_file_name,
                ticket=d.ticket,
                order_id=d.order,
                symbol=d.symbol,
                direction=direction,
                volume=d.volume,
                entry_price=entry_price,
                close_price=close_price,
                sl_price=sl_price,
                tp_price=tp_price,
                entry_dt=entry_dt,
                close_dt=close_dt,
                raw_profit=raw_profit,
                profit_usd=profit_usd,
                profit_thb=profit_thb,
                unit_str=unit_str,
                outcome=rec.outcome,
                exit_reason=rec.exit_reason or "SL_HIT",
                broker_comment=str(d.comment or ""),
                analysis=analysis,
            )
            updated.append({"ticket": rec.ticket, "root_cause": rec.root_cause})

        db.commit()
    except Exception as e:
        db.rollback()
        return {"status": "ERROR", "message": str(e)}
    finally:
        db.close()

    return {"status": "SUCCESS", "updated_count": len(updated), "updated": updated}


def get_playbook_content() -> str:
    """Read active playbook rules (recompiled from modular sources)."""
    try:
        from src.analysis.playbook_compiler import compile_playbook
        return compile_playbook(PLAYBOOK_FILE)
    except Exception as e:
        logger.warning(f"Failed to auto-compile playbook, falling back to disk read: {e}")
        if PLAYBOOK_FILE.exists():
            with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
                return f.read()
        return "Playbook is currently empty."


def get_recent_cases(limit: int = 20, account_login: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieve recent case studies and trade history from SQLite, optionally filtered by account_login."""
    db = SessionLocal()
    try:
        query = db.query(TradeHistoryModel)
        if account_login:
            query = query.filter(TradeHistoryModel.account_login == str(account_login))
        records = query.order_by(TradeHistoryModel.close_time.desc()).limit(limit).all()
        return [
            {
                "ticket": r.ticket,
                "account_login": r.account_login,
                "symbol": r.symbol,
                "direction": r.direction,
                "volume": r.volume,
                "close_price": r.close_price,
                "profit_usd": r.profit_usd,
                "profit_thb": r.profit_thb,
                "outcome": r.outcome,
                "exit_reason": r.exit_reason,
                "root_cause": r.root_cause,
                "lesson_learned": r.lesson_learned,
                "case_file": r.case_file,
                "close_time": r.close_time.strftime("%Y-%m-%d %H:%M:%S")
            }
            for r in records
        ]
    finally:
        db.close()


if __name__ == "__main__":
    import json
    res = sync_and_review_all()
    print(json.dumps(res, ensure_ascii=False, indent=2))
