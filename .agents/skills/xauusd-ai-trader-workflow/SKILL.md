---
name: xauusd-ai-trader-workflow
description: โหมดที่ 2 (AI Trader Mode) สำหรับทองคำ XAU/USD — มี Step 0 Pre-flight ตรวจความพร้อม/ตั้งค่าเครื่องใหม่อัตโนมัติ และกลยุทธ์ Limit-First ดักโซนทันทีเมื่อไม่ลงแรง รองรับทั้งโซน M15/H1, Micro-Limit และโซนย่อย M5 กลางกรอบกว้าง พร้อม Smart Event-Driven Radar & โหมดประหยัด Token
---

# XAU/USD Autonomous AI Trader Workflow (Mode 2 — Limit-First Immediate Execution & Pre-Fill Radar)

> **ข้อควรระวังก่อนเริ่มใช้งาน (ห้ามเปิดชนกับ `gold-loop` เดิม):**
> ระบบนี้ทำงานแยกอิสระจากโหมดที่ 1 (`gold-loop` / `gold-strategy`) 100% หากก่อนหน้านี้เปิด `gold-loop` ทิ้งไว้ใน Background ให้สั่งหยุด `gold-loop` ก่อนเริ่มโหมด AI Trader เพื่อไม่ให้ทั้งสองระบบแย่งกันวางหรือยกเลิก Limit

---

## Step 0: Pre-flight Check (ตรวจความพร้อมก่อนเริ่ม — ถ้าพร้อมแล้วจะผ่านทันทีใน 1 คำสั่ง)

1. **เลือก Python ที่ใช้รัน:** ถ้ามี `.venv\Scripts\python.exe` ให้ใช้ตัวนั้นแทน `python` ในทุกคำสั่งของโหมดนี้ มิฉะนั้นใช้ `python`
2. **รันคำสั่งตรวจความพร้อม:**
   ```powershell
   python -m src.execution.ai_trader_settings_cli preflight --asset XAU
   ```
3. **ตีความผลลัพธ์:**
   - **ถ้าคำสั่ง Error (`ModuleNotFoundError` / `ImportError`) หรือ `missing_packages` ไม่ว่าง:**
     - หากเครื่องยังไม่มี `python` เลย ให้แจ้งวิธีติดตั้ง Python 3.10+ แล้วหยุดรอ
     - หากขาดแพ็กเกจ ให้ **ถามยืนยันผู้ใช้ 1 ครั้ง** ว่าจะให้สร้าง `.venv` และติดตั้ง `requirements.txt` (`python -m venv .venv` แล้ว `.venv\Scripts\python.exe -m pip install -r requirements.txt`) หรือไม่ เมื่อยืนยันแล้วให้ติดตั้งและรัน `preflight` ซ้ำอีกครั้ง
   - **ถ้า `"ready": true`:** ข้ามไป **ส่วนที่ 0 / ส่วนที่ 1** และเริ่มรัน `context` ได้เลยทันทีโดยไม่ต้องถามอะไรเพิ่ม
   - **ถ้า `"ready": false`:** แก้ไขตามรายการใน `issues` ก่อนเข้าเทรด:
     - `MT5_NOT_CONNECTED` / `MT5_ALGO_TRADING_DISABLED`: แจ้งผู้ใช้ให้เปิดโปรแกรม MetaTrader 5, ล็อกอินพอร์ต, และเปิดปุ่ม **Algo Trading** แล้วรอผู้ใช้ยืนยันเพื่อรัน `preflight` ซ้ำ
     - `ENV_MISSING` / `CENT_ACCOUNT_NOT_WHITELISTED` / `MT5_LOGIN_MISMATCH` / `EXECUTION_DISABLED`: แสดงข้อมูลบัญชี MT5 สดที่ตรวจพบ (`login`, `server`, `currency`, `balance`, `is_demo`) แล้วถามยืนยันสั้นๆ กับผู้ใช้:
       1. ใช้บัญชี MT5 นี้ในการเทรดใช่ไหม และเป็นบัญชี **Demo** หรือ **Cent/Real**?
       2. ยืนยันขนาด Lot / `% Risk` (เช่น Demo `0.01`, Cent `XAU_TARGET_RISK_PCT=2.00`, `XAU_MAX_LOT=0.24`, `XAU_CENT_SYMBOL=XAUUSDc`)
       3. ต้องการเปิดใช้งานส่งคำสั่งเทรดจริง (`EXECUTION_ENABLED=true`, `TRADING_MODE=DEMO` หรือ `LIVE`) เลยหรือไม่?
       - เมื่อผู้ใช้ตอบแล้ว ให้บันทึก `.env` ด้วยคำสั่ง:
         ```powershell
         python -m src.execution.ai_trader_settings_cli set --pair TRADING_MODE=<DEMO|LIVE> --pair EXECUTION_ENABLED=true --pair ...
         ```
         (หากเป็น Cent ให้ตั้ง `MT5_CENT_LOGIN=<login>` และ `XAU_CENT_SYMBOL=<symbol>` ด้วย) แล้วรัน `preflight` ซ้ำจนได้ `"ready": true` ก่อนเริ่มเทรดต่อทันที

