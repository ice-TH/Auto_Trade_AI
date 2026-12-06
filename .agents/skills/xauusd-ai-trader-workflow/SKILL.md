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

## 1. กฎเหล็ก Limit-First Execution Matrix (ห้ามรอยืนยันหลายชั้นจนตกรถ!)

1. **เลิกนิสัยนั่งรอแท่งยืนยันมือเปล่า (Immediate Limit Placement):**
   - ธรรมชาติของ `XAU/USD` เวลาแตะโซนสถาบันมักเด้งแรง `$5–$8` ทันที ถ้ารอแท่ง M5 ปิดยืนยันหลายชั้น ต้นทุนจะแพงขึ้นจนเกินเพดาน `Hard SL <= $8.00` (ตกรถ หรือโดนบีบ SL ลอยกลางอากาศ)
   - **ลำดับการฟันธงทันทีเมื่ออยู่ใน/จ่อโซน (`ZONE_PROXIMITY` หรือตรวจรอบปกติ):**
     1. ตรวจ `safety_guards.can_open_new_trade == true`
     2. ตรวจ `structure_map.approach_momentum` (`buy_side_status` สำหรับฝั่ง Demand หรือ `sell_side_status` สำหรับฝั่ง Supply):
        - **กรณี `SAFE_TO_LIMIT` (ไม่ได้ลง/ขึ้นเร็วแรง):** เลือกคำสั่งตามตำแหน่งราคาปัจจุบันเทียบกับโซนทันที (ไม่ต้องรอแท่งกลับตัว):
          * **ถ้าราคาเข้ามาอยู่ในโซนแล้ว** (และระยะ `SL` อยู่ในช่วง `$2.00–$8.00`, `R:R >= 1.50`, ไม่สวนเทรนด์) → **ยิง `place-market` ได้เลยทันที!** ไม่ต้องตั้ง Limit รอให้ราคาวกกลับมาชนอีกรอบจนพลาด TP
          * **ถ้าราคายังไม่ถึงโซน** (และราคายังไม่เลยจุด TP) → **บังคับวาง `place-limit` ดักล่วงหน้าในโซนทันที!** โดยอ่านจาก `structure_map.limit_entry_candidates` ตามลำดับความสำคัญ:
          * **Tier 1 (`GOLDEN_ZONE_CONFLUENCE`):** โซนซ้อนทับ Fibo Golden Zone (61.8%–78.6%) → วาง Limit ที่ `fibo_650` (หรือถอยมาใช้ `61.8%` / `overlap_mid` อัตโนมัติ) ได้ทันที (`IMMEDIATE_LIMIT_RELAXED` ลดเกณฑ์รอแท่งยืนยันลง)
          * **Tier 2 (`NEARBY_GOLDEN_ZONE_SHIFT`):** โซนใกล้สุดไม่ซ้อนทับ แต่มีโซนอื่นในระยะ `<= 1.5x ATR` ที่ซ้อนทับ Golden Zone → ย้าย Limit ไปดักที่โซนซ้อนทับนั้นแทนโซนตื้น (ภายใต้ `SL <= $8.00` และ `R:R >= 1.50`)
          * **Tier 3 (`TREND_PULLBACK_FIBO` / `H1_ROLE_REVERSAL`):** โซนซ้อนทับแนว Fibo Pullback ที่ใช้งานได้จริง (`38.2% – 61.8%` เช่น `38.2%` หรือ `50.0%`) หรือเป็นแนว **H1 Role Reversal** → วาง Limit ที่ระดับ Fibo `50.0%` / `38.2%` หรือช่วง 35% ลึกเข้าโซน พร้อมให้ Smart Radar คุม Knife Guard ตลอดเวลา
          * **Tier 4 (`NO_FIBO_SUPPORT` — บล็อก Blind Limit):** โซนตื้นลอยกลางอากาศที่อยู่เหนือ `38.2%` (เช่น เหนือ `23.6%`) และไม่ใช่ H1 Role Reversal → ระบบจะติด `passes_hard_gate = false` **ห้ามตั้ง Limit ดักลอยๆ เด็ดขาด!** ต้องรอแท่งเทียน M5/M15 ปิดยืนยันการกลับตัวชัดเจนเท่านั้น
          * **ท่าที่ 1 (โซนปกติ M15/H1):** ใช้ `buy_limit_zone` หรือ `sell_limit_zone` หาก `passes_hard_gate == true` และจุดเข้าไม่ลึกห่างราคาปัจจุบันเกินไป (`<= $6.50` หรือเป็น `GOLDEN_ZONE_CONFLUENCE` / `NEARBY_GOLDEN_ZONE_SHIFT`)
          * **ท่าที่ 2 (โซน H1/M15 กว้างเกิน \$8):** หากโซนกว้างมากจน `buy_limit_zone` ไปกองอยู่ก้นโซนลึกๆ แต่ราคาเริ่มสร้างฐานย่อย M5 ในโซนแล้ว ให้ใช้ **`micro_buy_limit` หรือ `micro_sell_limit`** (อิง SL ใต้ฐาน M5 ล่าสุดในงบ `<= $8.00`) เพื่อดักย่อรับของต้นน้ำทันทีโดยไม่ตกรถ!
          * **ท่าที่ 3 (โซนย่อย M5 สดใหม่กลางกรอบกว้าง `M5_ZONE_PROXIMITY`):** เมื่อกรอบ M15 กว้างมากแต่เกิดโซนย่อย M5 สดใหม่ (`retest_count <= 1`) ให้ตรวจรูปกราฟสกรีนดง Chop หากโครงสร้างสะอาดให้ใช้ **`m5_buy_limit_zone` หรือ `m5_sell_limit_zone`** ดักรับทันที (แต่ถ้าเป็นดง Sideway/Chop ไม่น่าเข้า ให้รันเรดาร์ต่อด้วย `--sync-next-m5` เพื่อไม่ให้ปลุกซ้ำที่โซนย่อยเดิมในวินาทีที่ 0)
        - **กรณี `FAST_IMPULSE_WAIT` (แท่ง M5 กระชากแรง `>= 1.5x ATR` เนื้อตัน):** ห้ามวางขวางมีดตก ให้รัน `wait-for-trigger --poll 15 --sync-next-m5` เพื่อรอแค่จบแท่ง 5 นาทีปัจจุบัน (ไม่เกิน 1–5 นาที) แล้วกลับมาวาง Limit ทันทีที่แรงทุบชะลอตัว

