# MTSmartMinutes

ถอดเสียงประชุมภาษาไทยบน Windows โดยไฟล์เสียงไม่ออกจากเครื่อง
แผนงาน: [doc/design-brief.md](doc/design-brief.md) · การตัดสินใจ: [doc/decisions.md](doc/decisions.md)

## ติดตั้ง

ต้องมี Python 3.12 ขึ้นไป และ FFmpeg ใน PATH

```powershell
.venv\Scripts\python.exe -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
.venv\Scripts\python.exe -m pip install -e ".[dev,whisper]"
git config core.hooksPath .githooks
```

บรรทัดแรกและ `whisper` ใช้เฉพาะโปรไฟล์ `accurate` ถ้าใช้แค่ `fast` ติดตั้ง `.[dev]` ก็พอ
โมเดลดาวน์โหลดเองครั้งแรก ไปที่ `<data_dir>/models`

## ใช้งาน

```powershell
.venv\Scripts\mtsm.exe transcribe "samples\meeting.mp3"
.venv\Scripts\mtsm.exe compare "samples\meeting.mp3" --start 600 --duration 300 --reference "samples\meeting.txt"
```

ผลอยู่ใน `<data_dir>/results` เป็น `.txt` และ `.json` ตั้งชื่อด้วย hash ของไฟล์ต้นฉบับ

## ตั้งค่าและเปลี่ยนโมเดล

ค่าทั้งหมดอยู่ใน `config/default.toml` ค่าเฉพาะเครื่องใส่ใน `config/user.toml` เช่น

```toml
[asr]
profile = "typhoon"

[asr.profiles.typhoon]
adapter = "pythaiasr"
model = "typhoon_asr_edge"
```

โมเดลที่ `pythaiasr` ไม่มี: เพิ่มไฟล์ใน `src/mtsmartminutes/engines/asr/` ที่มีฟังก์ชัน `create`
แล้วเพิ่มหนึ่งบรรทัดใน `core/registry.py` เทสต์ชุดเดิมจะตรวจให้

## เทสต์

```powershell
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m pytest -m model
```

ชุดแรกเร็วและรันอัตโนมัติก่อน commit ชุดที่สองใช้โมเดลจริงทุกโปรไฟล์ รันก่อนเปลี่ยนโมเดลหรืออัปเดต `pythaiasr`
