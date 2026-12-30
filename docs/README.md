# สารบัญเอกสารโครงการ Orange Pi PC Plus Auto-PA (PTC SmartVoice)

เอกสารทั้งหมดถูกจัดแยกเป็นหมวดหมู่ชัดเจนระหว่าง **กฎการทำงานประจำ** กับ **สถาปัตยกรรมระบบปัจจุบัน** ดังนี้:

| หมวดหมู่ | ที่อยู่ไฟล์ | รายละเอียด |
| :--- | :--- | :--- |
| **คู่มือรับช่วงต่อ** | [`docs/HANDOFF.md`](HANDOFF.md) | เริ่มบนคอมเครื่องใหม่, งานประจำ, แก้ปัญหา, สิ่งที่ต้องส่งต่อ |
| **ย้ายไป Pi ตัวใหม่** | [`docs/MOVE_BOARD.md`](MOVE_BOARD.md) | สำรอง ลง OS กู้คืน Tailscale และแก้เมื่อเข้าไม่ได้ |
| **คู่มือแก้โค้ดและเพิ่มบอร์ด** | [`docs/DEVELOPER_GUIDE.md`](DEVELOPER_GUIDE.md) | แก้ส่วนไหนที่ไฟล์ไหน, เพิ่ม ESP32/Pi ตัวใหม่, ควบคุมระยะไกล, โปรโตคอลบอร์ด |
| **กฎการทำงานประจำ (Workflow Rules)** | [`docs/rules/WORKFLOW_RULES.md`](rules/WORKFLOW_RULES.md) | กฎและขั้นตอนการทำงานของ Agent (Superpowers Workflow, TDD, Systematic Debugging, Verification Before Completion, Scope Isolation) |
| **ระบบปัจจุบัน (Current System)** | [`docs/system/CURRENT_SYSTEM.md`](system/CURRENT_SYSTEM.md) | โครงสร้างโค้ด `app/` ล่าสุด, `_tick_loop`, Serialized Queue, 3-Tier Thai TTS, Hardware Pinout, REST/WebSocket APIs, UI และ Deployment |
| **แผนภาพสถาปัตยกรรม (Diagrams)** | `docs/architecture/` | แผนภาพ Interactive HTML (`baseline.html`, `erd.html`, `workflow.html`) |
| **รายงานทดสอบ (Reports)** | `docs/reports/` | รายงานผลการทดสอบและ Benchmark (`OVERNIGHT_TEST_REPORT.md`, `*.json`) |
| **ข้อกำหนดและแผนงาน (Specs & Plans)** | `docs/superpowers/` | Design Specs (`specs/`) และ Implementation Plans (`plans/`) |