2. **ห้ามรอแท่ง M5 คอนเฟิร์มตอน `SAFE_TO_LIMIT` และห้ามใช้ `--sync-next-m5` วนปลุกทุก 5 นาที:**
   - ถ้า `SAFE_TO_LIMIT` และมีโซนผ่าน `passes_hard_gate == true`: **ถ้าราคาอยู่ในโซนแล้วให้ยิง `place-market` ทันที / ถ้าราคายังไม่ถึงโซนให้วาง `place-limit` ดักล่วงหน้าทันที** (ห้ามยิง `place-market` ไล่ราคานอกโซน และไม่ต้องรอปิดแท่ง M5 จนราคาดีดหนี/SL เกิน `$8.00`)
   - **ใช้เกียร์หลัก Smart Radar (`--poll 20 --max-wait 1800`) เป็นค่าเริ่มต้นเสมอ** ทั้งตอนมือเปล่าและหลังวาง Limit — Watchdog จะเช็คทุก 20 วินาทีด้วย 0 Token และ **ปลุก AI ทันทีเมื่อจำเป็น** (เช่น `ZONE_PROXIMITY`, `LIMIT_APPROACHING`, ราคาขยับแรง `>= 1.0x ATR`, หรือออเดอร์แมตช์/ปิด) โดยไม่ต้องรอครบ 5 นาทีหรือ 30 นาที
   - ใช้ `--sync-next-m5` **เฉพาะตอนติด `FAST_IMPULSE_WAIT` (แท่ง M5 ทุบ/พุ่งแรง `>= 1.5x ATR` เนื้อตัน) เท่านั้น** เพื่อเลี่ยงการรับมีดตก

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
     * `RANGE_CHOP` (`CHOP > 61.8` หรือ `ADX_M15 < 20` และ `CHOP >= 50`): ระวัง/เลือกรอขอบโซนที่ชัดเจน ไม่ไล่ราคา (โหมดปัจจุบันเป็น Advisory — ระบบไม่บล็อกออเดอร์แต่จะบันทึกเตือน)
     * `TRANSITION`: ใช้ดุลยพินิจร่วมกับโครงสร้าง M15/H1 และ `ema15_slope_x_atr`
   - **บังคับเขียนเหตุผลเกี่ยวกับ `regime` ลงใน `--reason` (`ai_entry_reason`) ทุกไม้** เช่น `regime=TREND (ADX_M15=31.2, CHOP=42.5) ...` และส่ง `--entry-tier` / `--entry-pattern` เมื่อมีข้อมูล
   - ใช้รูปภาพกราฟเพื่อเช็กทรงโครงสร้างเสริมเท่านั้น ห้ามกะราคาหรือค่าตัวชี้วัดด้วยสายตา ต้องใช้ตัวเลขจาก JSON 100%
   - พอร์ต Cent (ที่กำหนดใน `MT5_CENT_LOGIN`) คำนวณ Lot อัตโนมัติจาก `% ความเสี่ยง` (`XAU_TARGET_RISK_PCT`, เพดาน `XAU_MAX_LOT`) ส่วน Demo คงเพดาน `XAU_DEMO_LOT` (`0.01` Lot), สูงสุด `1` ไม้, `Hard SL $2.00–$8.00 USD`, `R:R >= 1.50`, และบล็อกทันทีเมื่อ `Spread > $0.40` หรือติด `News / Rollover Blackout`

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
- **วางคำสั่ง Pending Limit ดักต้นทุนคม (ท่าหลักบังคับใช้เมื่อ `SAFE_TO_LIMIT`):**
  ```powershell
  python -m src.execution.ai_trader_bridge place-limit --direction BUY --price <PRICE> --sl <SL> --tp <TP> --ttl 15 --reason "<เหตุผลเชิงกลยุทธ์>"
  ```
