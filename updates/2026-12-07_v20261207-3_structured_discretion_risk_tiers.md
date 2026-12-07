# [2026-12-07] อัปเกรด AI Trader XAU/USD สู่โหมด Structured Discretion, Risk Tier 2%/3% และ Watchdog ล็อกกำไร 2 ระยะ (เวอร์ชัน: v20261207-3)

## สรุปภาพรวม
- ปรับให้ AI Trader ฝั่งทองคำ (Mode 2) มีความยืดหยุ่นแบบ **Structured Discretion** (เหมาะกับโมเดลระดับ `low` เช่น Hydrogen low): มองโซนจาก Python เป็น "ร่างแผน (Draft)" ให้ AI ตรวจเช็กความสะอาดบนกราฟและเลือกปรับ Entry/SL/TP หรือ Skip ได้เองภายใต้ Hard Risk Gate
- เพิ่มระดับความเสี่ยง **2% (Normal) / 3% (A+ High-Conviction)** โดยให้ Python ตรวจเกณฑ์จุดสำคัญ A+ (`GOLDEN_ZONE` / `H1_ROLE_REVERSAL` / `H1_KEY_ZONE` + `R:R >= 2.0`) และลดระดับกลับมาเป็น `2%` อัตโนมัติหากไม่ผ่านเกณฑ์ (ไม่บล็อกไม้ปกติ)
- เพิ่มจุดปลุก Watchdog **`PROFIT_MILESTONE_2R` (`+2.0R`)** และ **`TP_APPROACHING` (`>= 80%` ของระยะ TP)** เพื่อแก้ปัญหา Sideway เกือบ TP แล้วกลับตัว และรองรับการล็อกกำไรใต้ Swing M5 / แบ่งปิด 50% สำหรับไม้ลุ้น TP ไกล

## สิ่งที่เพิ่มเข้ามาใหม่ (Added)
- `config/settings.py` & `.env.example`: เพิ่ม `XAU_HIGH_CONVICTION_RISK_PCT=3.00`, `XAU_HIGH_CONVICTION_MIN_RR=2.00`, `XAU_PROFIT_MILESTONE_2R=2.00`, `XAU_TP_APPROACH_PCT=0.80` และปรับ `STRATEGY_VERSION=v20261207-3`
- `src/execution/ai_trader_bridge.py`:
  - เพิ่ม `--risk-tier normal|high` ใน `place-limit` / `place-market` พร้อมฟังก์ชัน `_resolve_effective_risk_pct()` (ล็อกเพดาน % และ auto-downgrade เป็น `2%` หากไม่ผ่านเกณฑ์ A+)
  - เพิ่ม Watchdog Wakeup `PROFIT_MILESTONE_2R` (`+2.0R`) และ `TP_APPROACHING` (`>= 80%` ของ TP) พร้อม Snapshot กันปลุกซ้ำวินาทีที่ 0 และสั่งวาดกราฟอัตโนมัติ
- `tests/test_risk_tier_and_profit_wakeups.py`: ชุดทดสอบ 5 เคสครอบคลุม Risk Tier 2%/3%, auto-downgrade, และ Watchdog wakeups ใหม่

## สิ่งที่แก้ไข/ปรับปรุง (Changed)
- `.agents/skills/xauusd-ai-trader-workflow/SKILL.md`: ปรับข้อ 1–2 จากกฎบังคับยิงตามสูตรเป็นกรอบตัดสินใจ **Structured Discretion** (Sanity Check โซน Python, Plan A/Plan B/Skip, ตั้ง TP ในกรอบ Sideway 80–90%, เลือก `--risk-tier`, และกฎบริหารกำไร 2 ระยะ)

## ส่วนที่ไม่ได้กระทบ (Unchanged)
- โมดูลหาโซนและโครงสร้างตลาดทั้งหมด (`gold_strategy.py`, `zones.py`, `swings.py`, `regime.py`, `gold_ai_context.py`) — ไม่ได้แก้ไข (0% ความเสี่ยงต่อความแม่นยำของโซนเดิม)
- โหมด 1 (`gold-loop`) และฝั่ง BTC/USD (`btcusd-ai-trader-workflow`)

## ไฟล์ที่เกี่ยวข้อง (Files Modified)
- `config/settings.py` — เพิ่มตัวแปร Risk Tier 3% และ Watchdog milestones + bump `v20261207-3`
- `.env.example` — เพิ่มตัวอย่างค่าตั้งค่าใหม่
- `src/execution/ai_trader_bridge.py` — เพิ่ม `--risk-tier` และ Watchdog `PROFIT_MILESTONE_2R` / `TP_APPROACHING`
- `.agents/skills/xauusd-ai-trader-workflow/SKILL.md` — อัปเกรดกรอบคิดอิสระ + กฎบริหารกำไร 2 ระยะ
- `tests/test_risk_tier_and_profit_wakeups.py` — ชุดทดสอบใหม่

## ผลการตรวจสอบ / ทดสอบ (Verification)
- รัน `pytest -q`: **161 passed** (รวม 5 เทสต์ใหม่, 0 failed)
