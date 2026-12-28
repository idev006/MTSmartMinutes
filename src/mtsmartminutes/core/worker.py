"""The transcription process. It computes and reports; it never opens the database."""

from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event
from pathlib import Path

import psutil

from . import registry
from .config import AsrProfile, Config
from .contracts import SAMPLE_RATE, EngineError, TextSpan
from .service import sha256
from .text import group_spans

Segment = tuple[int, int, int]  # sequence, first sample, sample count


@dataclass(frozen=True)
class Job:
    config: Config
    profile: AsrProfile
    source: Path
    source_sha256: str
    cache: Path
    part_minutes: int
    pending: list[tuple[int, list[Segment]]] | None  # None: not planned yet


@dataclass(frozen=True)
class Stage:
    name: str  # audio, model, speech


@dataclass(frozen=True)
class PartsPlanned:
    parts: list[list[tuple[int, int]]]


@dataclass(frozen=True)
class EngineReady:
    engine: str


@dataclass(frozen=True)
class SegmentDone:
    part: int
    segment: int
    spans: list[TextSpan] | None  # None: skipped because it is silent


@dataclass(frozen=True)
class PartFailed:
    part: int
    trace: str


@dataclass(frozen=True)
class Failed:
    code: str
    trace: str = ""


@dataclass(frozen=True)
class Finished:
    pass


def make_parts(segments: list[tuple[int, int]], minutes: int) -> list[list[tuple[int, int]]]:
    """Group segments into parts that end at the first segment edge after the set length."""
    parts: list[list[tuple[int, int]]] = []
    for segment in segments:
        length = sum(count for _, count in parts[-1]) if parts else 0
        if not parts or length >= minutes * 60 * SAMPLE_RATE:
            parts.append([])
        parts[-1].append(segment)
    return parts


def ensure_cache(config: Config, source: Path, digest: str, cache: Path, denoise: bool) -> None:
    if cache.exists():
        return
    if not source.is_file():
        raise EngineError("SOURCE_MISSING")
    if sha256(source) != digest:
        raise EngineError("SOURCE_CHANGED")
    registry.create_media(config).write_cache(source, cache, denoise)


def safe_trace(error: BaseException) -> str:
    """Where it failed, without messages or values, which may hold private text."""
    frames = traceback.extract_tb(error.__traceback__)
    places = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames]
    return " > ".join([*places, type(error).__name__])


def main(connection: Connection, stop: Event, job: Job) -> None:
    # Without a console there are no standard streams, and model libraries print to them.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    if sys.platform == "win32":
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        _work(connection, stop, job)
    except EngineError as error:
        connection.send(Failed(error.code, safe_trace(error)))
    except (BrokenPipeError, EOFError):
        pass  # the program is gone
    except Exception as error:
        connection.send(Failed("INTERNAL", safe_trace(error)))
    connection.close()


def _work(connection: Connection, stop: Event, job: Job) -> None:
    connection.send(Stage("audio"))
    ensure_cache(job.config, job.source, job.source_sha256, job.cache, job.config.audio.denoise)
    media = registry.create_media(job.config)
    pending = job.pending
    if pending is None:
        parts = make_parts(media.plan(job.cache), job.part_minutes)
        if not parts:
            raise EngineError("MEDIA_UNREADABLE")
        connection.send(PartsPlanned(parts))
        pending = [
            (seq, [(i, start, count) for i, (start, count) in enumerate(part)])
            for seq, part in enumerate(parts)
        ]
    if stop.is_set():
        return
    connection.send(Stage("model"))
    try:
        engine = registry.create_asr(job.profile, job.config)
    except Exception as error:
        raise EngineError("MODEL_LOAD") from error
    connection.send(EngineReady(engine.name))
    connection.send(Stage("speech"))
    for part, segments in pending:
        for seq, start, count in segments:
            if stop.is_set():
                return
            try:
                samples = media.read_cache(job.cache, start, count)
                spans = None
                if not media.is_silent(samples):
                    offset = start / SAMPLE_RATE
                    limit = offset + count / SAMPLE_RATE
                    spans = [
                        TextSpan(offset + s.start, min(offset + s.end, limit), s.text)
                        for s in group_spans(engine.transcribe(samples))
                    ]
            except Exception as error:
                connection.send(PartFailed(part, safe_trace(error)))
                break
            connection.send(SegmentDone(part, seq, spans))
    connection.send(Finished())
