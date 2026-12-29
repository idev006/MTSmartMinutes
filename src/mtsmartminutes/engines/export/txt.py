"""Plain text: one line per sentence, or one paragraph per turn when the speakers are known."""

from __future__ import annotations

from pathlib import Path

from mtsmartminutes.core.contracts import EngineError, Part, Run, Sentence, clock

_PARAGRAPH_MS = 60_000  # a long speech gets a new time after this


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
        try:
            partial.write_text(text + "\n", encoding="utf-8")
            partial.replace(path)
        except PermissionError as error:
            raise EngineError("EXPORT_LOCKED") from error
        finally:
            partial.unlink(missing_ok=True)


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
    paragraphs: list[list[Sentence]] = []
    blocks: list[str] = []

    def close() -> None:
        for turn in paragraphs:
            start = "~" * turn[0].start_estimated + clock(turn[0].start_ms // 1000)[:8]
            who = names.get(turn[0].speaker_id, "ไม่ทราบผู้พูด")
            blocks.append(f"[{start}] {who}: {' '.join(_text(s) for s in turn)}")
        paragraphs.clear()

    # A turn may continue in the next part, but not over a part that is not finished.
    for part in run.parts:
        for s in (s for s in sentences if s.part == part.seq):
            first = paragraphs[-1][0] if paragraphs else None
            same = first is not None and first.speaker_id == s.speaker_id
            if same and s.start_ms - first.start_ms < _PARAGRAPH_MS:
                paragraphs[-1].append(s)
            else:
                paragraphs.append([s])
        if part.state != "done":
            close()
            blocks.append(_missing(part))
    close()
    return "\n\n".join(blocks)


def create() -> TxtExporter:
    return TxtExporter()
