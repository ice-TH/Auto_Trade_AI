---
name: btcusd-ai-trader-workflow
description: โหมดที่ 2 (AI Trader Mode) สำหรับ BTC/USD (BTCUSDm Demo) — มี Step 0 Pre-flight ตรวจความพร้อม/ตั้งค่าเครื่องใหม่อัตโนมัติ แยกอิสระจากทองคำ 100% ใช้ Limit-First + Fibo Confluence + Knife Guard + ATR-Scaled Hard Risk Gate รองรับทั้งโปรไฟล์ m15_sniper (London/NY) และ h1_swing (24/7)
---

# BTC/USD Autonomous AI Trader Workflow (Mode 2 — Standalone ATR-Scaled Limit-First & 20s Watchdog)

> **การทำงานแยกอิสระ 100% จากทองคำ (`ai_trader_bridge.py`):**
> โมดูลนี้ใช้ `src/execution/btc_ai_trader_bridge.py` และ `src/analysis/btc_ai_context.py` แยกเฉพาะคู่เงิน `BTCUSDm` บนบัญชี **Exness Demo** (`BTC_DEMO_LOT`) เท่านั้น และบล็อกบัญชี Real Cent (`MT5_CENT_LOGIN`) โดยอัตโนมัติ

---

## Step 0: Pre-flight Check (ตรวจความพร้อมก่อนเริ่ม — ถ้าพร้อมแล้วจะผ่านทันทีใน 1 คำสั่ง)

1. **เลือก Python ที่ใช้รัน:** ถ้ามี `.venv\Scripts\python.exe` ให้ใช้ตัวนั้นแทน `python` ในทุกคำสั่งของโหมดนี้ มิฉะนั้นใช้ `python`
2. **รันคำสั่งตรวจความพร้อม:**
   ```powershell
   python -m src.execution.ai_trader_settings_cli preflight --asset BTC
   ```
3. **ตีความผลลัพธ์:**
   - **ถ้าคำสั่ง Error (`ModuleNotFoundError` / `ImportError`) หรือ `missing_packages` ไม่ว่าง:**
     - หากเครื่องยังไม่มี `python` เลย ให้แจ้งวิธีติดตั้ง Python 3.10+ แล้วหยุดรอ
     - หากขาดแพ็กเกจ ให้ **ถามยืนยันผู้ใช้ 1 ครั้ง** ว่าจะให้สร้าง `.venv` และติดตั้ง `requirements.txt` (`python -m venv .venv` แล้ว `.venv\Scripts\python.exe -m pip install -r requirements.txt`) หรือไม่ เมื่อยืนยันแล้วให้ติดตั้งและรัน `preflight` ซ้ำอีกครั้ง
   - **ถ้า `"ready": true`:** ข้ามไป **ส่วนที่ 1** และเริ่มรัน `context` ได้เลยทันทีโดยไม่ต้องถามอะไรเพิ่ม
   - **ถ้า `"ready": false`:** แก้ไขตามรายการใน `issues` ก่อนเข้าเทรด:
     - `MT5_NOT_CONNECTED` / `MT5_ALGO_TRADING_DISABLED`: แจ้งผู้ใช้ให้เปิด MT5, ล็อกอินพอร์ต **Demo**, และเปิดปุ่ม **Algo Trading**
     - `BTC_REQUIRES_DEMO_ACCOUNT`: แจ้งว่าโหมด BTC อนุญาตเฉพาะบัญชี Demo (ห้ามใช้บัญชี Cent/Real) ให้สลับ MT5 ไปที่พอร์ต Demo ก่อน
     - `ENV_MISSING` / `MT5_LOGIN_MISMATCH` / `EXECUTION_DISABLED`: แสดงข้อมูลบัญชี MT5 สดที่ตรวจพบ (`login`, `server`, `currency`, `balance`) ถามยืนยันสั้นๆ (ใช้พอร์ต Demo นี้ไหม, `BTC_DEMO_LOT`, เปิด `EXECUTION_ENABLED=true` ไหม) แล้วบันทึก `.env` ด้วย `python -m src.execution.ai_trader_settings_cli set --pair ...` และรัน `preflight` ซ้ำจน `"ready": true`

