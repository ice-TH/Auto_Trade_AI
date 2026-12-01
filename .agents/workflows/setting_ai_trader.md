---
name: setting-ai-trader
description: แสดงการตั้งค่า AI Trader ปัจจุบัน (.env, บัญชี MT5, Lot, Spread, Risk) และถามผู้ใช้แบบ Interactive เพื่อปรับแต่งค่าสำหรับเครื่องของตัวเอง
version: 1.0.0
---

# Setting AI Trader (`/setting-ai-trader`)

ใช้ workflow นี้เมื่อผู้ใช้ต้องการ:
- ดูการตั้งค่าปัจจุบันของ AI Trader (Lot, บัญชี Demo/Cent, MT5, Spread, Risk)
- ตั้งค่าเครื่องใหม่หลังโหลดโปรเจกต์จาก GitHub เพื่อให้ได้พฤติกรรมแบบเดียวกับเครื่องต้นฉบับ

---

## ขั้นตอนการทำงาน (Step-by-Step)

### ขั้นตอนที่ 1: ดึงค่าปัจจุบันและสถานะ MT5
รันคำสั่งนี้ในเทอร์มินัล:
```bash
python -m src.execution.ai_trader_settings_cli show
```

### ขั้นตอนที่ 2: แสดงผลให้ผู้ใช้ดูอย่างชัดเจน
สรุปค่าที่ได้เป็นตารางภาษาไทยสั้นๆ อ่านง่าย โดยแสดง:
1. **สถานะ `.env`:** มีไฟล์ `.env` แล้วหรือยัง (ถ้ายังไม่มี ให้แจ้งว่าตอนนี้ใช้ค่า Default จากโค้ดอยู่)
2. **สถานะ MT5 สด (`live_mt5`):** เชื่อมต่อได้หรือไม่, เลขบัญชี (`login`), `server`, `currency`, `balance`, และเป็น `Demo` หรือไม่
3. **การตั้งค่า AI Trader ปัจจุบัน:**
   - **XAU/USD Lot:** Demo (`XAU_DEMO_LOT`) / Cent (`XAU_CENT_LOT`) / สัญลักษณ์ Cent (`XAU_CENT_SYMBOL`)
   - **BTC/USD Lot:** Demo (`BTC_DEMO_LOT`)
   - **บัญชีที่ผูกไว้:** `MT5_DEMO_LOGIN`, `MT5_CENT_LOGIN`, `MT5_SERVER`, `MT5_PATH`
   - **Risk & Guard:** `XAU_MAX_SPREAD_USD`, `BTC_MAX_SPREAD_USD`, `MIN_RISK_REWARD_RATIO`, `TRADING_MODE`, `EXECUTION_ENABLED`

### ขั้นตอนที่ 3: ถามผู้ใช้ว่าต้องการปรับอะไรบ้าง
ใช้คำถามแบบกระชับ (แนะนำให้ใช้ `ask_question` สำหรับตัวเลือกหลัก หรือถามตรงๆ ถ้าระบุค่าเฉพาะ):
1. ต้องการปรับหมวดไหน?
   - **ขนาด Lot (XAU Demo / XAU Cent / BTC Demo)**
   - **บัญชี MT5 & โบรกเกอร์ (`MT5_DEMO_LOGIN`, `MT5_CENT_LOGIN`, `MT5_SERVER`, `MT5_PATH`, `MT5_LOGIN`)**
   - **Risk & Spread Guard (`XAU_MAX_SPREAD_USD`, `BTC_MAX_SPREAD_USD`, `MIN_RISK_REWARD_RATIO`)**
   - **ไม่ต้องแก้ไข (ใช้ค่าปัจจุบันได้เลย)**
2. หากผู้ใช้ระบุค่าที่ต้องการเปลี่ยน (เช่น "ขอปรับ XAU Demo Lot เป็น 0.02, Cent account เป็นบัญชีที่ต่ออยู่ตอนนี้"):
   - ให้รันคำสั่งอัปเดต `.env` ทันที:
   ```bash
   python -m src.execution.ai_trader_settings_cli set --pair XAU_DEMO_LOT=0.02 --pair MT5_CENT_LOGIN=12345678
   ```
   *(ห้ามพิมพ์หรือเปิดเผยรหัสผ่าน `MT5_PASSWORD` ในข้อความตอบกลับ)*

### ขั้นตอนที่ 4: ยืนยันผลลัพธ์
รัน `python -m src.execution.ai_trader_settings_cli show` อีกครั้งเพื่อยืนยันว่าค่าใน `.env` ถูกบันทึกถูกต้อง แล้วสรุปค่าใหม่ให้ผู้ใช้ทราบพร้อมบอกวิธีเริ่มรัน AI Trader (`/xauusd-ai-trader-workflow` หรือ `/btcusd-ai-trader-workflow`)
