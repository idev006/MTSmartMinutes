"""Cut a meeting sample, draft its text, and turn the corrected text into a reference.

prepare FILE     five clips and a model draft, opened in the program for checking
open FOLDER      only the last step of prepare, if the program was running then
finish FOLDER    scoring audio and text from the sentences checked in the program

Everything stays in the program's data folder, never in the repository.
The method is described in doc/04-test-strategy.md.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import wave
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import numpy as np

from mtsmartminutes.core import registry
from mtsmartminutes.core.config import load_config
from mtsmartminutes.core.contracts import SAMPLE_RATE, EngineError, Sentence, TextSpan
from mtsmartminutes.core.jobs import CoreEngine
from mtsmartminutes.core.service import sha256
from mtsmartminutes.core.store import Store
from mtsmartminutes.core.text import group_spans

POSITIONS = (0.05, 0.25, 0.50, 0.75, 0.95)
CLIP_SEC = 120.0
SEARCH_SEC = 5.0  # an edge may move this far to reach a pause
GAP_SEC = 1.0
SAMPLE = "ตัวอย่างวัดความแม่น.wav"  # its name is the title in the program


def quiet_point(samples: np.ndarray, target: float) -> int:
    """Middle of the quietest 300 ms near a time, so that no word is cut."""
    frame, width = SAMPLE_RATE // 50, 15
    first = max(0, int((target - SEARCH_SEC) * SAMPLE_RATE))
    window = samples[first : int((target + SEARCH_SEC) * SAMPLE_RATE)]
    count = len(window) // frame
    energy = np.mean(window[: count * frame].reshape(count, frame) ** 2, axis=1)
    smooth = np.convolve(energy, np.ones(width), mode="valid")
    return first + (int(np.argmin(smooth)) * 2 + width) * frame // 2


def choose_clips(samples: np.ndarray) -> list[tuple[int, int]]:
    """Clip edges from the audio alone, before any model result is seen."""
    total = len(samples) / SAMPLE_RATE
    if total < len(POSITIONS) * (CLIP_SEC + 2 * SEARCH_SEC) * 1.5:
        raise ValueError("the recording is too short for five separate clips")
    clips = []
    for position in POSITIONS:
        start = min(position * total, total - CLIP_SEC - SEARCH_SEC)
        clips.append((quiet_point(samples, start), quiet_point(samples, start + CLIP_SEC)))
    return clips


def write_wav(path: Path, samples: np.ndarray) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as source:
        return np.frombuffer(source.readframes(source.getnframes()), "<i2") / np.float32(32767)


def draft_rows(engine, media, samples: np.ndarray) -> list[dict]:
    """Model sentences whose times are stretched to cover the whole clip."""
    spans = []
    for segment in media.split(samples):
        if not media.is_silent(segment.samples):
            for span in group_spans(engine.transcribe(segment.samples)):
                spans.append((segment.start + span.start, segment.start + span.end, span.text))
    if not spans:
        raise ValueError("a clip has no recognised speech; choose another position")
    edges = [0.0]
    edges += [(a[1] + b[0]) / 2 for a, b in zip(spans, spans[1:], strict=False)]
    edges.append(len(samples) / SAMPLE_RATE)
    return [
        {"start": round(edges[i], 2), "end": round(edges[i + 1], 2), "text": span[2]}
        for i, span in enumerate(spans)
    ]


def prepare(source: Path) -> Path:
    config = load_config()
    media = registry.create_media(config)
    folder = Path(config.app.data_dir) / "reference" / sha256(source)[:12]
    if (folder / "draft.json").exists():
        raise ValueError(f"{folder} already holds a sample; move it away first")
    folder.mkdir(parents=True, exist_ok=True)
    samples = media.load(source)
    clips = choose_clips(samples)
    profile = config.asr.profile
    engine = registry.create_asr(config.asr.get(profile), config)
    data = {"id": folder.name, "draft_profile": profile, "clips": []}
    for number, (start, end) in enumerate(clips, 1):
        name = f"clip-{number}.wav"
        write_wav(folder / name, samples[start:end])
        rows = draft_rows(engine, media, samples[start:end])
        data["clips"].append(
            {"file": name, "source_start": round(start / SAMPLE_RATE, 2), "rows": rows}
        )
        print(f"clip {number}: {(end - start) / SAMPLE_RATE:.1f} s, {len(rows)} rows", flush=True)
    (folder / "draft.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return open_sample(folder)


def open_sample(folder: Path) -> Path:
    """Join the clips into one recording and open it with the draft; each clip is one part."""
    draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
    if "run" in draft:
        raise ValueError("this sample is already in the program")
    clips = [read_wav(folder / clip["file"]) for clip in draft["clips"]]
    parts, start = [], 0
    for clip, audio in zip(draft["clips"], clips, strict=True):
        offset = start / SAMPLE_RATE
        spans = [TextSpan(offset + r["start"], offset + r["end"], r["text"]) for r in clip["rows"]]
        parts.append((start, len(audio), spans))
        start += len(audio)
    write_wav(folder / SAMPLE, np.concatenate(clips))
    core = CoreEngine(load_config())
    try:
        profile = draft["draft_profile"]
        draft["run"] = core.import_transcript(folder / SAMPLE, profile, parts).result()
    finally:
        core.close()
    (folder / "draft.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    return folder / SAMPLE


def checked_sentences(run: int) -> list[Sentence]:
    """Read from a copy, so the program may stay open."""
    source = Path(load_config().app.data_dir) / "mtsm.db"
    with tempfile.TemporaryDirectory(dir=source.parent) as folder:
        target = Path(folder) / "copy.db"
        with (
            closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(target)) as copy,
        ):
            original.backup(copy)
        with closing(Store(target)) as store:
            return store.sentences(run)


def leave_out_guesses(rows: list[Sentence]) -> list[Sentence]:
    """A cut placed by a split is a guess: what touches an unsure sentence there is unsure too."""
    rows = list(rows)
    order = range(1, len(rows))
    for n in (*order, *reversed(order)):
        first, second = rows[n - 1], rows[n]
        guessed = first.end_estimated or second.start_estimated
        if guessed and first.part == second.part and first.unsure != second.unsure:
            rows[n - 1], rows[n] = replace(first, unsure=True), replace(second, unsure=True)
    return rows


def finish(folder: Path) -> Path:
    draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
    if "run" not in draft:
        raise ValueError("this sample has not been opened in the program")
    rows = checked_sentences(draft["run"])
    left = sum(not (row.reviewed or row.unsure) for row in rows)
    if left:
        raise ValueError(f"{left} sentences have not been checked yet")
    audio = read_wav(folder / SAMPLE)
    rows = leave_out_guesses(rows)
    joined, lines = [], []
    for part in range(len(draft["clips"])):
        kept = [row for row in rows if row.part == part and not row.unsure]
        if not kept:
            continue
        edges = [(r.start_ms * SAMPLE_RATE // 1000, r.end_ms * SAMPLE_RATE // 1000) for r in kept]
        spoken = np.concatenate([audio[start:end] for start, end in edges])
        text = " ".join(row.text.strip() for row in kept)
        write_wav(folder / f"score-{part + 1}.wav", spoken)
        (folder / f"score-{part + 1}.txt").write_text(text, encoding="utf-8")
        joined += [spoken, np.zeros(int(GAP_SEC * SAMPLE_RATE), np.float32)]
        lines.append(text)
    if not lines:
        raise ValueError("every sentence is marked unsure")
    write_wav(folder / "score.wav", np.concatenate(joined[:-1]))
    (folder / "score.txt").write_text("\n".join(lines), encoding="utf-8")
    return folder / "score.wav"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reference_sample")
    commands = parser.add_subparsers(required=True)
    for name, handler in (("prepare", prepare), ("open", open_sample), ("finish", finish)):
        command = commands.add_parser(name)
        command.add_argument("path", type=Path)
        command.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    try:
        print(args.handler(args.path))
    except EngineError as exc:
        print(f"error: {exc.code}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
