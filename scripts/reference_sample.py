"""Cut a meeting sample, draft its text, and turn the corrected text into a reference.

prepare FILE     five clips, a model draft and a page for listening and correcting
finish FOLDER    scoring audio and text from the corrected reference.json

Everything stays in the program's data folder, never in the repository.
The method is described in doc/04-test-strategy.md.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

from mtsmartminutes.core import registry
from mtsmartminutes.core.config import load_config
from mtsmartminutes.core.contracts import SAMPLE_RATE
from mtsmartminutes.core.service import sha256
from mtsmartminutes.core.text import group_spans

POSITIONS = (0.05, 0.25, 0.50, 0.75, 0.95)
CLIP_SEC = 120.0
SEARCH_SEC = 5.0  # an edge may move this far to reach a pause
GAP_SEC = 1.0
PAGE = Path(__file__).with_name("reference_editor.html")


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
    if (folder / "reference.json").exists():
        raise ValueError(f"{folder} already holds corrected text; move it away first")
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
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    page = PAGE.read_text(encoding="utf-8").replace("/*DATA*/null", text)
    (folder / "draft.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (folder / "edit.html").write_text(page, encoding="utf-8")
    return folder / "edit.html"


def finish(folder: Path) -> Path:
    data = json.loads((folder / "reference.json").read_text(encoding="utf-8"))
    draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
    rows = data["rows"]
    if data["id"] != draft["id"] or len(rows) != sum(len(c["rows"]) for c in draft["clips"]):
        raise ValueError("reference.json belongs to another sample")
    left = sum(not (row["done"] or row["unclear"]) for row in rows)
    if left:
        raise ValueError(f"{left} rows have not been checked yet")
    joined, lines = [], []
    for number, clip in enumerate(draft["clips"], 1):
        audio = read_wav(folder / clip["file"])
        kept = [row for row in rows if row["clip"] == number and not row["unclear"]]
        if not kept:
            continue
        spoken = np.concatenate(
            [audio[int(r["start"] * SAMPLE_RATE) : int(r["end"] * SAMPLE_RATE)] for r in kept]
        )
        text = " ".join(row["text"].strip() for row in kept)
        write_wav(folder / f"score-{number}.wav", spoken)
        (folder / f"score-{number}.txt").write_text(text, encoding="utf-8")
        joined += [spoken, np.zeros(int(GAP_SEC * SAMPLE_RATE), np.float32)]
        lines.append(text)
    if not lines:
        raise ValueError("every row is marked unclear")
    write_wav(folder / "score.wav", np.concatenate(joined[:-1]))
    (folder / "score.txt").write_text("\n".join(lines), encoding="utf-8")
    return folder / "score.wav"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reference_sample")
    commands = parser.add_subparsers(required=True)
    for name, handler in (("prepare", prepare), ("finish", finish)):
        command = commands.add_parser(name)
        command.add_argument("path", type=Path)
        command.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    try:
        print(args.handler(args.path))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
