# เอกสารอธิบายสถาปัตยกรรมและวิธีวิเคราะห์ของระบบ AI Trader XAU/USD (Mode 2)

> **วัตถุประสงค์ของเอกสารนี้:** อธิบายการทำงานจริงทั้งหมดของระบบ **XAU/USD Autonomous AI Trader (Mode 2)** ในโปรเจกต์ `Auto_Trade` อย่างละเอียด ตั้งแต่การดึงข้อมูลแท่งเทียน, วิธีที่ AI "มองเห็น" ราคาและกราฟ, อัลกอริทึมวิเคราะห์โครงสร้างตลาด (Demand/Supply, Fibonacci, Market Structure, Momentum), กลยุทธ์การเข้าออเดอร์แบบ Limit-First, ด่านคุมความเสี่ยงเหล็ก (Hard Risk Gate), ไปจนถึงระบบเรดาร์เฝ้าระวังอัตโนมัติ (20s Watchdog) เพื่อให้นำไปปรึกษา วิจารณ์ หรือพัฒนาต่อยอดร่วมกับ AI ตัวอื่นได้อย่างครบถ้วน

---

## 1. ภาพรวมสถาปัตยกรรมระบบ (Hybrid 3-Layer Event-Driven Architecture)

ระบบนี้**ไม่ได้ใช้ EA กฎตายตัวเพียงอย่างเดียว** และ**ไม่ได้ปล่อยให้ LLM คิดหรือกะราคาเองแบบลอยๆ** แต่แบ่งการทำงานออกเป็น 3 ชั้นที่ทำงานประสานกันแบบ Event-Driven บนเครื่อง Local (Windows + MetaTrader 5 Exness):

1. **ชั้นที่ 1 — Quantitative Data, Structure & Watchdog Engine (Python + MT5 IPC)**
   - ดึงราคา Tick สด (`Bid/Ask/Spread`) และแท่งเทียน OHLCV หลาย Timeframe จาก MetaTrader 5 โดยตรง
   - คำนวณโครงสร้างตลาดทั้งหมดด้วยคณิตศาสตร์ที่ไร้ Look-ahead Bias (Demand/Supply, S/R Role Reversal, ZigZag Fibonacci, BOS/CHoCH, ATR, ความเร็วแท่งเทียน)
   - รัน **Watchdog Radar ทุก 20 วินาที** ด้วย Python ล้วน (**ใช้ 0 AI Token ระหว่างรอ**) เพื่อล็อก Break-Even +1.0R, ชัก Pending Limit หนีภัยฉุกเฉิน, และ "ปลุก AI" เฉพาะเมื่อเกิดเหตุการณ์สำคัญ
2. **ชั้นที่ 2 — AI Trader Brain (LLM Agent)**
   - ตื่นขึ้นมาอ่านข้อมูล **JSON Context** (และเปิดดู **รูปกราฟที่เรนเดอร์ให้** เฉพาะจังหวะสำคัญ)
   - ตัดสินใจเชิงกลยุทธ์อย่างอิสระ: วาง `Pending Limit`, ยิง `Market Order`, ปรับ `SL/TP`, ยกเลิก `Limit`, ปิดไม้หนีภัย, หรือรอจบแท่ง M5
   - สั่งงานผ่าน CLI Bridge (`src/execution/ai_trader_bridge.py`)
3. **ชั้นที่ 3 — Hard Risk Gate (Code-Level Enforcement)**
   - ด่านตรวจสอบในโค้ด Python ก่อนคำสั่งจะถูกส่งไปยังโบรกเกอร์ MT5
   - บังคับล็อก Lot Size, Symbol Whitelist, Single-Position (สูงสุด 1 ไม้), Hard SL (`$2.00–$8.00`), Minimum R:R (`>= 1.50`), Spread (`<= $0.40`), และ News/Rollover Blackout — **หาก AI สั่งผิดกฎแม้แต่ข้อเดียว โค้ดจะบล็อกคำสั่งทันที**

---

## 2. AI "มองเห็น" ราคา แท่งเทียน และกราฟได้อย่างไร?

AI รับรู้สภาพตลาดผ่าน **2 ช่องทางหลัก** (ตัวเลขแม่นยำ 100% จาก JSON + ภาพกราฟสำหรับตรวจทรงตลาด):

### 2.1 การดึงข้อมูลสดจาก MetaTrader 5 (`src/data/mt5_adapter.py`)
- เชื่อมต่อ MT5 Terminal ผ่าน Python IPC (`MetaTrader5` library)
- ดึงราคา Quote สด (`Bid`, `Ask`, `Spread`) และดึงแท่งเทียน OHLCV (`mt5.copy_rates_from_pos`) 4 กรอบเวลาพร้อมกัน:
  - **M5:** 100–120 แท่ง (ใช้จับจังหวะเข้า, ตรวจความเร็วแท่งเทียน, หาโซนย่อย M5)
  - **M15:** 140–200 แท่ง (กรอบเวลาหลักสำหรับ Demand/Supply, ATR, ZigZag Fibonacci, Market Structure)
  - **H1:** 60–120 แท่ง (กรอบใหญ่สำหรับ Macro Trend, H1 Demand/Supply, H1 Role Reversal)
  - **D1:** 100 แท่ง (ใช้หา Daily S/R สำหรับคำนวณ Headroom และ Macro Role Reversal)