---

## 0. แผนภาพผังกระบวนการทำงาน (Limit-First Immediate & Pre-Fill Radar)

```mermaid
flowchart TD
    Start["เริ่มโหมด AI Trader / ตื่นจากเรดาร์: อ่าน JSON Context"] --> CheckMom{"เช็ก safety_guards & approach_momentum"}
    CheckMom -- "SAFE_TO_LIMIT (ไม่ได้พุ่ง/ทุบแรง >= 1.5x ATR)" --> PickLimit{"เลือกรูปแบบ Limit ใน limit_entry_candidates"}
    PickLimit -- "โซนขนาดปกติ (ระยะไม่ลึกเกินไป)" --> ZoneLim["วาง buy_limit_zone / sell_limit_zone (SL คลุมนอกกรอบโซน)"]
    PickLimit -- "โซนใหญ่กว้างเกิน $8 & ราคาสร้างฐาน M5 ในโซนแล้ว" --> MicroLim["วาง micro_buy_limit / micro_sell_limit (SL ใต้ Low/High ย่อย <= $8)"]
    CheckMom -- "FAST_IMPULSE_WAIT (แท่ง M5 ทุบ/พุ่งแรง >= 1.5x ATR)" --> SyncM5["ชะลอรับมีด -> รอจบแท่ง M5 ปัจจุบันด้วย --sync-next-m5 (1-5 นาที)"]

    ZoneLim --> Radar["รันเรดาร์ wait-for-trigger (เฝ้าทุก 20 วินาที + --limit-approach-atr 0.35)"]
    MicroLim --> Radar
    SyncM5 --> Start

    subgraph Python_Watchdog ["งานคุ้มกันอิสระใน Python ทุก 20 วินาที (0 โควตา AI)"]
        Radar --> BE["1. เช็กไม้เปิดค้าง -> ล็อก Break-Even +1.0R อัตโนมัติ"]
        BE --> GuardLimit["2. เช็ก Limit ของ AI -> ชักหนีทันทีถ้าเจอมีดตก / M5 แท่งตันทุบใส่ / สเปรด > $0.40 / ข่าว / โซนแตก"]
        GuardLimit --> CheckWake{"3. เช็กเงื่อนไขปลุก AI ทันที?"}
    end

    CheckWake -- "LIMIT_APPROACHING (<= 0.35x ATR) / ZONE_PROXIMITY / FILLED / CLOSED" --> WakeAI["ปลุก AI ทันที!"]

    subgraph AI_Brain ["สมอง Antigravity AI Trader (เมื่อถูกปลุก LIMIT_APPROACHING)"]
        WakeAI --> PreFillCheck{"ตรวจแท่ง M5 ล่าสุด & ข่าวด่วนก่อนชน Limit"}
        PreFillCheck -- "SAFE_TO_LIMIT / ย่อสวย / ข่าวปกติ" --> KeepLimit["คง Limit รับต้นทุนคมที่สุด -> รันเรดาร์ต่อพร้อม --guard-ticket <TICKET>"]
        PreFillCheck -- "FAST_IMPULSE_WAIT / แท่งตันทุบดิ่ง / ข่าวด่วน" --> CancelLimit["สั่ง cancel-limit ชักออกทันเวลาก่อนโดนลาก!"]
    end

    KeepLimit --> Radar
    CancelLimit --> SyncM5
```

