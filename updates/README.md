# บันทึกการอัปเดตระบบ (Update Logs)

โฟลเดอร์นี้ใช้เก็บบันทึกรายละเอียดการเปลี่ยนแปลงแต่ละครั้งของโปรเจกต์ **Auto_Trade** เพื่อให้อ่านย้อนหลังได้เข้าใจง่ายกว่าข้อความ Git commit ทั่วไป (แยกไฟล์ตามวันที่และเวอร์ชัน)

## สารบัญการอัปเดต

| วันที่ | เวอร์ชัน | หัวข้อ | ไฟล์บันทึก |
| :--- | :--- | :--- | :--- |
| 2026-12-08 | `v20261208-1` | อัปเกรดเกราะป้องกันระยะยาว AI Trader XAU/USD: `filter_chop`, ATR SL Floor (`0.50x ATR M15`) และ Counter-H1 Risk Scaling (`0.5x`) | [2026-12-08_v20261208-1_chop_atr_counter_h1_guards.md](2026-12-08_v20261208-1_chop_atr_counter_h1_guards.md) |
| 2026-12-07 | `v20261207-3` | อัปเกรด AI Trader XAU/USD: โหมด Structured Discretion, Risk Tier 2%/3% (A+ Gate) และ Watchdog ล็อกกำไร 2 ระยะ (`+2R` / `80% TP`) | [2026-12-07_v20261207-3_structured_discretion_risk_tiers.md](2026-12-07_v20261207-3_structured_discretion_risk_tiers.md) |
| 2026-12-07 | `v20261207-2` | ปรับระยะเริ่มกันหน้าทุนทองคำ (Auto Break-Even) จาก `1.25R` → `1.00R` ตามผล Backtest 4,000 แท่ง | [2026-12-07_v20261207-2_be_trigger_1r.md](2026-12-07_v20261207-2_be_trigger_1r.md) |
| 2026-12-07 | `v20261207-1` | อัปเกรดตัวจับ Sideway (Fractal S/R Box + แก้ False Positive เคสเบรกแรง + วาดกรอบบนกราฟ M15) | [2026-12-07_v20261207-1_sideway_regime_upgrade.md](2026-12-07_v20261207-1_sideway_regime_upgrade.md) |

---

## เทมเพลตสำหรับบันทึกการอัปเดตครั้งถัดไป

ตั้งชื่อไฟล์รูปแบบ: `YYYY-MM-DD_vYYYYMMDD-n_<short_topic>.md` (หรือ `YYYY-MM-DD_<short_topic>.md` กรณีไม่ได้เปลี่ยนกลยุทธ์)

```markdown
# [YYYY-MM-DD] หัวข้อการอัปเดต (เวอร์ชัน: vYYYYMMDD-n)

## สรุปภาพรวม
- อธิบายสั้นๆ ว่าอัปเดตนี้ทำเพื่อแก้ปัญหาอะไร หรือเพิ่มความสามารถอะไร

## สิ่งที่เพิ่มเข้ามาใหม่ (Added)
- ...

## สิ่งที่แก้ไข/ปรับปรุง (Changed)
- ...

## ส่วนที่ไม่ได้กระทบ (Unchanged)
- ...

## ไฟล์ที่เกี่ยวข้อง (Files Modified)
- `path/to/file.py` — คำอธิบายสั้นๆ

## ผลการตรวจสอบ / ทดสอบ (Verification)
- คำสั่งที่ใช้ทดสอบและผลลัพธ์
```