- **การแยกแท่งปิดแล้ว vs แท่งสด (`is_confirmed`):**
  - แท่งสุดท้าย (`index = total - 1`) จะถูกติดธง `is_confirmed = False` (แท่งกำลังวิ่ง)
  - แท่งก่อนหน้าทั้งหมดติดธง `is_confirmed = True` (แท่งปิดสมบูรณ์แล้ว)
  - ระบบใช้ **แท่งปิดแล้ว** ในการสร้างโซน/สวิง/ยืนยันสัญญาณ (ป้องกัน Look-ahead Bias และไส้เทียนหลอก) แต่ใช้ **แท่งสด** ร่วมด้วยในการตรวจจับอันตรายแบบ Real-time (เช่น แท่งทุบมีดตก หรือ Volatility Spike)

### 2.2 การส่งข้อมูลแท่งเทียนแบบตัวเลขให้ AI อ่าน (`raw_candles` ใน JSON)
ฟังก์ชัน `summarize_candles()` (`src/analysis/gold_ai_context.py`) แปลงแท่งเทียนดิบเป็น JSON Array ที่กระชับและมีข้อมูล Price Action ครบทุกมิติ ส่งให้ AI 3 กรอบเวลา:
- **`H1_last_8`:** 8 แท่งล่าสุด (เทียบ ATR อ้างอิง `2.0x ATR15`)
- **`M15_last_15`:** 15 แท่งล่าสุด (เทียบ ATR อ้างอิง `1.0x ATR15`)
- **`M5_last_18`:** 18 แท่งล่าสุด (เทียบ ATR อ้างอิง `0.6x ATR15`)

**โครงสร้างข้อมูลของแท่งเทียนแต่ละแท่งที่ AI เห็น:**
```json
{
  "bkk_time": "2026-12-01 21:15",
  "open": 2652.10,
  "high": 2655.40,
  "low": 2650.80,
  "close": 2654.90,
  "dir": "BULL",
  "body_usd": 2.80,
  "range_usd": 4.60,
  "upper_wick_pct": 10.9,
  "lower_wick_pct": 28.3,
  "range_x_atr": 1.15,
  "confirmed": true
}
```
ทำให้ AI อ่านลักษณะแท่งเทียนได้ทันทีโดยไม่ต้องเดา เช่น Pin Bar / Rejection Wick (ดูจาก `lower_wick_pct` / `upper_wick_pct`), แท่งตัน Marubozu (ดูจาก `body_usd` เทียบ `range_usd`), หรือแท่งกระชากผิดปกติ (ดูจาก `range_x_atr`)

### 2.3 การ "มองเห็น" กราฟด้วยตา (Visual Chart Renderer — `render_gold_ai_chart`)
ระบบสามารถเรนเดอร์ภาพกราฟ TradingView-style Dark Mode ด้วย `matplotlib` (`16 x 7.2 นิ้ว`, 130 DPI) แบ่งเป็น **2 พาเนลคู่กัน**:
- **ฝั่งซ้าย:** กราฟ **M15 (80 แท่งล่าสุด)** แสดงโครงสร้างหลัก + โซน M15/H1
- **ฝั่งขวา:** กราฟ **M5 (40 แท่งล่าสุด)** แสดงจังหวะเข้า + โซนย่อย M5 ซ้อนกับโซนหลัก
- **องค์ประกอบที่วาดลงบนกราฟ:**
  1. แท่งเทียน OHLC เขียว/แดง (`#089981` / `#f23645`)
  2. เส้นค่าเฉลี่ยเคลื่อนที่ **EMA 15 (เส้นประสีเหลือง)** และ **MA 50 (เส้นทึบสีฟ้า)** (คำนวณจากข้อมูลเต็มก่อนตัดช่วงแสดงผล)
  3. กล่อง **Demand (สีเขียว)** และ **Supply (สีแดง)** สูงสุดฝั่งละ 3 โซน แบบ **Base-Anchored** (เริ่มวาดจากแท่งเวลาที่เกิด Base จริง ไม่ลากยาวเต็มหน้าจอ)
  4. เส้นประสีทอง **Fibonacci 65% OTE** (ทั้งฝั่ง Buy และ Sell หากอยู่ในช่วงราคาของกราฟ)
  5. เส้นราคาปัจจุบัน + เส้นแผนเทรด **Entry (น้ำเงิน), SL (แดง), TP (เขียว)** (เมื่อมีการวางแผนหรือจ่อ Limit)
- **กฎเหล็กการใช้ภาพ (Token-Saving & Anti-Hallucination):**
  - รอบตรวจปกติ: AI อ่านเฉพาะ JSON (ไม่วาด/ไม่เปิดรูป เพื่อประหยัด Token)
  - เปิดดูรูปกราฟ (`read_file`) และค้นข่าวเว็บ (`search_web`) เฉพาะเมื่อราคาจ่อโซน (`ZONE_PROXIMITY`, `M5_ZONE_PROXIMITY`), ราคาจ่อชน Limit (`LIMIT_APPROACHING`), หรือแท่ง M5 กระชากแรง (`>= 1.5x ATR`)
  - **ใช้รูปกราฟเพื่อสกรีนทรง Sideway / Chop เท่านั้น ห้ามกะตัวเลขราคาจากรูปภาพ ต้องใช้ตัวเลขจาก JSON 100%**