- **ยิงคำสั่ง Market Order ทันที (เฉพาะเมื่อราคาอยู่ในจุดต้นทุนดีมากในโซน `SL <= $8.00` และกำลังจะดีดหนี):**
  ```powershell
  python -m src.execution.ai_trader_bridge place-market --direction BUY --sl <SL> --tp <TP> --reason "<เหตุผลเชิงกลยุทธ์>"
  ```
- **ขยับ SL ล็อกกำไร / แบ่งปิดบางส่วน (`close-partial`) / ขยับ Trailing SL (`trail-sl`) / ยกเลิก Limit / ปิดไม้หนีภัย:**
  ```powershell
  python -m src.execution.ai_trader_bridge modify-sltp --ticket <ID> --sl <NEW_SL> --tp <NEW_TP> --reason "<เหตุผล>"
  python -m src.execution.ai_trader_bridge close-partial --ticket <ID> --fraction 0.5 --reason "<เหตุผลเชิงกลยุทธ์>"
  python -m src.execution.ai_trader_bridge trail-sl --ticket <ID> --sl <NEW_SL> --reason "<เหตุผลเชิงกลยุทธ์>"
  python -m src.execution.ai_trader_bridge cancel-limit --reason "<เหตุผล>"
  python -m src.execution.ai_trader_bridge close --ticket <ID> --reason "<เหตุผล>"
  ```
- **กติกาการจัดการไม้หลัง `+1R` (อ่าน `floating_r_multiple`, `mfe_r`, `mae_r` จาก `portfolio_state.open_gold_positions`):**
  - ระบบยังคง **Auto Break-Even** อัตโนมัติไว้ตาม `XAU_BE_TRIGGER_R` (ไม่ทำ partial/trailing อัตโนมัติ)
  - เมื่อ AI เลือกใช้ `close-partial` หรือ `trail-sl`: **ต้องอธิบายเหตุผล (`--reason`) ทุกครั้งที่ใช้**, **ห้ามขยับ SL ไปทางเสียเปรียบเด็ดขาด** (Hard Gate จะปฏิเสธทันทีหากถอย SL หรือชิดราคาปัจจุบันกว่า `Spread + $0.15`), และ `close-partial` ต้องเหลือ Lot `>= volume_min` เสมอ (หากถือ `0.01` lot บน Demo จะแบ่งปิดไม่ได้)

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
