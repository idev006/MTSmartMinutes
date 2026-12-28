"""Plain text: one line per sentence, or one paragraph per turn when the speakers are known."""

from __future__ import annotations

from itertools import groupby
from pathlib import Path

from mtsmartminutes.core.contracts import Part, Run, Sentence, clock


def _time(ms: int, estimated: bool) -> str:
    return ("~" if estimated else "") + clock(ms / 1000)


def _text(sentence: Sentence) -> str:
    return sentence.text + (" [ไม่แน่ใจ]" if sentence.unsure else "")


def _missing(part: Part) -> str:
    why = "ถอดเสียงผิดพลาด" if part.state == "failed" else "ยังถอดเสียงไม่เสร็จ"
    span = f"{clock(part.start_ms / 1000)} - {clock(part.end_ms / 1000)}"
    return f"[ขาดบางส่วนของช่วง {span}: {why}]"


class TxtExporter:
    def write(self, path: Path, run: Run, sentences: list[Sentence]) -> None:
        text = _by_speaker(run, sentences) if run.speakers else _by_sentence(run, sentences)
        partial = path.with_name(path.name + ".partial")
        partial.write_text(text + "\n", encoding="utf-8")
        partial.replace(path)


def _by_sentence(run: Run, sentences: list[Sentence]) -> str:
    lines = []
    for part in run.parts:
        for s in (s for s in sentences if s.part == part.seq):
            start, end = _time(s.start_ms, s.start_estimated), _time(s.end_ms, s.end_estimated)
            lines.append(f"[{start} - {end}] {_text(s)}")
        if part.state != "done":
            lines.append(_missing(part))
    return "\n".join(lines)


def _by_speaker(run: Run, sentences: list[Sentence]) -> str:
    names = {speaker.id: speaker.title for speaker in run.speakers}
    # A turn may continue in the next part, but not over a part that is not finished.
    items: list[Sentence | Part] = []
    for part in run.parts:
        items += [s for s in sentences if s.part == part.seq]
        items += [part] if part.state != "done" else []
    blocks = []
    for who, turn in groupby(items, lambda i: -1 if isinstance(i, Part) else i.speaker_id):
        turn = list(turn)
        if who == -1:
            blocks += [_missing(part) for part in turn]
            continue
        start = clock(turn[0].start_ms // 1000)[:8]
        text = " ".join(_text(s) for s in turn)
        blocks.append(f"[{start}] {names.get(who, 'ไม่ทราบผู้พูด')}: {text}")
    return "\n\n".join(blocks)


def create() -> TxtExporter:
    return TxtExporter()
