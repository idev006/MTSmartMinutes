"""Deterministic engine for tests: one span per whole second of audio."""

from __future__ import annotations

from math import ceil
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import AsrProfile
from mtsmartminutes.core.contracts import SAMPLE_RATE, TextSpan


class FakeAsr:
    def __init__(self, model: str) -> None:
        self.name = f"fake/{model}"
        self._text = model

    def transcribe(self, samples: np.ndarray) -> list[TextSpan]:
        if not np.any(samples):
            return []
        seconds = ceil(len(samples) / SAMPLE_RATE)
        end = len(samples) / SAMPLE_RATE
        return [TextSpan(float(i), min(i + 1.0, end), self._text) for i in range(seconds)]


def create(profile: AsrProfile, model_dir: Path) -> FakeAsr:
    return FakeAsr(profile.model)
