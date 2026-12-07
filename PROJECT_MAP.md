# แผนที่ไฟล์และโฟลเดอร์สำคัญของโปรเจกต์ (PROJECT MAP)

> **วัตถุประสงค์:** ใช้เป็นสารบัญกลางของโปรเจกต์ `Auto_Trade` เพื่อให้เปิดดูย้อนหลังได้ทันทีว่ามีไฟล์เอกสาร, โฟลเดอร์ความรู้, กฎของ AI, สคริปต์, และบันทึกการอัปเดตอะไรบ้าง (อัปเดตล่าสุด: **2026-12-08 / `v20261208-1`**)

---

## 1. บันทึกการอัปเดตระบบ (Update Logs)

| โฟลเดอร์ / ไฟล์ | หน้าที่ / รายละเอียด |
| :--- | :--- |
| [updates/](updates/README.md) | **โฟลเดอร์หลักเก็บบันทึกการอัปเดตแต่ละครั้ง** แยกไฟล์ตามวันที่และเวอร์ชัน (อ่านง่ายกว่าข้อความ Git commit ทั่วไป) พร้อมสารบัญและเทมเพลต |
| [updates/2026-12-08_v20261208-1_chop_atr_counter_h1_guards.md](updates/2026-12-08_v20261208-1_chop_atr_counter_h1_guards.md) | บันทึกอัปเดต `v20261208-1`: เปิด `filter_chop` ครบทุกชั้น, เพิ่ม ATR SL Floor (`0.50x ATR M15`) และ Counter-H1 Risk Scaling (`0.5x`) |
| [updates/2026-12-07_v20261207-1_sideway_regime_upgrade.md](updates/2026-12-07_v20261207-1_sideway_regime_upgrade.md) | บันทึกอัปเดต `v20261207-1`: อัปเกรดตัวจับ Sideway ด้วย Fractal S/R, แก้ False Positive เคสเบรกแรง, และวาดกรอบ `SIDEWAY S/R` บนกราฟ M15 |

---

## 2. ไฟล์คู่มือ, หลักการทำงานของ AI และ Prompt (Root `.md` / `.txt`)

| ไฟล์ | หน้าที่ / รายละเอียด |
| :--- | :--- |
| [README.md](README.md) | หน้าแรกของโปรเจกต์: Quick Start, สรุปความสามารถล่าสุด, แท็บ Web Dashboard, กติกา Bump `STRATEGY_VERSION`, และวิธีรัน Test |
| [AI_TRADER_XAUUSD_SYSTEM_SPEC.md](AI_TRADER_XAUUSD_SYSTEM_SPEC.md) | **สเปกฉบับเต็มของ AI Trader XAU/USD (Mode 2):** อธิบายสถาปัตยกรรม, วิธีที่ AI มองกราฟ, Demand/Supply, Fibo, Limit-First, Hard Risk Gate และเรดาร์ 20s |
| [HOW_ANTIGRAVITY_ANALYZES_AND_EXECUTES.txt](HOW_ANTIGRAVITY_ANALYZES_AND_EXECUTES.txt) | **หลักการวิเคราะห์และตัดสินใจของ Antigravity:** ขั้นตอน Decision Architecture และ Trading Logic |
| [trading_rules_and_ai_guide.txt](trading_rules_and_ai_guide.txt) | คู่มือและกฎเกณฑ์การวิเคราะห์การเทรดของระบบ AutoTrade & Antigravity AI |
| [sandbox_rules_for_fun.txt](sandbox_rules_for_fun.txt) | กฎการเทรดโหมดทดลองเล่น (Experimental Sandbox Rules) สำหรับบัญชี Exness Demo |
| [prompt_current.txt](prompt_current.txt) | **Prompt บริบทระบบฉบับปัจจุบัน** สำหรับป้อนให้ AI เข้าใจภาพรวมระบบทั้งหมด (FastAPI, MT5 Live, XAU/USD, BTC 1m, Playbook) |
| [prompt_BTC.txt](prompt_BTC.txt) | Prompt บริบทระบบเวอร์ชันที่เน้นฝั่ง BTC / โหมดเทรดคริปโต |
| [prompt.txt](prompt.txt) | เอกสารข้อกำหนดตั้งต้น (Initial System Spec ระยะแรก — เก็บไว้ดูย้อนหลัง; ฉบับใช้งานจริงดู `prompt_current.txt`) |

