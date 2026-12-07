# [2026-12-07] อัปเกรดระบบตรวจจับ Sideway และวาดกรอบบนกราฟ M15 (`v20261207-1`)

## สรุปภาพรวม
ปรับปรุงความแม่นยำในการตรวจจับสภาวะตลาด **Sideway (`RANGE_CHOP`)** ของ AI Trader ทองคำ (XAU/USD) ให้จับช่วงแกว่งออกข้างได้ตรงจุดมากขึ้น ลดการแจ้งเตือนผิดพลาดตอนราคาเบรกหลุดกรอบแรง และเพิ่มการวาดกรอบ Sideway ลงบนภาพกราฟ M15 เพื่อให้ตรวจสอบด้วยตาเปล่าได้ทันที

---

## สิ่งที่เพิ่มเข้ามาใหม่ (Added)
1. **ตรวจจับกรอบ Sideway เชิงโครงสร้าง (`detect_sideway_range`)**
   - นำอัลกอริทึม **Fractal Support & Resistance (`build_sr_zones`)** มาหาแนวรับ–แนวต้านที่ยังไม่แตกบนแท่ง M15 ที่ปิดแล้ว
   - ตรวจเงื่อนไข 4 ชั้น: ความกว้างกรอบ `1.0x–6.0x ATR`, แท่งเทียน 12 แท่งล่าสุดปิดในกรอบ ≥ 75%, ราคาแกว่งแตะทั้งฝั่งบน–ล่างจริง และล็อกจุดเริ่มกรอบตรงแท่งที่เริ่มพักตัว
   - ส่งข้อมูล `sideway_range` (`range_low`, `range_high`, `position_pct`, `position_zone`) เข้า JSON Context ให้ AI ใช้ตัดสินใจ
2. **วาดกรอบ Sideway ลงบนภาพกราฟ M15 (`--chart`)**
   - เมื่อระบบพบ `RANGE_CHOP` จะวาดกล่องเส้นประสีเหลืองอำพันครอบช่วง Sideway บนกราฟ M15 พร้อมป้าย **`SIDEWAY S/R [ราคาต่ำสุด-ราคาสูงสุด] (ตำแหน่ง % ในกรอบ)`**
3. **Unit Test ใหม่**
   - เพิ่มเคสทดสอบการเบรกหลุดกรอบ (`ADX=19.14, CHOP=37.66 -> TRANSITION`) และทดสอบ `detect_sideway_range()`

---

## สิ่งที่แก้ไข/ปรับปรุง (Changed)
1. **แก้เกณฑ์ตัดสิน `RANGE_CHOP` ใน `classify_regime_label`**
   - **เดิม:** `adx_m15 < 20.0 or chop_m15 > 61.8` (มีจุดอ่อนตอนราคาทุบเบรกหลุดกรอบแรงแต่ ADX ยังตอบสนองช้า `< 20` ทำให้ฟ้องผิดว่าเป็น Sideway)
   - **ใหม่:** `chop_m15 > 61.8 or (adx_m15 < 20.0 and chop_m15 >= 50.0)` และยกระดับ `TRANSITION -> RANGE_CHOP` เมื่อราคาติดอยู่ในกรอบ Fractal S/R ที่ยืนยันแล้วร่วมกับ `CHOP >= 52`
   - **ผลลัพธ์จากการเทียบแท่ง M15 จริง 240 แท่งบน MT5:** ลด False Positive เคสเบรกหลุดกรอบลงจาก 50 เหลือ 29 แท่ง (ลดลง 42%)
2. **อัปเดตเวอร์ชันกลยุทธ์และเอกสาร**
   - Bump `STRATEGY_VERSION` จาก `v20261206-1` เป็น **`v20261207-1`**
   - อัปเดตคำอธิบายเกณฑ์ `RANGE_CHOP` ใน Skill Workflow และ `README.md`

---

## ส่วนที่ไม่ได้กระทบ (Unchanged)
- ระบบหาแนวรับ–แนวต้านบนหน้าเว็บ (`src/analysis/zones.py`) **ไม่ได้ถูกแก้ไข** (ถูกเรียกใช้งานแบบอ่านอย่างเดียว)
- ระบบหา Demand/Supply Zone สำหรับเทรด (`src/analysis/gold_strategy.py`) **ไม่ได้ถูกแก้ไข**

---

## ไฟล์ที่เกี่ยวข้อง (Files Modified)
- `src/analysis/regime_math.py` — ปรับเงื่อนไข `classify_regime_label`
- `src/analysis/regime.py` — เพิ่ม `detect_sideway_range` และเชื่อมเข้า `evaluate_gold_regime`
- `src/analysis/gold_ai_context.py` — วาดกล่อง `SIDEWAY S/R` บนกราฟ M15
- `.agents/skills/xauusd-ai-trader-workflow/SKILL.md` — อัปเดตคำอธิบายเกณฑ์ `RANGE_CHOP`
- `config/settings.py` — Bump `strategy_version = "v20261207-1"`
- `README.md` — อัปเดตความสามารถ `v20261207-1`
- `tests/test_phase3_regime.py` — เพิ่ม Unit Test สำหรับเกณฑ์ใหม่และ `detect_sideway_range`

---

## ผลการตรวจสอบ / ทดสอบ (Verification)
- รันชุดทดสอบ Gold ทั้งหมด:
  ```bash
  python -m pytest tests/test_gold_strategy.py tests/test_ai_trader_mode.py tests/test_gold_limit_manager.py tests/test_phase3_regime.py tests/test_phase4_post1r.py tests/test_systemic_breakeven_limit.py -q
  ```
- ผลลัพธ์: **`50 passed` (0 failed)**
