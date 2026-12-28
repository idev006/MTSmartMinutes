"""Deterministic engine for tests: people take turns of seven seconds."""

from __future__ import annotations

from pathlib import Path

from mtsmartminutes.core.config import DiarizationConfig
from mtsmartminutes.core.contracts import SAMPLE_RATE, Turn


class FakeDiarizer:
    def turns(self, read, total, people=0, progress=lambda share: True) -> list[Turn] | None:
        if not progress(0.5):
            return None
        size = 7 * SAMPLE_RATE
        starts = range(0, total, size)
        return [
            Turn(start, min(start + size, total), i % (people or 2), i != 3)
            for i, start in enumerate(starts)
        ]


def create(config: DiarizationConfig, model_dir: Path) -> FakeDiarizer:
    return FakeDiarizer()
