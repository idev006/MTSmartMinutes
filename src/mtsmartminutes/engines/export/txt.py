"""Plain text, one line per sentence, the same shape as the command line output."""

from __future__ import annotations

from pathlib import Path

from mtsmartminutes.core.contracts import Run, Sentence, clock


def _time(ms: int, estimated: bool) -> str:
    return ("~" if estimated else "") + clock(ms / 1000)


class TxtExporter:
    def write(self, path: Path, run: Run, sentences: list[Sentence]) -> None:
        lines = []
        for part in run.parts:
            for s in (s for s in sentences if s.part == part.seq):
                start, end = _time(s.start_ms, s.start_estimated), _time(s.end_ms, s.end_estimated)
                mark = " [ไม่แน่ใจ]" if s.unsure else ""
                lines.append(f"[{start} - {end}] {s.text}{mark}")
            if part.state != "done":
                why = "ถอดเสียงผิดพลาด" if part.state == "failed" else "ยังถอดเสียงไม่เสร็จ"
                span = f"{clock(part.start_ms / 1000)} - {clock(part.end_ms / 1000)}"
                lines.append(f"[ขาดบางส่วนของช่วง {span}: {why}]")
        partial = path.with_name(path.name + ".partial")
        partial.write_text("\n".join(lines) + "\n", encoding="utf-8")
        partial.replace(path)


def create() -> TxtExporter:
    return TxtExporter()