---

## 1. กรอบการตัดสินใจแบบ Limit-First + Structured Discretion (AI ตรวจงาน Python ก่อนเข้า — ไม่แข็งเหมือน EA)

1. **มองโซนจาก Python เป็น "ร่างแผน (Draft)" — AI เป็นเทรดเดอร์ที่ตรวจกราฟและฟันธงเอง:**
   - ธรรมชาติของ `XAU/USD` เวลาแตะโซนสถาบันมักเด้งแรง `$5–$8` ทันที จึงยังคงหลัก **Limit-First** (ไม่นั่งรอยืนยันหลายชั้นจนตกรถ) แต่ **ห้ามหลับหูหลับตายิงตาม JSON ทุกครั้ง**
   - **เช็กลิสต์ 3 ขั้นตอนก่อนส่งคำสั่ง (ออกแบบให้กระชับและแม่นยำ):**
     1. ตรวจ `safety_guards.can_open_new_trade == true` และ `structure_map.approach_momentum`:
        - ถ้า `FAST_IMPULSE_WAIT` (แท่ง M5 ทุบ/พุ่งแรง `>= 1.5x ATR` เนื้อตัน) → ห้ามขวางมีดตก ให้รัน `wait-for-trigger --poll 15 --sync-next-m5`
        - ถ้า `SAFE_TO_LIMIT` → ตรวจดูรูปกราฟ + JSON แล้วเลือกแผนอย่างอิสระภายใต้ Hard Gate (`SL $2.00–$8.00`, `R:R >= 1.50`):
     2. **ตรวจความสะอาดของโซน (Sanity Check) + เลือก Plan A / Plan B / Skip:**
        - **Plan A (ใช้แผนเดิม / เข้าเลย):** โซนสะอาด เทรนด์หรือแรงดีดชัด เสี่ยงตกรถถ้ารอลึก → ถ้าราคาอยู่ในโซนแล้วให้ `place-market` / ถ้าราคายังไม่ถึงโซนให้วาง `place-limit` ทันที (เลือกจาก `buy_limit_zone` / `sell_limit_zone`, `micro_*`, หรือ `m5_*`)
        - **Plan B (ขยับจุดเข้าลึกขึ้นเพื่อบีบ SL / ปรับตัวเลขเอง):** ถ้าโซนตื้นกว้างเกินไปจน SL ไกลและ Lot หด ให้ **ขยับ Entry ลึกเข้าขอบในโซนหรือแนว Fibo `61.8%–78.6%`** หรือปรับ `SL/TP` อิงตัวเลขสวิงจริงใน JSON (ห้ามเดาตัวเลขจากรูปภาพ) เพื่อลดระยะ SL และเพิ่ม R:R
        - **Skip (ข้าม):** ถ้าดูกราฟแล้วโซนที่ Python ตีดูมั่ว อยู่กลางดง Chop หรือโดนไส้ทะลุซ้ำๆ → ไม่ต้องฝืนเข้า (ใช้ `--sync-next-m5` ถ้าราคายังแช่ในโซนเดิม เพื่อไม่ให้ปลุกซ้ำวินาทีที่ 0)
     3. **ตั้ง TP เก็บเต็มไม้ 100% ตามความเป็นไปได้จริง + เลือกระดับความเสี่ยง (`--risk-tier`):**
        - **ตลาด Sideway (`RANGE_CHOP` หรือกรอบ `SIDEWAY S/R` ชัดเจน):** ตั้ง TP เก็บเต็มไม้ที่ **`1.5R–1.8R`** (ไว้ก่อนถึงขอบกรอบอีกฝั่ง 80–90% ของระยะกรอบ) ไม่ลาก TP ทะลุกรอบออกไป
        - **ตลาด Trend / ปกติ:** ตั้ง TP เก็บเต็มไม้ 100% ที่ **`1.5R–2.0R`** (สูงสุดไม่เกิน `2.0R` หรือแนวรับ–แนวต้านถัดไปที่ใกล้กว่า — ไม่ลากเป้าไกล `2.5R–3.5R` เพื่อให้ปิดเก็บเงินสดเข้าพอร์ตได้จริงเหมือนชุดทำกำไร `v20261202-3`)
        - **เลือก `--risk-tier` (คุมเพดาน % ใน Python เด็ดขาด):**
          * **`--risk-tier normal` (`2.0%`, ค่าเริ่มต้น):** ใช้กับไม้มาตรฐานทั่วไป
          * **`--risk-tier high` (`3.0%`, เฉพาะ A+ Key Zone):** ใช้เฉพาะเมื่อครบเงื่อนไข — เป็นจุดสำคัญระดับ `GOLDEN_ZONE_CONFLUENCE` / `NEARBY_GOLDEN_ZONE_SHIFT` / `H1_ROLE_REVERSAL` / `H1_KEY_ZONE`, `R:R >= 2.00`, ไม่ติด Knife Guard, และ AI เห็นโครงสร้างชัดว่าคุ้มเสี่ยง *(หากส่ง `high` แต่ไม่ผ่านเกณฑ์ A+ โค้ด Python จะลดระดับกลับมาเป็น `2.0%` ให้อัตโนมัติโดยไม่บล็อกไม้)*
          * **Tier 4 (`NO_FIBO_SUPPORT`):** โซนตื้นลอยกลางอากาศที่ `passes_hard_gate = false` ยังคงห้ามวาง Blind Limit เด็ดขาด

