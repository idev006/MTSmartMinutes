"""Types and interfaces shared between layers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16_000


def clock(seconds: float) -> str:
    minutes, rest = divmod(round(seconds, 2), 60)
    return f"{int(minutes // 60):02}:{int(minutes % 60):02}:{rest:05.2f}"


class EngineError(Exception):
    """A failure with a stable code that a shell turns into a message."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TextSpan:
    """Recognised text with times in seconds."""

    start: float
    end: float
    text: str
    doubt: float | None = None  # 0-1, how likely the text is wrong, when the engine can tell


@dataclass(frozen=True)
class Turn:
    """One person speaks from `start` to `end`, in samples; `speaker` counts from 0."""

    start: int
    end: int
    speaker: int
    sure: bool = True


@dataclass(frozen=True)
class AudioSegment:
    start_sample: int
    samples: np.ndarray

    @property
    def start(self) -> float:
        return self.start_sample / SAMPLE_RATE

    @property
    def duration(self) -> float:
        return len(self.samples) / SAMPLE_RATE


@dataclass(frozen=True)
class Transcript:
    source_sha256: str
    profile: str
    engine: str
    audio_seconds: float
    load_seconds: float
    transcribe_seconds: float
    utterances: list[TextSpan]
    skipped_silence: list[tuple[float, float]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(u.text for u in self.utterances)


@dataclass(frozen=True)
class Speaker:
    """A voice found in a recording; `name` is empty until the user gives one."""

    id: int
    seq: int
    name: str

    @property
    def letter(self) -> str:
        return chr(ord("A") + self.seq) if self.seq < 26 else str(self.seq + 1)

    @property
    def title(self) -> str:
        return self.name or f"ผู้พูด {self.letter}"


DOUBTFUL = 0.5  # from here on a sentence is worth checking first (doc/benchmarks.md)


@dataclass(frozen=True)
class Sentence:
    """One editable sentence. `raw_text` is what the model returned and never changes."""

    id: int
    part: int
    start_ms: int
    end_ms: int
    text: str
    raw_text: str
    reviewed: bool
    unsure: bool
    start_estimated: bool = False
    end_estimated: bool = False
    speaker_id: int | None = None
    speaker_unsure: bool = False
    doubt: float | None = None

    @property
    def doubtful(self) -> bool:
        return self.needs_review and not self.unsure and (self.doubt or 0) >= DOUBTFUL

    @property
    def needs_review(self) -> bool:
        return self.unsure or not self.reviewed


@dataclass(frozen=True)
class Part:
    seq: int
    start_ms: int
    end_ms: int
    state: str  # pending, running, done, failed
    progress: float
    error_code: str | None = None


@dataclass(frozen=True)
class Meeting:
    id: int
    title: str
    run_id: int | None
    state: str | None


@dataclass(frozen=True)
class Run:
    id: int
    meeting_id: int
    title: str
    profile: str
    state: str  # queued, running, completed, incomplete, cancelled, failed, interrupted
    error_code: str | None
    parts: tuple[Part, ...]
    speakers: tuple[Speaker, ...] = ()

    @property
    def progress(self) -> float:
        total = sum(p.end_ms - p.start_ms for p in self.parts)
        done = sum((p.end_ms - p.start_ms) * p.progress for p in self.parts)
        return done / total if total else 0.0


class AsrEngine(Protocol):
    @property
    def name(self) -> str:
        """Model and version, stored with every transcript."""
        ...

    def transcribe(self, samples: np.ndarray) -> list[TextSpan]:
        """Transcribe one mono 16 kHz float32 segment; times are relative to its start."""
        ...


class MediaEngine(Protocol):
    def load(self, path: Path, start: float, duration: float | None) -> np.ndarray:
        """Decode audio or video to mono 16 kHz float32."""
        ...

    def split(self, samples: np.ndarray) -> list[AudioSegment]: ...

    def is_silent(self, samples: np.ndarray) -> bool: ...

    def write_cache(self, source: Path, target: Path, denoise: bool) -> None:
        """Save the audio as mono 16 kHz PCM; `target` appears only when it is complete."""
        ...

    def quietest(self, cache: Path, start: int, end: int) -> int:
        """The sample between these two where a cut does the least harm."""
        ...

    def is_whole(self, cache: Path) -> bool: ...

    def describe(self, source: Path) -> tuple[bool, float | None]:
        """Whether there is sound, and the seconds that the file claims, if it does."""
        ...

    def read_cache(self, cache: Path, start_sample: int, count: int) -> np.ndarray: ...

    def length(self, cache: Path) -> int:
        """In samples."""
        ...

    def plan(self, cache: Path, start: int, count: int) -> list[tuple[int, int]]:
        """Segments as (start, count) that cover this stretch, without loading all of it."""
        ...


class Diarizer(Protocol):
    def turns(
        self,
        read: Callable[[int, int], np.ndarray],
        total: int,
        people: int = 0,
        progress: Callable[[float], bool] = lambda share: True,
    ) -> list[Turn] | None:
        """Who speaks when. `read(start, count)` gives samples; `people` is 0 when unknown;

        None when `progress` answered that the user stopped the work.
        """
        ...


class Exporter(Protocol):
    def write(self, path: Path, run: Run, sentences: list[Sentence]) -> None:
        """Write the shown text; parts without a result are named in their real position."""
        ...