### 2.4 ข้อมูลประกอบอื่นๆ ใน Context JSON ที่ AI เห็นทุกรอบ
นอกจากแท่งเทียนและกราฟแล้ว `build_gold_ai_context()` ยังส่งข้อมูลอีก 5 หมวดให้ AI:
1. **`regime` (Quantitative Market Regime — Advisory Only):** คำนวณเฉพาะจากแท่งที่ปิดแล้ว (`is_confirmed = True`) ได้แก่ `adx_m15`, `adx_h1`, `chop_m15`, `ema15_slope_x_atr` (ต่อ 5 แท่ง), `atr_percentile_100` (เทียบ 100 แท่ง M15 ล่าสุด) และป้าย `regime_label` (`TREND` / `RANGE_CHOP` / `TRANSITION`) พร้อมคำอธิบายสั้น (โหมดปัจจุบัน `regime_enforcement = "off"` ไม่บล็อกออเดอร์)
2. **`market_snapshot`:** ราคาปัจจุบัน, `spread_usd`, `atr_15m` (ATR 14 บน M15), `live_5m_bar_range`, `intraday_high` / `intraday_low` (ย้อนหลัง 8 ชม. / 32 แท่ง M15), และระยะพื้นที่วิ่ง **`upside_headroom` / `downside_headroom`** (ทั้งหน่วย USD และ xATR)
3. **`safety_guards`:** สถานะ `can_open_new_trade`, ข่าวกล่องแดง (`news_blackout`), ช่วงพักตลาด (`rollover_blackout`), สเปรด (`spread_guard`), ความผันผวนกระชาก (`volatility_spike`), และค่า Hard Rules
4. **`session_and_trend`:** เซสชันตลาดปัจจุบันแบบ DST-Aware (Sydney, Tokyo, London, New York, London×NY Peak Overlap) + แนวโน้ม M15/H1 + โครงสร้าง BOS/CHoCH
5. **`portfolio_state`:** ข้อมูลบัญชี MT5, ออเดอร์ทองคำที่เปิดอยู่พร้อมคำนวณ **`floating_r_multiple`**, **`mfe_r`**, **`mae_r`** สด, รายการ Pending Limit ที่ค้างอยู่, และ **ประวัติ 5 ไม้ล่าสุดที่ปิดไปแล้ว** (ดึงจาก SQLite `trade_history`) เพื่อให้ AI ตระหนักรู้ถึงผลเทรดล่าสุดของตัวเอง

---

## 3. วิธีการวิเคราะห์ทางเทคนิคและโครงสร้างตลาด (Quantitative Analysis Engines)

> **กฎการออกแบบเฉพาะของระบบนี้:** ระบบนี้ **ไม่ใช้ตรรกะ Order Block (OB)** โดยเด็ดขาด แต่เน้น **Demand & Supply Base Structure, S/R Role Reversal, Multi-Swing ZigZag Fibonacci, และ Price Action Momentum**

### 3.1 การวิเคราะห์แนวโน้มและโครงสร้างตลาด (Trend & Market Structure)
- **M15 Trend (`gold_strategy.py`):**
  - `BULLISH` เมื่อ `EMA(15) > SMA(50)` | `BEARISH` เมื่อ `EMA(15) < SMA(50)`
- **H1 Trend:**
  - `BULLISH` เมื่อ `Current Price > H1 EMA(50) + 0.5x ATR(15m)`
  - `BEARISH` เมื่อ `Current Price < H1 EMA(50) - 0.5x ATR(15m)`
  - นอกเหนือจากนี้เป็น `NEUTRAL`
- **Strong Macro Trend:** เมื่อทั้ง H1 และ M15 ชี้ทิศทางเดียวกัน (`strong_bull` / `strong_bear`) → ระบบจะ **บล็อกการวาง Blind Limit สวนเทรนด์หลัก** ทันที (ต้องรอแท่งปิดยืนยันการกลับตัวเท่านั้น)
- **Zero-Look-Ahead Market Structure (`src/analysis/swings.py`):**
  - ใช้ Pivot Fractal `n=3` (แท่งซ้าย 3 แท่ง, ขวา 3 แท่ง — ยืนยันเมื่อแท่ง `i+3` ปิดแล้วเท่านั้น) บนทั้ง M15 และ H1
  - ระบุรูปแบบ `HH/HL` (Bullish), `LH/LL` (Bearish), หรือ `MIXED`
  - ตรวจจับการเบรกโครงสร้างแบบ Real-time จากราคาปิดล่าสุดเทียบ `last_sh` / `last_sl`:
    - `BOS_BULL` / `BOS_BEAR` (Break of Structure ไปตามเทรนด์)
    - `CHOCH_BULL` / `CHOCH_BEAR` (Change of Character เปลี่ยนโครงสร้าง)
  - หากเกิด `M15 CHOCH_BEAR` → บล็อก Blind Buy Limit ทันที | หากเกิด `M15 CHOCH_BULL` → บล็อก Blind Sell Limit ทันที

### 3.2 การหาโซน Demand & Supply (`detect_demand_supply_zones`)
สแกนบน 3 กรอบเวลา (**H1, M15, และ M5**) โดยหา 4 แพตเทิร์น:
- **Demand:** `DBR` (Drop-Base-Rally) และ `RBR` (Rally-Base-Rally)
- **Supply:** `RBD` (Rally-Base-Drop) และ `DBD` (Drop-Base-Drop)