---

## 1. การเลือกโปรไฟล์ตามผล Backtest จริงบน MT5 `BTCUSDm`

1. **`--profile m15_sniper` (ค่าเริ่มต้น — แนะนำช่วง London/NY `14:00–03:00 BKK`):**
   - โครงสร้างหลัก `M15` + บริบท `H1` + เรดาร์/Knife Guard บนแท่ง `M5`
   - ล็อก Auto Break-Even ที่ **`+1.20R`** (เผื่อระยะสะบัดไส้ของ BTC ไม่ให้โดนกินทุนเร็วเกินไป)
   - ดักเข้าเฉพาะ `GOLDEN_ZONE_CONFLUENCE (61.8%–78.6%)`, `HTF_ROLE_REVERSAL`, และ `TREND_PULLBACK_FIBO (38.2%–61.8%)` (ตัด `NEARBY_GOLDEN_ZONE_SHIFT` ออกถาวร)

2. **`--profile h1_swing` (สำหรับรันเฝ้า `24/7` ตลอดวันรวมเสาร์-อาทิตย์):**
   - โครงสร้างหลัก `H1` + บังคับตามเทรนด์ใหญ่ **Strict `H4` Trend Alignment** + เรดาร์บนแท่ง `M15`
   - ล็อก Auto Break-Even ที่ **`+1.00R`** (PF `1.32`, Max DD ต่ำ `5.01 R`, ทนสเปรดถ่างได้ดี)

---

## 2. กฎเหล็ก Limit-First & ATR-Scaled Hard Risk Gate

1. **ลำดับการตัดสินใจเมื่อตื่นจากเรดาร์:**
   - ตรวจ `safety_guards.can_open_new_trade == true` (ต้องเป็นพอร์ต Demo, ไม่ติดข่าวด่วนสหรัฐฯ, `Spread <= $18.00`, และไม่มีไม้ BTC เปิดค้าง)
   - ตรวจ `structure_map.approach_momentum`:
     - **`SAFE_TO_LIMIT`:** วาง `place-limit` ทันทีจาก `limit_entry_candidates` (`buy_limit_zone` / `sell_limit_zone`, หรือ `micro_buy_limit` / `sub_buy_limit_zone` เมื่อกรอบหลักกว้างเกิน `2.0x ATR`) เฉพาะตัวที่ `passes_hard_gate == true`
     - **`FAST_IMPULSE_WAIT` (แท่งย่อยทุบ/พุ่งแรง `>= 1.5x sub_ATR`):** ห้ามขวางมีดตก! รัน `wait-for-trigger --poll 15 --sync-next-sub` รอจบแท่งย่อยปัจจุบันก่อนค่อยประเมินใหม่
2. **โหมดประหยัด Token:**
   - รอบปกติ: ดึงเฉพาะ JSON (`context` ไม่ใส่ `--chart`)
   - เปิดดูรูปกราฟ (`read_file` จาก `chart_artifacts.image_path`) และเช็กข่าวด่วน (`search_web`) เฉพาะตอนเรดาร์ปลุก `LIMIT_APPROACHING`, `ZONE_PROXIMITY`, `SUB_ZONE_PROXIMITY` หรือแท่งกระชากแรง เพื่อสกรีนดง **Sideway/Chop** ก่อนรับไม้
   - ห้ามกะราคาจากรูปกราฟ ต้องใช้ตัวเลขจาก JSON 100%
3. **ATR-Scaled Hard Risk Gate (บังคับตรวจในโค้ดทุกคำสั่ง):**
   - `SL Distance`: `max(0.60x ATR, 3x Spread)` ถึง `2.40x ATR`
   - `Minimum R:R`: `>= 1.50` | `Spread`: `<= $18.00` | `Volume`: ตาม `BTC_DEMO_LOT` (พอร์ต Demo เท่านั้น)

---

## 3. ชุดคำสั่ง CLI (`btc_ai_trader_bridge.py`)

