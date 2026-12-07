# [2026-12-08] อัปเกรดเกราะป้องกันระยะยาว AI Trader XAU/USD: `filter_chop`, ATR SL Floor และ Counter-H1 Risk Scaling (`v20261208-1`)

## สรุปภาพรวม
ปิดรูรั่วเชิงโครงสร้างจากการวิเคราะห์สถิติจริง 124 ไม้ใน `data_store/autotrade.db` (โดยเฉพาะช่วง `RANGE_CHOP` ที่ขาดทุนสะสม `-10.29R`, เคส SL แคบกว่า 0.50x ATR โดนสะบัดใน 0–3 นาที และการกด Lot เต็มตอนสวนเทรนด์ H1) โดยออกแบบเป็นเกราะป้องกันแบบ Adaptive ระยะยาวที่ไม่กระทบการทำกำไรช่วงตลาดมีเทรนด์ (`TREND`)

---

## สิ่งที่เพิ่มเข้ามาใหม่ (Added)
1. **ATR-Relative Minimum SL Floor (`XAU_MIN_SL_ATR_RATIO=0.50`)**
   - บังคับระยะ SL ขั้นต่ำที่ `max($2.00, min(0.50 * ATR_M15, $7.00))` ทั้งใน `micro_buy_limit`/`micro_sell_limit` และใน `validate_ai_gold_order()` (รหัสปฏิเสธ `REJECTED_SL_BELOW_ATR_FLOOR`)
2. **Counter-H1 Automatic Risk Scaling (`XAU_COUNTER_H1_RISK_SCALE=0.50`)**
   - เมื่อเข้าไม้สวนเทรนด์หลัก H1 (`BUY` ตอน `H1=BEARISH` หรือ `SELL` ตอน `H1=BULLISH`) ระบบลดความเสี่ยงอัตโนมัติเหลือ `0.5x` (`1.0%`) และปิดโหมด `high` (`3.0%`)
3. **บังคับใช้ `REGIME_ENFORCEMENT=filter_chop` ใน Execution Gate (`ai_trader_bridge.py`)**
   - บล็อกโซนอ่อนในช่วง `RANGE_CHOP` ด้วย `BLOCKED_RANGE_CHOP_WEAK_ZONE` และอนุญาตเฉพาะจุดสำคัญ A+ (`GOLDEN_ZONE` / `H1_ROLE_REVERSAL` / `H1_KEY_ZONE`)
4. **ชุดทดสอบอัตโนมัติใหม่ (`tests/test_v20261208_guards.py`)**

---

## สิ่งที่แก้ไข/ปรับปรุง (Changed)
1. **อุดช่องโหว่ `micro_buy_limit` / `micro_sell_limit` ใน `src/analysis/gold_ai_context.py`**
   - เดิมตรวจเฉพาะ `block_chop` ทำให้หลุดรอดในโหมด `filter_chop` — แก้ให้ตรวจสอบ `filter_chop` และเกณฑ์ `min_sl_atr_floor` ครบถ้วน
2. **ปรับค่าเริ่มต้นใน `config/settings.py`, `.env`, `.env.example`**
   - Bump `STRATEGY_VERSION` เป็น **`v20261208-1`** และเปลี่ยน `REGIME_ENFORCEMENT=filter_chop`
   - ลบค่า `STRATEGY_VERSION=v20261206-1` ที่ค้างใน `.env` ออกเพื่อให้ดึงค่าล่าสุดจาก `settings.py` อัตโนมัติ
3. **อัปเดต `.agents/skills/xauusd-ai-trader-workflow/SKILL.md` และคืนเกณฑ์ TP เก็บเต็มไม้ (`xau_trend_max_rr=2.00`)**
   - เพิ่มคำอธิบาย `filter_chop`, ATR SL Floor, Counter-H1 0.5x และกฎห้ามวาง Limit ซ้ำจุดเดิมทันทีหลังเพิ่งโดน BE/SL
   - คืนค่า `xau_trend_max_rr` จาก `2.50` → **`2.00`** และกลับไปใช้ **Single-Target Full TP 100% ที่ `1.5R–2.0R`** (ไม่ลาก TP `2.5R–3.5R` / ไม่แบ่ง Partial) ตามข้อมูลจริง 52 ไม้ที่ TP `<= 2.0R` ทำกำไร `+4.90R` ส่วน `> 2.05R` ไม่เคยชน TP เลย (`-6.83R`)

---

## ส่วนที่ไม่ได้กระทบ (Unchanged)
- ระบบ Auto Break-Even (`1.00R`) และ Watchdog ล็อกกำไร 2 ระยะ (`+1.25R` / `+2.0R` / `80% TP`) ของ `v20261207-3` คงเดิมตามผล Backtest 4,000 แท่ง
- โหมด BTC/USD (`btc_ai_trader_bridge.py`) และโหมดที่ 1 (`agent_bridge.py`) ไม่ถูกแก้ไข

---

## ไฟล์ที่เกี่ยวข้อง (Files Modified)
- `config/settings.py` — Bump `v20261208-1`, เปิด `regime_enforcement="filter_chop"`, เพิ่ม `xau_min_sl_atr_ratio` และ `xau_counter_h1_risk_scale`
- `.env` / `.env.example` — เปิด `REGIME_ENFORCEMENT=filter_chop` และเลิก override `STRATEGY_VERSION` เก่า
- `src/analysis/gold_ai_context.py` — อุดช่องโหว่ `filter_chop` และเพิ่ม `min_sl_atr_floor` ให้ `micro_*`
- `src/execution/ai_trader_bridge.py` — เพิ่ม `_capture_entry_market_guards`, `_check_regime_enforcement`, ATR SL Floor และ Counter-H1 0.5x Risk Scaling
- `.agents/skills/xauusd-ai-trader-workflow/SKILL.md` — อัปเดตกฎ `v20261208-1`
- `tests/test_v20261208_guards.py` — Unit Test ครอบคลุมเกราะป้องกันใหม่ทั้งหมด

---

## ผลการตรวจสอบ / ทดสอบ (Verification)
- รันชุดทดสอบ Gold และเกราะป้องกันใหม่ทั้งหมดผ่าน 100% (`pytest`)
- ตรวจสอบ `python -m src.execution.ai_trader_settings_cli preflight --asset XAU` ผ่านพร้อมใช้งาน