**ขั้นตอนอัลกอริทึม:**
1. **Impulse Departure:** แท่งพุ่งออกจากฐานต้องมีขนาดเนื้อเทียน **`>= 1.5x avg_body`** (เฉลี่ย 40 แท่งล่าสุด) และปิดพ้นขอบบน/ล่างของ Base
2. **Base Detection (1–4 แท่ง):** ย้อนหลังก่อนแท่ง Impulse เพื่อรวบรวมแท่งพักตัว 1–4 แท่ง ที่มี `body <= 1.25x avg_body` และ `range <= 1.8x ATR` โดยความกว้างรวมของกลุ่ม Base ต้องไม่เกิน `2.2x ATR` (ถ้ากว้างเกินจะถอยมาใช้แท่งสุดท้ายแท่งเดียว)
3. **Edge-Anchored Clamping (`clamp_zone_size`):** ป้องกันกล่องบวมโดยบีบความกว้างไม่ให้เกิน **`1.5x ATR`** (สำหรับ M5 จำกัดที่ **`1.0x ATR`**) แต่ **ตรึงขอบนอกที่ใช้เป็นจุดอ้างอิง SL ไว้คงเดิม** (Demand ตรึง `zone_low`, Supply ตรึง `zone_high`)
4. **Sequential Lifecycle & Permanent Invalidation (No Zombie Zones):**
   - ไล่ตรวจสอบทุกแท่งหลังเกิดโซน หากมีแท่งใด **ปิดทะลุขอบ** (`close < zone_low` สำหรับ Demand หรือ `close > zone_high` สำหรับ Supply) โซนนั้นจะถูก **ทำลายถาวรทันที**
   - นับจำนวนครั้งที่ลงมาทดสอบ (`retest_count`): `0` = `FRESH`, `1–2` = `TESTED`, `3` = `AGED` (เกิน 3 ครั้งตัดทิ้ง)
   - สำหรับโซนย่อย **M5**: คัดเฉพาะโซนสดใหม่ `retest_count == 0` และยังไม่แตกเท่านั้น
5. **Multi-Timeframe Zone Fusion (`combine_overlapping_zones`):**
   - รวมโซน M15 Demand/Supply + H1 Demand/Supply + M15 S/R ที่ทับซ้อนหรืออยู่ห่างกัน `<= 0.25x ATR` เป็นก้อน Confluence เดียว (เพดานความกว้างหลังรวม `2.0x ATR`)

### 3.3 Support / Resistance & H1/Daily Role Reversal (`src/analysis/zones.py`)
- สร้างโซน S/R จาก Pivot Fractal (`n=4` บน M15, `n=3` บน H1 และ D1) ความกว้าง `0.35–0.40x ATR`
- **Role Reversal:** หากแนวต้านถูกปิดทะลุขึ้นเกิน `0.4x ATR` และไม่โดนทุบกลับลงมาต่ำกว่าเดิม จะเปลี่ยนสถานะเป็น `is_role_reversed = True` (แนวต้านเก่ากลายเป็นแนวรับใหม่ และกลับกัน)
- โซน Demand/Supply ที่ซ้อนทับกับ **H1/D1 Role Reversal** (ภายใน `±0.25x ATR`) จะได้รับสถานะ `is_h1_role_reversal = True` ซึ่งปลดล็อกให้วาง Limit ใน Tier 3 ได้

### 3.4 Direction-Aware Multi-Swing ZigZag Fibonacci (`detect_zigzag_pivots`)
- อิงตรรกะจาก PineScript V3 ZigZag บนแท่ง M15 (Confirmed Swings เท่านั้น ไม่มี Repaint):
  - ค่าหลัก: `pivot_legs = 10`, `min_deviation_pct = 1.0%` (หากได้ Pivot น้อยกว่า 2 จุด จะ Fallback เป็น `pivot_legs = 6`, `min_deviation_pct = 0.7%`)
- คำนวณแยก 2 ระดับและแยกทิศทาง:
  - **Minor Swing:** สวิงล่าสุดที่ยืนยันแล้วขนาด `>= 2.0x ATR` (แยกฝั่ง `UP` สำหรับหา Buy Discount และฝั่ง `DOWN` สำหรับหา Sell Premium)
  - **Major Swing:** ระยะระหว่าง Pivot High สูงสุดกับ Pivot Low ต่ำสุด ขนาด `>= 4.0x ATR`
  - เก็บประวัติ 3 สวิงล่าสุด (`fibo_history`) ให้ AI ตรวจสอบย้อนหลังได้
- ระดับ Fibonacci ที่คำนวณ: `23.6%`, `38.2%`, `50.0%`, `61.8%`, **`65.0% (OTE — Optimal Trade Entry)`**, `78.6%`
- **การจัดระดับ Fibo Confluence รายโซน (`check_fibo_confluence`):**
  1. **Double Confluence (⭐⭐):** โซนซ้อนทับ Golden Zone ของทั้ง **Major และ Minor Swing** พร้อมกัน
  2. **Tier `GOLDEN_ZONE`:** โซนซ้อนทับช่วง **61.8% – 78.6%**
  3. **Tier `TREND_PULLBACK`:** โซนซ้อนทับช่วง **38.2% – 61.8%** (ครอบคลุมแนว 38.2% และ 50.0%)
  4. **Tier `NONE`:** โซนตื้นกว่า 38.2% (เช่น เหนือ 23.6%) หรือหลุดลึกเกิน 78.6%

### 3.5 การวัดความเร็วแท่งเทียนและตัวกรองมีดตก (`_evaluate_approach_momentum`)
ก่อนวาง Limit ระบบจะวัดแรงปะทะของแท่ง M5 ล่าสุด 2–3 แท่ง (`m5_atr = max(curr_atr * 0.60, 0.80)`):
- ติดสถานะ **`FAST_IMPULSE_WAIT`** (ห้ามวาง Limit ขวางมีดตก/จรวดพุ่ง) เมื่อเข้าเงื่อนไขใดข้อหนึ่ง:
  1. แท่ง M5 ใน 2 แท่งล่าสุด มี `range >= 1.50x M5_ATR` **และ** เนื้อเทียน `body / range >= 65%`
  2. ระยะวิ่งสะสม 3 แท่ง M5 ล่าสุด `>= 1.80x ATR(15m)` (กรณีเป็นสีเดียวกันทั้ง 3 แท่ง) หรือ `>= 2.30x ATR(15m)` (ไม่จำกัดสี)
