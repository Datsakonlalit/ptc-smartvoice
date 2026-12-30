# ติดตั้งเครื่องแม่ Master PC (Windows)

## ขั้นตอนการใช้งาน
1. ติดตั้ง Python 3.11+ และ Tailscale for Windows แล้วเปิด MagicDNS + HTTPS Certificates
2. ดับเบิลคลิก **`PTC_SmartVoice_Manager.bat`** เพื่อเปิดโปรแกรม Setup Studio หรือดับเบิลคลิก **`install_master.bat`** เพื่อสร้างไฟล์ `.env`, เปิด Tailscale Funnel และลงทะเบียน Auto-Start
3. ดับเบิลคลิก **`start_master.bat`** เพื่อรันเซิร์ฟเวอร์ Master แบบต่อเนื่อง (รีสตาร์ตอัตโนมัติใน 5 วินาทีหากโปรเซสหยุด)
4. นำค่า **NODE_TOKEN** ไปตั้งค่าบอร์ดลูก (Orange Pi) และเปิดลิงก์ Tailscale Funnel บนมือถือเพื่อควบคุมจากนอกวง LAN
