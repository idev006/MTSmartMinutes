"""The transcription process. It computes and reports; it never opens the database."""

from __future__ import annotations

import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event
from pathlib import Path

import psutil

from . import registry
from .config import AsrProfile, Config
from .contracts import SAMPLE_RATE, EngineError, MediaEngine, TextSpan, Turn
from .service import sha256
from .text import group_spans

_BLIP = SAMPLE_RATE // 4  # nobody says a word in less
_AROUND = SAMPLE_RATE // 5  # a turn may begin or end this much beside the found time
_LONG_PAUSE = 30 * SAMPLE_RATE
_SHARD = 6 * SAMPLE_RATE // 10  # an uncertain voice shorter than this is no turn of its own
_GIVE_UP = 3  # failures in a row, after which the rest of a part is left for later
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
    people: int | None = None  # None: do not tell voices apart; 0: count them


@dataclass(frozen=True)
class Stage:
    name: str  # audio, speakers, model, speech
    share: float | None = None  # how much is done, when that is known


@dataclass(frozen=True)
class PartsPlanned:
    parts: list[list[tuple[int, int]]]
    who: dict[int, tuple[int, bool]]  # first sample of a segment: speaker, whether certain


@dataclass(frozen=True)
class AudioShort:
    """The file says that it is longer than the sound in it."""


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


def one_voice_each(
    turns: list[Turn], total: int, quietest: Callable[[int, int], int] | None = None
) -> list[Turn]:
    """Stretches that cover the recording, each with one speaker, cut in the pauses between.

    `quietest(start, end)` finds the best place for a cut; without it that is the middle.
    """
    stretches: list[Turn] = []
    for turn in turns:
        if stretches and turn.end <= stretches[-1].end:
            continue  # a word inside the turn of someone else
        if stretches and stretches[-1].speaker == turn.speaker:
            last = stretches[-1]
            longer = turn if turn.end - turn.start > last.end - last.start else last
            stretches[-1] = Turn(last.start, max(last.end, turn.end), turn.speaker, longer.sure)
        elif turn.end - turn.start >= (_BLIP if turn.sure else _SHARD) or not stretches:
            stretches.append(turn)
    if not stretches:
        return []
    edges = [0]
    for a, b in zip(stretches, stretches[1:], strict=False):
        cut = (a.end + b.start) // 2
        low = max(min(a.end, b.start) - _AROUND, edges[-1], a.start)
        high = min(max(a.end, b.start) + _AROUND, b.end)
        if quietest and low < high <= low + _LONG_PAUSE:
            cut = quietest(low, high)
        edges.append(max(cut, edges[-1]))
    edges.append(total)
    return [
        Turn(start, end, turn.speaker, turn.sure)
        for turn, start, end in zip(stretches, edges[:-1], edges[1:], strict=True)
        if end > start
    ]


def ensure_cache(config: Config, source: Path, digest: str, cache: Path, denoise: bool) -> None:
    media = registry.create_media(config)
    if media.is_whole(cache):
        return
    if not source.is_file():
        raise EngineError("SOURCE_MISSING")
    if sha256(source) != digest:
        raise EngineError("SOURCE_CHANGED")
    media.write_cache(source, cache, denoise)


def _is_short(media: MediaEngine, source: Path, cache: Path) -> bool:
    if not source.is_file():
        return False
    claimed, real = media.describe(source)[1], media.length(cache) / SAMPLE_RATE
    return claimed is not None and claimed - real > max(2.0, 0.02 * claimed)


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
    except BrokenPipeError:
        pass  # the program is gone
    except Exception as error:
        connection.send(Failed("INTERNAL", safe_trace(error)))
    connection.close()


def _plan(connection: Connection, stop: Event, job: Job, media: MediaEngine) -> PartsPlanned | None:
    """The segments to transcribe; None when the user stopped the work."""
    total = media.length(job.cache)
    if not total:
        raise EngineError("MEDIA_UNREADABLE")
    stretches = [Turn(0, total, 0)]
    if job.people is not None:

        def progress(share: float) -> bool:
            connection.send(Stage("speakers", share))
            return not stop.is_set()

        connection.send(Stage("speakers", 0.0))
        try:
            diarizer = registry.create_diarizer(job.config)
        except EngineError:
            raise
        except Exception as error:
            raise EngineError("MODEL_LOAD") from error
        turns = diarizer.turns(
            lambda start, count: media.read_cache(job.cache, start, count),
            total,
            job.people,
            progress,
        )
        if turns is None:
            return None
        stretches = one_voice_each(
            turns, total, lambda start, end: media.quietest(job.cache, start, end)
        ) or [Turn(0, total, 0, sure=False)]
    segments, who = [], {}
    for stretch in stretches:
        cuts = media.plan(job.cache, stretch.start, stretch.end - stretch.start)
        segments += cuts
        if job.people is not None:
            who |= {start: (stretch.speaker, stretch.sure) for start, _ in cuts}
    return PartsPlanned(make_parts(segments, job.part_minutes), who)


def _work(connection: Connection, stop: Event, job: Job) -> None:
    connection.send(Stage("audio"))
    ensure_cache(job.config, job.source, job.source_sha256, job.cache, job.config.audio.denoise)
    media = registry.create_media(job.config)
    if _is_short(media, job.source, job.cache):
        connection.send(AudioShort())
    pending = job.pending
    if pending is None:
        planned = _plan(connection, stop, job, media)
        if planned is None:
            return
        connection.send(planned)
        parts = planned.parts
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
        failures = 0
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
                        TextSpan(offset + s.start, min(offset + s.end, limit), s.text, s.doubt)
                        for s in group_spans(engine.transcribe(samples))
                    ]
            except Exception as error:
                connection.send(PartFailed(part, safe_trace(error)))
                failures += 1
                if failures == _GIVE_UP:
                    break
                continue
            failures = 0
            connection.send(SegmentDone(part, seq, spans))
    connection.send(Finished())