- หากไม่เข้าเงื่อนไขข้างต้น จะได้สถานะ **`SAFE_TO_LIMIT`**

### 3.6 การตรวจจับ Trading Session (`detect_trading_session`)
คำนวณเวลาอัตโนมัติแบบ **DST-Aware** (สลับหน้าร้อน/หน้าหนาวของ London & New York อัตโนมัติ) พร้อมแสดงเวลาไทย (BKK UTC+7):
- **PEAK_OVERLAP:** London × New York เปิดพร้อมกัน (สภาพคล่องและแรงวิ่งสูงสุด)
- **HIGH:** London หรือ New York เปิดอยู่
- **LOW_MODERATE:** Sydney / Tokyo (เอเชีย — ระวัง Sideway กรอบแคบ)
- **OFF_HOURS:** ช่วงพักตลาด/Rollover

---

## 4. กลยุทธ์การตัดสินใจและวางคำสั่ง (Limit-First Execution Matrix)

ธรรมชาติของทองคำ `XAU/USD` เมื่อแตะโซนสถาบันมักดีดตัว `$5–$8` ทันที หากนั่งรอแท่ง M5 ปิดยืนยันหลายชั้น ต้นทุนจะแพงจนระยะ SL เกินเพดาน `$8.00` ระบบจึงใช้กลยุทธ์ **Limit-First Immediate Execution**:

### 4.1 ลำดับการตัดสินใจเมื่อ `can_open_new_trade == true`
1. **กรณี `FAST_IMPULSE_WAIT` (มีดตก / จรวดพุ่งแรง):**
   - ห้ามวาง Limit ขวางทางเด็ดขาด → สั่งรันเรดาร์เกียร์ 3 (`--sync-next-m5`) เพื่อรอให้จบแท่ง M5 ปัจจุบัน (1–5 นาที) แล้วประเมินใหม่เมื่อแรงกระชากชะลอตัว
2. **กรณี `SAFE_TO_LIMIT` (ความเร็วแท่ง M5 ปกติ):**
   - **ถ้าราคาเข้ามาอยู่ในโซนแล้ว** (SL อยู่ในช่วง `$2.00–$8.00`, `R:R >= 1.50`, ไม่สวนเทรนด์) → ยิง **`place-market`** ทันที (ไม่รอให้ราคาย้อนกลับมาชน Limit จนพลาด TP)
   - **ถ้าราคายังไม่ถึงโซน** → วาง **`place-limit`** ดักล่วงหน้าตามตัวเลือกที่ระบบคำนวณไว้ให้ใน `limit_entry_candidates`

### 4.2 ระบบคัดกรอง Limit 4 ระดับ (4-Tier Fibo-Guarded Selection)
ระบบจะคำนวณ `buy_limit_zone` และ `sell_limit_zone` โดยเรียงลำดับความสำคัญดังนี้:
- **Tier 1 (`GOLDEN_ZONE_CONFLUENCE`):** โซนใกล้สุดซ้อนทับ Fibo 61.8%–78.6% → วาง Limit ที่ **`fibo_650` (OTE)** (ถ้าไม่อยู่ในโซนจะถอยไป `61.8%` หรือ `overlap_mid`)
- **Tier 2 (`NEARBY_GOLDEN_ZONE_SHIFT`):** โซนใกล้สุดไม่ซ้อนทับ แต่มีโซนอื่นในระยะ `<= max(1.5x ATR, $10.00)` ที่ซ้อนทับ Golden Zone และผ่าน Hard Gate → ย้าย Limit ไปดักที่โซนนั้นแทน
- **Tier 3 (`TREND_PULLBACK_FIBO` / `H1_ROLE_REVERSAL`):** โซนซ้อนทับ Fibo 38.2%–61.8% หรือเป็นแนว H1 Role Reversal → วาง Limit ที่ `50.0%` / `38.2%` หรือลึก 35% เข้าไปในโซน
- **Tier 4 (`NO_FIBO_SUPPORT` — บล็อก Blind Limit):** โซนตื้นลอยกลางอากาศ (เหนือ 38.2% และไม่ใช่ H1 Role Reversal) → ติด `passes_hard_gate = false` **ห้ามวาง Blind Limit** ต้องรอแท่งเทียนปิดยืนยันการกลับตัวเท่านั้น

### 4.3 รูปแบบการเข้า 3 ท่า (Entry Candidates)
1. **ท่าที่ 1 — Zone Limit (`buy_limit_zone` / `sell_limit_zone`):** สำหรับโซน M15/H1 ขนาดปกติ (จุดเข้าไม่ลึกเกินไป)
2. **ท่าที่ 2 — Micro-Structure Limit (`micro_buy_limit` / `micro_sell_limit`):** เมื่อโซน H1/M15 กว้างเกิน `$7.50` หรือจุดเข้าลึกห่างราคาปัจจุบันเกิน `$6.50` แต่ราคาสร้างฐาน M5 ย่อย (ดู Low/High ย้อนหลัง 8 แท่ง M5) ในโซนแล้ว → วาง Limit ดักย่อ 55% ของฐานย่อย โดยวาง SL ใต้/เหนือฐาน M5 ในงบ `<= $8.00`
3. **ท่าที่ 3 — M5 Sub-Structure Limit (`m5_buy_limit_zone` / `m5_sell_limit_zone`):** เมื่อกรอบ M15 กว้างมากและเกิดโซนย่อย M5 สดใหม่ (`retest_count == 0`) ที่มีพื้นที่วิ่ง (Headroom) เพียงพอ → ดักที่กึ่งกลางโซน M5 (`50%` ของโซน ซึ่งผ่านการ Backtest แล้วว่า PF 1.52 สูงกว่า 70% ที่ได้ PF 1.28)

