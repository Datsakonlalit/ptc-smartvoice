# Tier 3: ติดตั้งบอร์ดลูก Orange Pi Child Edge Node (1-Command 24/7)

## คำสั่งติดตั้งต่อ 1 บอร์ด
```bash
sudo bash install_child.sh \
  --zone "อาคารอำนวยการ" \
  --master "100.x.x.x" \
  --token "<NODE_TOKEN_จากเครื่องแม่>" \
  --pin PA20
```
*(หากมี Tailscale Auth Key สามารถต่อท้าย `--ts-authkey "tskey-auth-..."` เพื่อเชื่อมต่ออัตโนมัติแบบไม่ต้องกดลิงก์)*

## สิ่งที่สคริปต์ตั้งค่าให้ครบ 24/7
- ปิด Wi-Fi Power Save ถาวร (`wifi.powersave = 2`) ลดอาการหลุด/Packet Drop
- ติดตั้งและเปิดใช้งาน Tailscale Mesh VPN (`100.x.x.x`) ข้ามวง Wi-Fi / VLAN ฟรี 0 บาท
- เขียนไฟล์ `/etc/ptc-smartvoice-child.env` (`NODE_ROLE=child`, `RELAY_GPIO_PIN=PA20`, `CHILD_CACHE_MAX_MB=500`)
- สร้างและเปิด `ptc-smartvoice-child.service` พร้อม `StartLimitIntervalSec=0`, `Restart=always`, `RestartSec=5` กู้คืนตัวเองอัตโนมัติตลอดปี

## ตรวจสอบสถานะบอร์ดลูก
```bash
sudo systemctl status ptc-smartvoice-child.service
sudo journalctl -u ptc-smartvoice-child.service -f
```