2. **ใช้ Smart Radar เป็นเกียร์หลัก (ไม่วน `--sync-next-m5` พร่ำเพรื่อ):**
   - เมื่อวาง Limit หรือมือเปล่าในภาวะปกติ ให้ใช้เกียร์หลัก Smart Radar (`--poll 20 --max-wait 1800`) เสมอ — Watchdog เฝ้าทุก 20 วินาทีด้วย 0 Token และปลุกทันทีเมื่อ `ZONE_PROXIMITY`, `LIMIT_APPROACHING`, `LIMIT_ORDER_FILLED`, `PROFIT_MILESTONE_ALERT (+1.25R)`, `PROFIT_MILESTONE_2R (+2.0R)`, หรือ `TP_APPROACHING (>= 80% ของ TP)`
   - ใช้ `--sync-next-m5` เฉพาะตอนติด `FAST_IMPULSE_WAIT` หรือตอนตัดสินใจ Skip โซนที่ราคากำลังแช่อยู่ เพื่อกันปลุกซ้ำวินาทีที่ 0

3. **โหมดประหยัด Token (Token-Saving Context Mode — ค่ามาตรฐานแนะนำ):**
   - **รอบปกติ:** ดึงเฉพาะ JSON (`python -m src.execution.ai_trader_bridge context` ไม่ต้องใส่ `--chart` และไม่ต้อง `search_web` ข่าว)
   - **เปิดดูรูปกราฟ (`read_file` จาก `chart_artifacts.image_path`) และค้นเว็บข่าว (`search_web`) เฉพาะเมื่อ:**
     1. ราคาจ่อโซนเตรียมเข้าไม้ / เรดาร์ปลุก `LIMIT_APPROACHING` หรือ `ZONE_PROXIMITY` เพื่อสกรีนดง Sideway/Chop และข่าวด่วนก่อนรับไม้
     2. แท่ง M5 กระชากแรงผิดปกติ (`range_x_atr >= 1.5` หรือ `max_recent_m5_range_x_atr >= 1.5`)
     3. *(เสริมเฉพาะจุด)* เมื่อดูภาพ `H1` ใน `--chart` แล้วพบโซนสำคัญย้อนหลังไกลที่หลุดกรอบ `M15` ปัจจุบัน (เกิน 20 ชม.) ให้ใช้คำสั่ง `zoom-zone` ซูมดู `M15/M5` ของจุดนั้นเพื่อหาขอบ Base ที่คมที่สุดก่อนวาง `place-limit` (ใช้เฉพาะตอนต้องวาง/ปรับไม้จริง ไม่ใช้พร่ำเพรื่อ)
   - **รูปแบบการตอบกลับ:** สรุปสั้นกระชับที่สุด **ไม่เกิน 3–4 บรรทัดต่อรอบ** (ราคา & สภาวะ, สถานะพอร์ต/Limit, การตัดสินใจ, สถานะเรดาร์)