### 4.4 การคำนวณ SL และ TP
- **Stop Loss:** วางนอกขอบโซน + `moat` buffer:
  - โซนหลัก M15/H1: `moat = clamp(0.18x ATR, $0.80 – $1.80)`
  - โซน Micro / M5: `moat = clamp(0.14x ATR, $0.80 – $1.50)`
  - **ฝั่ง SELL บวก `live_spread` เพิ่มที่ SL** (เพราะออเดอร์ SELL ปิดด้วยราคา Ask)
  - หากโซนกว้างจนจุดเข้าถูกบีบให้หลุดแนว Fibo เกิน `$2.50` เพื่อคุม `SL <= $8.00` ระบบจะปฏิเสธ (`clamped_to_sl_cap = True`) และแนะนำให้รอท่า Micro-Limit แทน
- **Take Profit:** ใช้หลัก **Front-Running** วางดักก่อนถึงโซนฝั่งตรงข้าม (หักออก `min(0.25x ATR, $1.50)` สำหรับโซนหลัก หรือ `min(0.20x ATR, $1.20)` สำหรับ M5) หรือคำนวณเป้าที่ `2.0R–2.2R` (เลือกตัวที่ใกล้กว่าเพื่อการันตีโอกาสชนเป้า)

---

## 5. ด่านคุมความเสี่ยงเหล็ก (`Hard Risk Gate` — บังคับในโค้ด 100%)

ทุกคำสั่ง `place-market`, `place-limit`, `modify-sltp` ต้องผ่าน `validate_ai_gold_order()` ใน `src/execution/ai_trader_bridge.py` ก่อนถึง MT5:

| กฎความปลอดภัย | ค่ามาตรฐานปัจจุบัน | รายละเอียดการบังคับใช้ |
| :--- | :--- | :--- |
| **Account, Symbol & Risk-Based Lot** | Cent `#160219615` → `XAUUSDc` (`2.81%` risk, cap **`0.24` Lot**)<br>Demo `#434552387` → `XAUUSDm` (cap **`0.01` Lot**) | คำนวณ Lot อัตโนมัติจาก `(balance × risk_pct) / (sl_usd × value_per_usd_per_lot)` โดยดึง `symbol_info` สดจาก MT5 และปัดลงตาม `volume_step` (AI ไม่มีสิทธิ์ส่ง Lot เอง; ปฏิเสธทันทีหาก Balance ต่ำเกิน `volume_min` หรือดึง `symbol_info` ไม่ได้) |
| **Single-Position Guard** | สูงสุด **1 ไม้** | ห้ามเปิดซ้อน ห้าม Hedge (Buy ชน Sell) และมี Pending Limit ได้ทีละ 1 ใบ (ใบใหม่จะยกเลิกใบเก่าอัตโนมัติ) |
| **Hard Stop Loss** | **`$2.00 – $8.00 USD`** | บังคับต้องมี SL > 0 ทุกไม้, ห้ามแคบกว่า `$2.00` (กันโดน Noise กวาด), ห้ามกว้างเกิน `$8.00`, ห้ามลบหรือขยาย SL เกิน `$8.00` |
| **Minimum R:R** | **`>= 1.50`** | หากอัตราส่วนกำไรต่อความเสี่ยงต่ำกว่า 1.50 ปฏิเสธทันที |
| **Spread Guard** | **`<= $0.40 USD`** | หากสเปรดโบรกเกอร์ถ่างเกิน `$0.40` บล็อกการเข้าและชัก Limit หนี |
| **Post-+1R CLI Hard Gates** | `close-partial` / `trail-sl` (AI เรียกเองเท่านั้น) | `close-partial` ต้องเหลือ Lot `>= volume_min`; `trail-sl` ขยับ SL ได้เฉพาะทางกำไรและต้องห่างราคาปัจจุบัน `>= Spread + $0.15`; บังคับ `--reason` ทุกครั้ง |
| **News Blackout Guard** | **`-30 นาที` ถึง `+45 นาที`** | ดึงปฏิทินข่าว **ForexFactory Live JSON** (Cache 2 ชม.) บล็อกข่าวกล่องแดง (High Impact) USD; หากดึงเว็บไม่ได้ ใช้ตาราง Fallback DST-Aware (08:30 ET, 10:00 ET, 14:00 ET) |
| **Rollover & Weekend** | **16:30 – 18:15 ET** (ทุกวัน) + เสาร์-อาทิตย์ | บล็อกช่วงปิดตลาดประจำวันและสุดสัปดาห์ ป้องกันสเปรดถ่างและ Gap |
| **Dead Man's Switch TTL** | **15 นาที** (จำกัด 5–30 นาที) | Pending Limit ทุกใบมีวันหมดอายุบนโบรกเกอร์ ต่ออายุได้สูงสุด **5 รอบ** ป้องกันออเดอร์ค้างตายถ้าเครื่องหรือเน็ตหลุด |

---

## 6. ระบบเฝ้าระวังและเรดาร์ปลุก AI อัตโนมัติ (20s Event-Driven Watchdog)

หลังจาก AI ตัดสินใจในแต่ละรอบเสร็จ ระบบจะรัน `wait-for-trigger` (`src/execution/ai_trader_bridge.py`) วนลูปใน Python ทุก **20 วินาที** โดย **ไม่เสีย AI Token เลย**

