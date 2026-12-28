"""Types and interfaces shared between layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16_000


@dataclass(frozen=True)
class TextSpan:
    """Recognised text with times in seconds."""

    start: float
    end: float
    text: str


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