4. **กฎเหล็กด้านตัวเลข, `regime` และ `Hard Risk Gate`:**
   - **พิจารณาบล็อก `regime` ใน JSON Context ก่อนเลือกวิธีเข้าไม้ทุกครั้ง** (ห้ามกะค่า ADX / Choppiness / Chop จากรูปกราฟเด็ดขาด):
     * `TREND` (`ADX_M15 >= 25` และ `CHOP < 50`): ตามเทรนด์ได้เต็มรูปแบบ
     * `RANGE_CHOP` (`CHOP > 61.8` หรือ `ADX_M15 < 20` และ `CHOP >= 50`): ระบบเปิด **`REGIME_ENFORCEMENT=filter_chop`** อนุญาตเข้าไม้เฉพาะจุดสำคัญเกรด A+ (`GOLDEN_ZONE` / `H1_ROLE_REVERSAL` / `H1_KEY_ZONE`) เท่านั้น โซนอ่อนหรือ `micro_limit` นอกโซน A+ จะถูกบล็อกอัตโนมัติ
     * `TRANSITION`: ใช้ดุลยพินิจร่วมกับโครงสร้าง M15/H1 และ `ema15_slope_x_atr`
   - **กฎคุมความเสี่ยงระยะยาวใน Python (`v20261208-1`):**
     * **ATR-Relative SL Floor:** ระยะ SL ต้องไม่แคบกว่า `max($2.00, min(0.50x ATR M15, $7.00))` — หากวาง SL แคบเกิน Noise ของตลาด Python Hard Gate จะปฏิเสธด้วย `REJECTED_SL_BELOW_ATR_FLOOR`
     * **Counter-H1 Auto-Scaling (`0.5x`):** หากเข้าไม้สวนเทรนด์หลัก H1 (เช่น `SELL` ตอน `H1=BULLISH`) ระบบจะลด `% ความเสี่ยง` ลงครึ่งหนึ่ง (`1.0%`) และปิดโหมด `high` (3.0%) อัตโนมัติ
     * **ห้ามย้ำโซนเดิมทันที (No Immediate Re-Entry):** หลังเพิ่งโดน BE หรือ SL ที่ระดับราคาเดิม ห้ามวาง Limit ซ้ำจุดเดิมทันที ให้รอโครงสร้าง M15 ใหม่หรือขยับไปรอโซนที่ลึกกว่า
   - **บังคับเขียนเหตุผลเกี่ยวกับ `regime` ลงใน `--reason` (`ai_entry_reason`) ทุกไม้** เช่น `regime=TREND (ADX_M15=31.2, CHOP=42.5) ...` และส่ง `--entry-tier` / `--entry-pattern` เมื่อมีข้อมูล
   - ใช้รูปภาพกราฟเพื่อเช็กทรงโครงสร้างเสริมเท่านั้น ห้ามกะราคาหรือค่าตัวชี้วัดด้วยสายตา ต้องใช้ตัวเลขจาก JSON 100%
   - พอร์ต Cent (ที่กำหนดใน `MT5_CENT_LOGIN`) คำนวณ Lot อัตโนมัติจาก `% ความเสี่ยง` (`XAU_TARGET_RISK_PCT=2.0%` สำหรับ `normal` หรือ `XAU_HIGH_CONVICTION_RISK_PCT=3.0%` สำหรับ `high` เฉพาะ A+ Key Zone + `R:R >= 2.0`, เพดาน `XAU_MAX_LOT`) ส่วน Demo คงเพดาน `XAU_DEMO_LOT` (`0.01` Lot), สูงสุด `1` ไม้, `Hard SL $2.00–$8.00 USD`, `R:R >= 1.50`, และบล็อกทันทีเมื่อ `Spread > $0.40` หรือติด `News / Rollover Blackout`