---

## 3. โฟลเดอร์ความรู้และโครงข่ายความจำของ AI (Learning & Memory)

| โฟลเดอร์ / ไฟล์ | หน้าที่ / รายละเอียด |
| :--- | :--- |
| `ไฟล์ไว้เรียนรู้/` | **คลังความรู้ต้นทางสำหรับให้ Antigravity นำไปเรียนรู้และถอดสูตร** |
| ├─ `ไฟล์ไว้เรียนรู้/Demand_Supply/` | รูปตัวอย่าง Demand/Supply (RBR, DBD, DBR, RBD) และโค้ด PineScript (`pinescript_DS_zone.txt`) |
| ├─ `ไฟล์ไว้เรียนรู้/Fibo/` | โค้ด PineScript Fibonacci Multi-Swing (`pinescript_FIBO_1.txt`, `pinescript_FIBO_2.txt`) |
| ├─ [ไฟล์ไว้เรียนรู้/XAUUSD_LEARNING_SUMMARY.txt](ไฟล์ไว้เรียนรู้/XAUUSD_LEARNING_SUMMARY.txt) | สรุปองค์ความรู้การเทรด XAU/USD ที่กลั่นกรองแล้ว |
| └─ `ไฟล์ไว้เรียนรู้/เทคนิคเทรดโซนต่างๆ.pptx.pdf` | สไลด์ PDF เทคนิคการเทรดโซนต่างๆ |
| `memory/` | **โครงข่ายความจำ 3 ชั้นของ AI (Continuous Learning Memory)** |
| ├─ [memory/playbook.md](memory/playbook.md) | กฎสั่งการแม่บทที่คอมไพล์รวมศูนย์แล้ว (Tier 3) |
| ├─ [memory/playbook_core.md](memory/playbook_core.md) | กฎความปลอดภัยแกนกลางที่ใช้ร่วมกันทุกสินทรัพย์ |
| ├─ `memory/playbooks/` | โมดูลกฎแยกตามสินทรัพย์ (`xauusd_gold.md`, `us_equities.md` ฯลฯ) |
| └─ `memory/cases/` | แฟ้มถอดบทเรียนรายไม้ (Tier 2) แยกโฟลเดอร์ `XAUUSD/`, `BTCUSD/`, `EQUITIES/` |

---

## 4. คำสั่ง Skills และกติกาอัตโนมัติของ Antigravity (`.agents/`)

| พาธ | คำสั่ง / หน้าที่ |
| :--- | :--- |
| [.agents/skills/xauusd-ai-trader-workflow/SKILL.md](.agents/skills/xauusd-ai-trader-workflow/SKILL.md) | `/xauusd-ai-trader-workflow` — โหมด 2 (AI Trader Mode) สำหรับทองคำ XAU/USD |
| [.agents/skills/btcusd-ai-trader-workflow/SKILL.md](.agents/skills/btcusd-ai-trader-workflow/SKILL.md) | `/btcusd-ai-trader-workflow` — โหมด 2 (AI Trader Mode) สำหรับ BTC/USD (แยกอิสระจากทองคำ 100%) |
| [.agents/skills/xauusd-m5-execution-workflow/SKILL.md](.agents/skills/xauusd-m5-execution-workflow/SKILL.md) | `/xauusd-m5-execution-workflow` — โหมด 1 (Full Auto Loop) สำหรับทองคำ |
| [.agents/skills/setting-ai-trader/SKILL.md](.agents/skills/setting-ai-trader/SKILL.md) | `/setting-ai-trader` — ดูและตั้งค่า `.env`, บัญชี MT5, Lot, Risk, Spread แบบโต้ตอบ |
| [.agents/rules/project-docs.md](.agents/rules/project-docs.md) | กติกาอัตโนมัติให้ Antigravity ช่วยอัปเดต `PROJECT_MAP.md` และ `updates/` ทุกครั้งที่เพิ่มไฟล์สำคัญหรืออัปเดตใหญ่ |