```powershell
# 1. ดึง JSON Context (โหมดประหยัด Token)
python -m src.execution.btc_ai_trader_bridge context --profile m15_sniper

# 2. ดึง Context พร้อมวาดกราฟ Base-Anchored (เฉพาะตอนเช็ก Chop จ่อโซน)
python -m src.execution.btc_ai_trader_bridge context --profile m15_sniper --chart --note "Check chop before fill"

# 3. วาง Pending Limit ดักต้นทุนคม
python -m src.execution.btc_ai_trader_bridge place-limit --profile m15_sniper --direction BUY --price <PRICE> --sl <SL> --tp <TP> --reason "<เหตุผล>"

# 4. ยิง Market Order / ขยับ SL-TP / ยกเลิก Limit / ปิดไม้
python -m src.execution.btc_ai_trader_bridge place-market --profile m15_sniper --direction BUY --sl <SL> --tp <TP> --reason "<เหตุผล>"
python -m src.execution.btc_ai_trader_bridge modify-sltp --profile m15_sniper --ticket <ID> --sl <NEW_SL> --tp <NEW_TP> --reason "<เหตุผล>"
python -m src.execution.btc_ai_trader_bridge cancel-limit --reason "<เหตุผล>"
python -m src.execution.btc_ai_trader_bridge close --ticket <ID> --reason "<เหตุผล>"
```

---

## 4. วงจรเรดาร์ 3 เกียร์ (Event-Driven Reactive Wakeup — ห้ามหยุดเฝ้าเอง!)

> **กฎเหล็กการทำงานต่อเนื่องอัตโนมัติ (Mandatory Loop Rule):**
> - หลังจากตัดสินใจในแต่ละรอบเสร็จ **ห้ามหยุดตอบเฉยๆ และห้ามแปะคำสั่งให้ผู้ใช้ไปรันเองเด็ดขาด!**
> - **ต้องสั่งรัน `wait-for-trigger` ด้วย `run_command`** โดยตั้ง **`IsDaemon=false`**, **`WaitMsBeforeAsync=1500`**, และ **`NotificationTimeoutSeconds` ให้ครอบคลุม `--max-wait` (เช่น `1860`)** แล้วจบเทิร์นทันที เพื่อให้ระบบปลุก AI อัตโนมัติเมื่อเกิด Trigger
> - **ป้องกันการตื่นซ้ำวินาทีที่ 0:** หากตื่นด้วย `ZONE_PROXIMITY` / `SUB_ZONE_PROXIMITY` แล้วพบว่าติด `FAST_IMPULSE_WAIT` หรือยังวาง Limit ไม่ได้ (เช่น โซนไม่ผ่าน Fibo / สวนเทรนด์) **ต้องใช้เกียร์ 3 (`--sync-next-sub`)** รอจบแท่งย่อยก่อน (ห้ามรันเกียร์หลักซ้ำทันทีขณะราคายังแช่ในโซนเดิม)
> - **รูปแบบการตอบกลับ:** สรุปสั้นกระชับ **3–4 บรรทัดต่อรอบ** (ราคา & เทรนด์, สถานะพอร์ต/Limit, การตัดสินใจ, สถานะเรดาร์ที่กำลังเฝ้า)

1. **เกียร์หลัก Smart Radar (เฝ้าโซน + Knife Guard + Auto BE + ปลุกก่อนชน Limit `<= 0.35x ATR`):**
   ```powershell
   python -m src.execution.btc_ai_trader_bridge wait-for-trigger --profile m15_sniper --poll 20 --max-wait 1800 --proximity-atr 0.8 --limit-approach-atr 0.35 --displacement-atr 1.0
   ```
2. **เกียร์ยืนยันรับไม้ (หลัง AI ตรวจ `LIMIT_APPROACHING` แล้วอนุมัติให้คง Limit):**
   ```powershell
   python -m src.execution.btc_ai_trader_bridge wait-for-trigger --profile m15_sniper --poll 20 --max-wait 1800 --proximity-atr 0.8 --guard-ticket <TICKET>
   ```
3. **เกียร์ชะลอรับมีด / ข้ามโซนที่ยังไม่ผ่านเกณฑ์ (`FAST_IMPULSE_WAIT` หรือรอจบแท่งย่อย M5/M15):**
   ```powershell
   python -m src.execution.btc_ai_trader_bridge wait-for-trigger --profile m15_sniper --poll 15 --sync-next-sub
   ```