---

## 2. ชุดคำสั่ง CLI เฉพาะโหมด AI Trader (`ai_trader_bridge.py`)

- **ดึงข้อมูล JSON โหมดประหยัด Token (รอบปกติ):**
  ```powershell
  python -m src.execution.ai_trader_bridge context
  ```
- **ดึงข้อมูลพร้อมวาดกราฟ 3 จอ (H1 140 แท่ง + M15 80 แท่ง + M5 40 แท่ง — เฉพาะจังหวะจ่อโซน/เช็ก Chop):**
  ```powershell
  python -m src.execution.ai_trader_bridge context --chart --note "Inspect zone before limit fill"
  ```
- **ซูมดูโซนย้อนหลังไกลจาก H1 บน M15/M5 (ใช้เฉพาะเมื่อเจอจุดสำคัญบน H1 ที่หลุดกรอบ M15 ปัจจุบัน):**
  ```powershell
  python -m src.execution.ai_trader_bridge zoom-zone --at "YYYY-MM-DD HH:MM" --tf BOTH --bars 60 --price <FOCUS_PRICE> --reason "<เหตุผล>"
  ```
- **วางคำสั่ง Pending Limit ดักต้นทุนคม (ใส่ `--risk-tier high` เฉพาะจุดสำคัญ A+ และต้องส่ง `--entry-tier` กำกับด้วย):**
  ```powershell
  python -m src.execution.ai_trader_bridge place-limit --direction BUY --price <PRICE> --sl <SL> --tp <TP> --ttl 15 --entry-tier GOLDEN_ZONE_CONFLUENCE --risk-tier normal --reason "<เหตุผลเชิงกลยุทธ์>"
  ```
- **ยิงคำสั่ง Market Order ทันที (เฉพาะเมื่อราคาอยู่ในจุดต้นทุนดีมากในโซน `SL <= $8.00` และกำลังจะดีดหนี):**
  ```powershell
  python -m src.execution.ai_trader_bridge place-market --direction BUY --sl <SL> --tp <TP> --entry-tier GOLDEN_ZONE_CONFLUENCE --risk-tier normal --reason "<เหตุผลเชิงกลยุทธ์>"
  ```
