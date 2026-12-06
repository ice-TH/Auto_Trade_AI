---
name: setting-ai-trader
description: แสดงการตั้งค่า AI Trader ปัจจุบัน (.env, บัญชี MT5, Lot, Risk, Spread, Execution) และถามผู้ใช้แบบ Interactive เพื่อปรับแต่งค่าสำหรับเครื่องของตัวเอง ใช้เมื่อผู้ใช้พิมพ์ /setting-ai-trader หรือต้องการตั้งค่าเครื่องใหม่หลังโหลดจาก GitHub
---

# Setting AI Trader (`/setting-ai-trader`)

ใช้ Skill นี้เมื่อผู้ใช้ต้องการ:
- ดูการตั้งค่าปัจจุบันของ AI Trader (Lot, `% Risk`, บัญชี Demo/Cent, MT5, Spread, Risk, Execution Mode)
- ตั้งค่าเครื่องใหม่หลังโหลดโปรเจกต์จาก GitHub หรือปรับแต่งค่าที่มีอยู่

---

## ขั้นตอนการทำงาน (Step-by-Step)

### ขั้นตอนที่ 1: ตรวจสอบ Python และดึงค่าปัจจุบัน + สถานะ MT5
- ถ้ามี `.venv\Scripts\python.exe` ให้ใช้ตัวนั้นแทน `python` (ถ้ายังขาดแพ็กเกจ ให้ถามยืนยันผู้ใช้ 1 ครั้งเพื่อสร้าง `.venv` และติดตั้ง `requirements.txt`)
- รันคำสั่งนี้ในเทอร์มินัล:
  ```powershell
  python -m src.execution.ai_trader_settings_cli preflight --asset XAU
  ```

### ขั้นตอนที่ 2: แสดงผลให้ผู้ใช้ดูอย่างชัดเจน
สรุปค่าที่ได้เป็นตารางภาษาไทยสั้นๆ อ่านง่าย โดยแสดง:
1. **สถานะ `.env` และความพร้อม (`ready` / `issues`):** มีไฟล์ `.env` แล้วหรือยัง และมีปัญหาอะไรค้างอยู่ไหม
2. **สถานะ MT5 สด (`live_mt5`):** เชื่อมต่อได้หรือไม่, เลขบัญชี (`login`), `server`, `currency`, `balance`, `is_demo`, และ `trade_allowed` (Algo Trading)
3. **การตั้งค่า AI Trader ปัจจุบัน:**
   - **โหมดการทำงาน:** `TRADING_MODE`, `EXECUTION_ENABLED`
   - **XAU/USD Lot & Risk Sizing:** `XAU_DEMO_LOT`, `XAU_CENT_LOT`, `XAU_CENT_SYMBOL`, `ENABLE_RISK_BASED_LOT_SIZING`, `XAU_TARGET_RISK_PCT`, `XAU_MAX_LOT`
   - **BTC/USD Lot:** `BTC_DEMO_LOT`
   - **บัญชีที่ผูกไว้:** `MT5_DEMO_LOGIN`, `MT5_CENT_LOGIN`, `MT5_SERVER`, `MT5_PATH`
   - **Risk & Spread Guard:** `XAU_MAX_SPREAD_USD`, `BTC_MAX_SPREAD_USD`, `MIN_RISK_REWARD_RATIO`

### ขั้นตอนที่ 3: ถามผู้ใช้ว่าต้องการปรับอะไรบ้าง
ใช้คำถามแบบกระชับ (ใช้ `ask_question` สำหรับตัวเลือกหลัก หรือถามตรงๆ ถ้าระบุค่าเฉพาะ):
1. ต้องการปรับหมวดไหน?
   - **เปิด/ปิดการส่งคำสั่งจริง (`TRADING_MODE`, `EXECUTION_ENABLED`)**
   - **ขนาด Lot & `% Risk` (`XAU_DEMO_LOT`, `XAU_CENT_LOT`, `XAU_TARGET_RISK_PCT`, `XAU_MAX_LOT`, `BTC_DEMO_LOT`)**
   - **บัญชี MT5 & โบรกเกอร์ (`MT5_DEMO_LOGIN`, `MT5_CENT_LOGIN`, `XAU_CENT_SYMBOL`, `MT5_SERVER`, `MT5_PATH`, `MT5_LOGIN`)**
   - **Risk & Spread Guard (`XAU_MAX_SPREAD_USD`, `BTC_MAX_SPREAD_USD`, `MIN_RISK_REWARD_RATIO`)**
   - **ไม่ต้องแก้ไข (ใช้ค่าปัจจุบันได้เลย)**
2. หากผู้ใช้ระบุค่าที่ต้องการเปลี่ยน:
   - ให้รันคำสั่งอัปเดต `.env` ทันที:
     ```powershell
     python -m src.execution.ai_trader_settings_cli set --pair XAU_DEMO_LOT=0.02 --pair MT5_CENT_LOGIN=12345678
     ```
   - *(ห้ามพิมพ์หรือเปิดเผยรหัสผ่าน `MT5_PASSWORD` ในข้อความตอบกลับ)*

### ขั้นตอนที่ 4: ยืนยันผลลัพธ์
รัน `python -m src.execution.ai_trader_settings_cli preflight --asset XAU` อีกครั้งเพื่อยืนยันว่าค่าใน `.env` ถูกบันทึกถูกต้องและสถานะพร้อมใช้งาน แล้วสรุปค่าใหม่ให้ผู้ใช้ทราบพร้อมบอกวิธีเริ่มรัน AI Trader (`/xauusd-ai-trader-workflow` หรือ `/btcusd-ai-trader-workflow`)