---

## 5. สคริปต์เสริมและไฟล์อ้างอิงอื่นๆ

| โฟลเดอร์ / ไฟล์ | หน้าที่ / รายละเอียด |
| :--- | :--- |
| `scripts/` | สคริปต์เครื่องมือวิเคราะห์และจัดการข้อมูล: |
| ├─ [scripts/analyze_exits.py](scripts/analyze_exits.py) | วิเคราะห์จุดออก (Exit / MFE / MAE) ของประวัติการเทรด |
| ├─ [scripts/backfill_trade_metrics.py](scripts/backfill_trade_metrics.py) | เติมข้อมูลสถิติย้อนหลัง (Regime, MFE/MAE) ลงฐานข้อมูล |
| ├─ [scripts/export_journal.py](scripts/export_journal.py) | ส่งออกประวัติการเทรดเป็น CSV |
| ├─ [scripts/report_by_group.py](scripts/report_by_group.py) | สรุปผลงานเทรดแยกตามกลุ่ม/เวอร์ชัน/Session |
| └─ [scripts/organize_screenshots.py](scripts/organize_screenshots.py) | จัดระเบียบไฟล์ภาพแคปกราฟใน `screenshots/` |
| `ตัวอย่างเว็บ/` | ไฟล์ต้นแบบอ้างอิง (`Trading Journal Pro_ต้นแบบ.xlsx`) |
| `backup/` | โฟลเดอร์สำรองโค้ดกลยุทธ์เก่า (`strategy_v1_market_rejection`) |
| `images/` | ภาพตัวอย่างโครงสร้างโซน (`xauusd_demand_supply_zones.png`) |

---

## 6. ภาพรวมโฟลเดอร์โค้ดและข้อมูลหลักของระบบ

| โฟลเดอร์ / ไฟล์ | หน้าที่ / รายละเอียด |
| :--- | :--- |
| `src/analysis/` | โมดูลวิเคราะห์ตลาด: ทองคำ (`gold_strategy.py`, `gold_ai_context.py`), Regime/Sideway (`regime.py`, `regime_math.py`), แนวรับ–แนวต้าน (`zones.py`, `swings.py`), BTC (`btc_ai_context.py`, `btc_scalper.py`), และ Playbook Compiler |
| `src/execution/` | เชื่อมต่อ MT5 (`mt5_client.py`), สะพานส่งคำสั่ง AI (`ai_trader_bridge.py`, `agent_bridge.py`), และระบบเฝ้าระวังออเดอร์/เรดาร์ |
| `src/data/` | Adapter ดึงข้อมูลราคาจาก MT5 (`mt5_adapter.py`) และโมเดลข้อมูลแท่งเทียน (`base.py`) |
| `src/capture/` | ระบบเรนเดอร์ภาพ Snapshot กราฟสำหรับ Trading Journal |
| `config/` | การตั้งค่าระบบหลัก (`settings.py` รวมถึง `STRATEGY_VERSION`) และสเปกสินทรัพย์ (`symbols.yaml`) |
| `.env` / `.env.example` | ค่าตั้งค่าเฉพาะเครื่อง (เลขบัญชี MT5, Risk %, Regime Filter, โหมดเทรด) |
| `data_store/` | ฐานข้อมูล SQLite (`autotrade.db`), บันทึกคำสั่ง (`order_audit.jsonl`), และไฟล์ CSV ที่ Export |
| `screenshots/` | คลังภาพกราฟที่ระบบแคปอัตโนมัติ (รวม `screenshots/ai_trader/YYYY-MM/YYYY-MM-DD/`) |
| `tests/` | ชุดทดสอบอัตโนมัติ (`pytest`) สำหรับตรวจสอบความถูกต้องของทุกโมดูล |
| [run.py](run.py) | จุดเริ่มต้นรัน Web Dashboard (FastAPI ที่ `http://127.0.0.1:8000`) |