- **ขยับ SL ล็อกกำไร / แบ่งปิดบางส่วน (`close-partial`) / ขยับ Trailing SL (`trail-sl`) / ยกเลิก Limit / ปิดไม้หนีภัย:**
  ```powershell
  python -m src.execution.ai_trader_bridge modify-sltp --ticket <ID> --sl <NEW_SL> --tp <NEW_TP> --reason "<เหตุผล>"
  python -m src.execution.ai_trader_bridge close-partial --ticket <ID> --fraction 0.5 --reason "<เหตุผลเชิงกลยุทธ์>"
  python -m src.execution.ai_trader_bridge trail-sl --ticket <ID> --sl <NEW_SL> --reason "<เหตุผลเชิงกลยุทธ์>"
  python -m src.execution.ai_trader_bridge cancel-limit --reason "<เหตุผล>"
  python -m src.execution.ai_trader_bridge close --ticket <ID> --reason "<เหตุผล>"
  ```
- **กติกาการบริหารกำไร (เน้นเก็บเต็มไม้ 100% ที่ TP `1.5R–2.0R` — ไม่แบ่ง Partial พร่ำเพรื่อ):**
  - **ช่วง `+1.0R` ถึงก่อน TP:** ให้ระบบ **Auto Break-Even (`+1.0R`)** ล็อกหน้าทุนไว้แล้วปล่อยวิ่งชน TP เต็มไม้ 100% เป็นหลัก **ห้ามรีบขยับ SL ไล่จี้ราคา และไม่ต้องใช้ `close-partial`** (สถิติจริงยืนยันว่าเก็บ 100% ที่ `1.5R–2.0R` ให้ผลตอบแทนรวมสูงกว่าแบ่ง Partial)
  - **ข้อยกเว้นเมื่อใกล้ถึง TP (`TP_APPROACHING >= 80%` ของระยะ TP):** หากอยู่ในตลาด Sideway แล้วเกิดแท่งกลับตัวชัดที่ขอบกรอบ → ให้ AI พิจารณา `close` เก็บกำไรเต็มไม้หรือ `trail-sl` ล็อกกำไรได้ทันที
  - ทุกครั้งที่ใช้ `trail-sl` หรือ `close` ต้องเขียนเหตุผลลง `--reason` เสมอ (Hard Gate จะปฏิเสธหากถอย SL ไปทางเสียเปรียบหรือชิดราคากว่า `Spread + $0.15`)

---

## 3. วงจรเรดาร์ 3 เกียร์ (Event-Driven Reactive Wakeup — Live Log ตลอดเวลา)

หลังจากตัดสินใจในแต่ละรอบเสร็จ ให้สั่งรัน `wait-for-trigger` ด้วย `run_command` โดยตั้ง **`IsDaemon=false`**, **`WaitMsBeforeAsync=1500`**, และตั้ง `NotificationTimeoutSeconds` ให้ครอบคลุม `--max-wait` แล้วจบเทิร์นทันที:

1. **เกียร์หลัก Smart Radar (เฝ้าโซน M15/H1 + โซนย่อย M5 + ปลุกเมื่อขยับ `>= 1.0x ATR` + ปลุกล่วงหน้าก่อนชน Limit `<= 0.35x ATR` + ยกเลิกอัตโนมัติเมื่อราคาถึง TP ก่อนรับไม้):**
   ```powershell
   python -m src.execution.ai_trader_bridge wait-for-trigger --poll 20 --max-wait 1800 --proximity-atr 0.7 --limit-approach-atr 0.35 --displacement-atr 1.0
   ```
2. **เกียร์ยืนยันรับไม้ (หลังจาก AI ตื่นมาตรวจ `LIMIT_APPROACHING` แล้วอนุมัติให้คง Limit รับออเดอร์ต่อ):**
   ```powershell
   python -m src.execution.ai_trader_bridge wait-for-trigger --poll 20 --max-wait 1800 --proximity-atr 0.7 --guard-ticket <TICKET>
   ```
3. **เกียร์รอจบแท่ง M5 ปัจจุบันเมื่อเจอแท่งพุ่ง/ทุบแรง (`FAST_IMPULSE_WAIT`):**
   ```powershell
   python -m src.execution.ai_trader_bridge wait-for-trigger --poll 15 --sync-next-m5
   ```
