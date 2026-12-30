# PTC SmartVoice

ระบบประกาศเสียงตามสายแบบโอเพนซอร์ส: Orange Pi หนึ่งเครื่องคุมบอร์ดลำโพง ESP32-C3 ได้หลายโซน ตั้งเวลา พิมพ์ข้อความให้พูดภาษาไทย และสั่งจากมือถือได้

*An open-source public-address system for schools: one Orange Pi schedules and speaks Thai announcements, and plays them on any number of ESP32-C3 speaker boards over Wi-Fi.*

![ภาพรวมระบบ](docs/manuals/system-overview.png)

## ลองบนคอมก่อน ไม่ต้องมีบอร์ด
ต้องมี Python 3.11 ขึ้นไป และ [ffmpeg](https://ffmpeg.org) ใน PATH

```
pip install -r requirements.txt
python main.py
```

แล้วเปิด <http://localhost:8000>

## ใช้จริง
| อยากทำอะไร | ไปที่ |
| :--- | :--- |
| ต่อสาย ESP32-C3 + PCM5102 | [firmware/esp32c3_pa_node/README.md](firmware/esp32c3_pa_node/README.md) |
| เตรียมคอม Windows และดูแลระบบ | [docs/HANDOFF.md](docs/HANDOFF.md) |
| ย้ายไป Pi ตัวใหม่ และใช้จากทางไกล | [docs/MOVE_BOARD.md](docs/MOVE_BOARD.md) |
| แก้โค้ดหรือเพิ่มบอร์ดชนิดใหม่ | [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md) |
| ดูฟีเจอร์ทั้งหมด | [FEATURE_MAP.md](FEATURE_MAP.md) |

## ติดตั้งโปรแกรม PTC Voice บนคอม Windows
**ถ้าต้องการแค่ประกาศหรือตั้งเวลา ไม่ต้องติดตั้งอะไร** เปิดหน้าเว็บของระบบแล้วเข้าสู่ระบบ

### อาจารย์วิทยาลัยเทคนิคแพร่
1. โหลด **[PTC-SmartVoice.zip](https://github.com/Datsakonlalit/ptc-smartvoice/releases/latest/download/PTC-SmartVoice.zip)** คลิกขวาที่ไฟล์ เลือก **แยกทั้งหมด (Extract All)**
2. ลง [Python](https://www.python.org/downloads/) ติ๊ก **Add python.exe to PATH** แล้วกด Install Now
3. เปิดโฟลเดอร์ `PTC-SmartVoice` ดับเบิลคลิก `1 Setup New PC.bat` รอจนขึ้น "พร้อมใช้แล้ว"
4. ดับเบิลคลิก `2 PTC Voice.bat` ครั้งต่อไปเปิดไฟล์นี้ไฟล์เดียว
5. ใส่รหัสตามไฟล์ `0 วิธีติดตั้ง.txt` ขอรหัสจากผู้ดูแลระบบ ในไฟล์ที่โหลดไม่มีรหัส

ถ้า Windows ขึ้น "Windows protected your PC" กด **More info → Run anyway** ได้เฉพาะไฟล์ที่โหลดจากลิงก์ด้านบน

### คนอื่นที่นำไปใช้
ไฟล์ด้านบนตั้งค่าไว้สำหรับวิทยาลัยเทคนิคแพร่ ถ้าใช้ที่อื่น ให้สร้างโปรแกรมเองจากซอร์สโค้ด
1. กด **Code → Download ZIP** แล้วแยกไฟล์
2. ลง [Python](https://www.python.org/downloads/) 3.11 ขึ้นไป (ติ๊ก **Add python.exe to PATH**), [Rust](https://rustup.rs) และ Visual Studio Build Tools แบบ C++
3. สร้างโฟลเดอร์ `dist` แล้วเปิด `tools/build_ptc_voice.bat` รอจนขึ้น `DONE`
4. เปิด `1 Setup New PC.bat` รอจนขึ้น "พร้อมใช้แล้ว" แล้วเปิด `2 PTC Voice.bat`

## ก่อนใช้กับของจริง
- ตั้งรหัสผ่านของตัวเองทุกตัว ใน `.env` และบัญชี root ของ Pi
- IP `192.168.100.254` ในโค้ดเป็นตัวอย่างของ "เครื่องที่ห้ามแตะ" เปลี่ยนหรือลบได้ตามเครือข่ายของคุณ
- เสียงพูดใช้บริการออนไลน์ของ Microsoft ผ่าน `edge-tts` ข้อความประกาศจึงถูกส่งออกไปนอกเครือข่าย
- งานต่อไฟฟ้า 220 V เข้าเครื่องขยายเสียงควรให้ช่างไฟฟ้าทำ

## ก่อนส่งโค้ดกลับมา
รัน `python -m pytest tests -q` ชุดทดสอบมีข้อเก่าที่อ้างถึงไฟล์รุ่นแรกซึ่งไม่ได้อยู่ใน repo นี้ จึงไม่ผ่านราว 30 ข้ออยู่แล้ว ดูเฉพาะข้อที่เพิ่งไม่ผ่านหลังแก้

## สัญญาอนุญาต
โค้ดใช้สัญญา [MIT](LICENSE) ส่วน `static/code/vendor` เป็น CodeMirror (MIT) ของผู้พัฒนาเดิม

ชื่อและตราของวิทยาลัยเทคนิคแพร่ไม่อยู่ในสัญญานี้ ถ้านำไปใช้ที่อื่น ให้เปลี่ยนเป็นของหน่วยงานตัวเอง
