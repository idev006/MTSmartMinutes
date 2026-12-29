"""Use cases that a shell (CLI now, desktop UI later) can call."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path

from . import registry
from .config import Config
from .contracts import TextSpan, Transcript
from .text import group_spans


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def transcribe_file(
    path: Path,
    config: Config,
    profile_name: str | None = None,
    start: float = 0.0,
    duration: float | None = None,
    on_progress: Callable[[float, float], None] = lambda done, total: None,
) -> Transcript:
    name = profile_name or config.asr.profile
    profile = config.asr.get(name)
    media = registry.create_media(config)
    samples = media.load(path, start, duration)
    segments = media.split(samples)
    total = sum(s.duration for s in segments)

    began = time.perf_counter()
    engine = registry.create_asr(profile, config)
    loaded = time.perf_counter()

    utterances: list[TextSpan] = []
    skipped: list[tuple[float, float]] = []
    done = 0.0
    for segment in segments:
        offset = start + segment.start
        if media.is_silent(segment.samples):
            skipped.append((offset, offset + segment.duration))
        else:
            spans = engine.transcribe(segment.samples)
            utterances += [
                TextSpan(round(offset + u.start, 2), round(offset + u.end, 2), u.text)
                for u in group_spans(spans)
            ]
        done += segment.duration
        on_progress(done, total)

    return Transcript(
        source_sha256=sha256(path),
        profile=name,
        engine=engine.name,
        audio_seconds=total,
        load_seconds=loaded - began,
        transcribe_seconds=time.perf_counter() - loaded,
        utterances=utterances,
        skipped_silence=skipped,
    )
