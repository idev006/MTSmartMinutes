"""Thai wording for states and error codes that Core reports."""

ERRORS = {
    "ALREADY_OPEN": "โปรแกรมเปิดอยู่แล้ว ให้ใช้หน้าต่างเดิม",
    "SOURCE_MISSING": "ไม่พบไฟล์เสียงต้นฉบับ อาจถูกย้ายหรือลบ ให้นำไฟล์กลับมาที่เดิมหรือเปิดไฟล์นั้นใหม่",
    "SOURCE_CHANGED": "ไฟล์ต้นฉบับถูกแก้หลังนำเข้า ให้เปิดไฟล์นั้นเป็นการประชุมใหม่",
    "MEDIA_UNREADABLE": "อ่านเสียงจากไฟล์นี้ไม่ได้ ไฟล์อาจเสียหรือไม่มีเสียง",
    "FFMPEG_MISSING": "ไม่พบ FFmpeg ให้ติดตั้งหรือแก้ค่า audio.ffmpeg ใน config/user.toml",
    "MODEL_LOAD": "โหลดโมเดลไม่ได้ ครั้งแรกต้องต่ออินเทอร์เน็ต ถ้าต่ออยู่แล้วให้ปิดโปรแกรมอื่นเพื่อเพิ่มหน่วยความจำ",
    "MODEL_CHANGED": "โมเดลในเครื่องต่างจากตอนเริ่มถอด ให้เริ่มถอดใหม่เพื่อไม่ให้ผลสองโมเดลปนกัน",
    "WORKER_DIED": "การถอดเสียงหยุดเอง หน่วยความจำอาจไม่พอ ให้ปิดโปรแกรมอื่นแล้วกดทำต่อ",
    "DISK_FULL": "พื้นที่ดิสก์ไม่พอสำหรับไฟล์เสียงชั่วคราว",
    "DB_NEWER": "ข้อมูลนี้สร้างด้วยโปรแกรมรุ่นใหม่กว่า ให้อัปเดตโปรแกรมก่อน",
    "SPLIT_EMPTY": "แยกตรงนี้ไม่ได้ ทั้งสองส่วนต้องมีข้อความ",
    "MERGE_PARTS": "รวมประโยคข้ามช่วงงานไม่ได้",
    "SENTENCE_GONE": "ประโยคนี้ไม่มีอยู่แล้ว ข้อความที่พิมพ์ยังไม่ถูกบันทึก",
}
STATES = {
    None: "ยังไม่ถอดเสียง",
    "queued": "รอคิว",
    "running": "กำลังถอด",
    "completed": "ถอดเสร็จ",
    "incomplete": "ถอดไม่ครบ",
    "cancelled": "ยกเลิกแล้ว",
    "failed": "ผิดพลาด",
    "interrupted": "ค้างอยู่",
}
PARTS = {"pending": "รอ", "running": "กำลังถอด", "done": "ถอดเสร็จ", "failed": "ผิดพลาด"}
STAGES = {
    "audio": "กำลังเตรียมเสียง",
    "model": "กำลังโหลดโมเดล",
    "speech": "กำลังถอดเสียง",
}


def error_text(code: str) -> str:
    return ERRORS.get(code, "เกิดข้อผิดพลาดที่ไม่คาด รายละเอียดอยู่ในโฟลเดอร์ logs") + f"  ({code})"


def short_time(ms: int) -> str:
    seconds = ms // 1000
    hours, minutes, seconds = seconds // 3600, seconds // 60 % 60, seconds % 60
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"