### 6.1 งานคุ้มกันอัตโนมัติใน Python ทุก 20 วินาที (Watchdog — ไม่เปิดออเดอร์เอง)
1. **Live MFE/MAE Tracking (`update_open_position_excursions`):**
   - ติดตาม `floating_r_multiple`, `mfe_r`, `mae_r` ของไม้ที่เปิดอยู่ทุกรอบ 20 วินาที และบันทึกลงตาราง `open_position_telemetry` **เฉพาะเมื่อค่าเปลี่ยนจริง (`>= 0.01R`)** เพื่อลด Disk I/O
2. **Auto Break-Even `+1.0R` (`src/analysis/gold_position_manager.py`):**
   - เมื่อไม้ที่ถืออยู่มีกำไรลอยตัวถึง **`>= +1.0R`** ระบบจะย้าย SL มาบังหน้าทุนที่ **`Entry ± (Live Spread + $0.15)`** อัตโนมัติ (Risk-Free Trade) — ยังคงพฤติกรรมนี้ 100% โดยไม่ตั้ง Partial/Trailing เป็นกฎอัตโนมัติ
   - มี Fallback กรณีไม้เปิดมือที่ไม่มี SL ตั้งต้น จะบังทุนเมื่อกำไรถึง `$9.00` (ขยับมา `Entry ± $0.80`)
3. **Pending Limit Protection (`protect_ai_pending_limits`):**
   - สั่ง **ยกเลิก Limit ฉุกเฉินทันที** หากตรวจพบเหตุการณ์ใดต่อไปนี้:
     - มีไม้เปิดค้างอยู่แล้ว (Single-Position Guard)
     - เข้าสู่ News Blackout / Rollover Blackout / Spread > `$0.40`
     - Volatility Spike (`live_bar_range >= 2.2x ATR`)
     - เจอสัญญาณ Falling Knife / Rocket Surge หรือแท่ง M5 ตันทุบ/พุ่งแรงใกล้จุด Limit (`range >= 1.75x M5_ATR` และ `body >= 70%` ขณะราคาห่าง Limit `<= max(0.55x ATR, $2.50)`)
     - ราคาหลุดแนว SL (โครงสร้างพัง)
     - **ราคาวิ่งถึงเป้า TP โดยไม่เกี่ยวไม้** (ยกเลิกเพื่อไม่ให้รับไม้ช้าหลังจบคลื่นแล้ว)
     - ราคาวิ่งหนีห่างจากจุด Limit เกิน **`2.0x ATR`**
   - หากยังปลอดภัยและเหลืออายุ `< 4 นาที` จะต่ออายุ TTL ให้อีก 15 นาที (ไม่เกิน 5 รอบ)

### 6.2 เงื่อนไขปลุก AI ทันที (Reactive Wakeup Triggers)
Watchdog จะหยุดลูป ส่ง JSON Context ล่าสุด (พร้อมเรนเดอร์รูปกราฟอัตโนมัติในเหตุการณ์สำคัญ) และปลุก AI ทันทีเมื่อเกิด:
1. **`POSITION_CLOSED`:** ไม้ที่ถืออยู่ถูกปิด (TP/SL/BE) → ซิงค์เข้า Trade Journal & Reviewer อัตโนมัติ
2. **`LIMIT_ORDER_FILLED`:** Pending Limit ถูกเกี่ยวเปิดเป็นสถานะจริงแล้ว
3. **`LIMIT_EMERGENCY_CANCELLED` / `LIMIT_EXPIRED_ON_BROKER`:** Limit ถูกชักหนีหรือหมดอายุ
4. **`LIMIT_APPROACHING` (Pre-Fill Inspection):** ราคาวิ่งเข้าใกล้ Pending Limit ในระยะ `<= max(0.35x ATR, $1.50)` → ปลุก AI มาตรวจแท่ง M5 ล่าสุด รูปกราฟ และข่าวด่วนก่อนชนไม้ (ถ้า AI อนุมัติให้รับไม้ต่อ จะส่ง `--guard-ticket <ID>` เพื่อไม่ให้ปลุกซ้ำที่ใบเดิม)
5. **`ZONE_PROXIMITY` / `M5_ZONE_PROXIMITY`:** ราคาเข้าใกล้โซน Demand/Supply M15/H1 (`<= 0.7–0.8x ATR`) หรือโซนย่อย M5 สดใหม่ที่มี Headroom เพียงพอ
6. **`MARKET_MOMENTUM_ALERT`:** ขณะมือเปล่า แท่ง M5 กระชากแรง (`>= 0.95x ATR15`) หรือราคาวิ่งออกจากจุดเริ่มเฝ้า `>= 1.0x ATR`
7. **`OPEN_POSITION_VOLATILITY_ALERT`:** ขณะถือไม้ แท่ง M5 แกว่งแรง `>= 1.6x ATR` → ปลุก AI มาตรวจว่าควรปล่อยรันหรือปิดหนี
8. **`SNIPER_M5_BAR_CHECK` / `HEARTBEAT_TIMEOUT`:** ครบกำหนดเวลารอ (เช่น 1800 วินาที หรือจบแท่ง M5)

### 6.3 เรดาร์ 3 เกียร์ (3-Gear Radar)
- **เกียร์ 1 — Smart Radar (ค่ามาตรฐาน):** `--poll 20 --max-wait 1800 --proximity-atr 0.7 --limit-approach-atr 0.35 --displacement-atr 1.0`
- **เกียร์ 2 — Pre-Fill Approved Guard:** `--poll 20 --max-wait 1800 --proximity-atr 0.7 --guard-ticket <TICKET>` (ใช้หลัง AI ตรวจ `LIMIT_APPROACHING` แล้วอนุมัติให้คง Limit)
- **เกียร์ 3 — Sync Next M5:** `--poll 15 --sync-next-m5` (ใช้เฉพาะตอนติด `FAST_IMPULSE_WAIT` เพื่อรอจบแท่ง M5 ปัจจุบัน)

