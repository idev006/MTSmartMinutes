# MTSmartMinutes

ถอดเสียงประชุมภาษาไทยบน Windows โดยไฟล์เสียงไม่ออกจากเครื่อง
เอกสารโครงการ: [doc/README.md](doc/README.md) · การตัดสินใจ: [doc/decisions.md](doc/decisions.md)

ติดตั้งบนเครื่องผู้ใช้จากไฟล์ zip: [doc/07-install-guide.md](doc/07-install-guide.md) · รับช่วงโครงการ: [doc/08-handoff.md](doc/08-handoff.md)

## ติดตั้งสำหรับพัฒนา

ต้องมี Python 3.12 ขึ้นไป และ FFmpeg ใน PATH

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev,whisper]"
git config core.hooksPath .githooks
```

บรรทัดแรกและ `whisper` ใช้เฉพาะโปรไฟล์ `accurate` โปรไฟล์อื่นติดตั้งแค่ `.[dev]` ก็พอ
ข้อมูลทั้งหมดเก็บใน `F:/MTSmartMinutes-data` ถ้าเครื่องไม่มีไดรฟ์นี้ ให้สร้าง `config/user.toml` ก่อนเปิดโปรแกรม:

```toml
[app]
data_dir = "D:/MTSmartMinutes-data"
```

โมเดลดาวน์โหลดเองครั้งแรก ไปที่ `<data_dir>/models`

โมเดลแยกผู้พูดต้องวางเองครั้งเดียว จากหน้า releases ของ [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/releases)

| ไฟล์ | วางใน `<data_dir>/models/diarization/` |
|---|---|
| `sherpa-onnx-pyannote-segmentation-3-0.tar.bz2` (tag `speaker-segmentation-models`) | แตกไฟล์ใน `segmentation/` |
| `wespeaker_en_voxceleb_CAM++.onnx` (tag `speaker-recongition-models`) | `embedding/` |

ตรวจว่าทุกส่วนใช้ได้: `.venv\Scripts\mtsm.exe check`

## ใช้งาน

```powershell
.venv\Scripts\mtsm.exe transcribe "input\meeting.mp3"
.venv\Scripts\mtsm.exe compare "input\meeting.mp3" --start 600 --duration 300 --reference "input\meeting.txt"
```

ผลอยู่ใน `<data_dir>/results` เป็น `.txt` และ `.json` ตั้งชื่อด้วย hash ของไฟล์ต้นฉบับ

## โปรแกรมหน้าต่าง

```powershell
.venv\Scripts\mtsm-app.exe
```

เปิดหรือลากไฟล์เสียงมาวาง ตรวจแก้ระหว่างที่ยังถอดอยู่ได้ การแก้บันทึกเองหลังหยุดพิมพ์ 1 วินาที
กด Enter เมื่อประโยคถูกต้องเพื่อไปประโยคถัดไป กด Ctrl+Enter กลางประโยคเพื่อแยก กด Backspace ที่ต้นประโยคหรือ Delete ที่ท้ายประโยคเพื่อรวม และ Ctrl+Z เพื่อย้อนกลับ
โปรแกรมบอกว่าใครพูด: กด "ผู้พูด" เพื่อฟังเสียงแต่ละคนและตั้งชื่อครั้งเดียวทั้งเอกสาร ประโยคที่ผิดคนกดชื่อบนการ์ดหรือ Alt+1 ถึง Alt+9
ฟังไม่ออกกด F10 ฟังซ้ำกด F9 และกด "ตรวจที่น่าสงสัยก่อน" เพื่อเริ่มจากประโยคที่โปรแกรมไม่มั่นใจ
ปิดโปรแกรมระหว่างถอดแล้วเปิดใหม่ กด "ถอดเสียงต่อ" ได้ ข้อมูลอยู่ใน `<data_dir>/mtsm.db`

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