---

## 7. ระบบบันทึกหลักฐาน, Telemetry และเครื่องมือวิเคราะห์ย้อนหลัง (Audit & Analytics)

- **Strategy Versioning (`STRATEGY_VERSION`):** กำหนดรูปแบบ `vYYYYMMDD-n` (ปัจจุบัน `v20261202-3`) ใน `config/settings.py` เป็น Single Source of Truth แท็กทุกออเดอร์ใน MT5 comment, `order_audit.jsonl`, และ `trade_history`
- **Visual Audit Trail:** ทุกครั้งที่เปิด Market, วาง Limit, หรือปลุกตรวจโซน ระบบจะบันทึกรูปกราฟ `.png` คู่กับไฟล์ `.json` (ราคา, โซน, แผน Entry/SL/TP, เหตุผล AI) ลงใน `screenshots/ai_trader/YYYY-MM-DD/`
- **Per-Trade Telemetry & Post-Exit Tracking:** บันทึกทุกคำสั่งลง `data_store/order_audit.jsonl` และฐานข้อมูล SQLite (`data_store/autotrade.db` ตาราง `trade_history`) ครบทั้ง `strategy_version`, `entry_tier`, `entry_pattern`, `session`, `regime_*`, `sl_usd`, `tp_usd`, `planned_rr`, `lot`, `risk_pct`, `risk_usd`, `mfe_r`, `mae_r`, `be_triggered`, `post_exit_mfe_r` (60 นาทีหลังปิด), และ `ai_entry_reason`
- **Trade Reviewer (`src/analysis/trade_reviewer.py`):** เมื่อปิดไม้ ระบบจะซิงค์ประวัติจาก MT5 มาวิเคราะห์หาสาเหตุการชนะ/แพ้, เติม `post_exit_mfe_r` เมื่อครบ 60 นาที, และสะสมเป็น Playbook ในโฟลเดอร์ `memory/`
- **Reporting & Exit Simulation Scripts (`scripts/`):**
  - `scripts/backfill_trade_metrics.py` — เติมค่า M1/Regime/Version ย้อนหลังแบบ No-Look-Ahead และ Idempotent
  - `scripts/export_journal.py` — ส่งออก `trade_history` เป็น CSV (UTF-8 BOM)
  - `scripts/report_by_group.py` — สรุป `trades / WR% / AvgR / PF / Expectancy` แยกตาม `strategy_version`, `entry_tier`, `entry_pattern`, `session`, `regime_label`, `direction`
  - `scripts/analyze_exits.py` — วิเคราะห์ % ไม้ BE ที่วิ่งต่อถึง TP, distribution ของ `mfe_r`, และจำลองผลรวม R ของ Partial/Trailing เทียบกับกฎเดิม (เตือนเมื่อตัวอย่าง `< 30` ไม้)

---

## 8. สรุปประเด็นที่สามารถนำไปถาม/ขอคำแนะนำจาก AI ตัวอื่นต่อได้

หากนำเอกสารนี้ไปให้ AI ตัวอื่นช่วยวิเคราะห์หรือวิจารณ์ สามารถตั้งคำถามต่อยอดในประเด็นเหล่านี้ได้:
1. **การบริหารไม้หลังล็อก Break-Even (+1.0R):** ปัจจุบันระบบล็อก BE ที่ `+1.0R` แล้วปล่อยวิ่งชน TP (`~2.0R`) ควรเพิ่มระบบ Trailing Stop (เช่น ตาม Swing M5/M15) หรือแบ่งปิดบางส่วน (Partial TP) หรือไม่?
2. **การกรอง Sideway / Chop เชิงตัวเลข:** ปัจจุบันให้ AI ดูรูปกราฟด้วยตาเพื่อกรอง Chop ควรเพิ่มตัวชี้วัดเชิงปริมาณใน JSON เช่น ADX(14), EMA Slope, หรือ Choppiness Index (CHOP) เพื่อช่วยคัดกรองตั้งแต่ชั้น Python หรือไม่?
3. **การปรับจูนเกณฑ์ `FAST_IMPULSE_WAIT` และ `Knife Guard`:** เกณฑ์แท่ง M5 `>= 1.50x M5_ATR` (เนื้อ `>= 65%`) และ Watchdog `>= 1.75x M5_ATR` (เนื้อ `>= 70%`) เหมาะสมกับธรรมชาติความผันผวนของ XAU/USD ในแต่ละ Session (เอเชีย vs ลอนดอน/นิวยอร์ก) หรือควรปรับแบบ Dynamic ตาม Session?
4. **ความเสี่ยงจากข่าวกล่องส้ม (Medium Impact) และข่าวด่วน (Unscheduled Headlines):** ปัจจุบัน News Guard บล็อกเฉพาะกล่องแดง (High Impact) USD ส่วนข่าวด่วนอาศัย Volatility Spike และ AI ค้นเว็บตอน `LIMIT_APPROACHING` มีวิธีอุดช่องโหว่นี้ให้แน่นขึ้นอย่างไร?
5. **การตั้ง SL คงที่ `$2.00–$8.00` กับราคาทองคำที่สูงขึ้น:** หากราคาทองคำขยับสูงขึ้นมากและ ATR(15m) กว้างขึ้น เพดาน `$8.00` อาจทำให้โดนบีบโซนบ่อย ควรปรับเพดาน SL เป็นสัดส่วนของ ATR หรือคงเพดานเป็น USD เพื่อคุม Drawdown พอร์ต Cent?
