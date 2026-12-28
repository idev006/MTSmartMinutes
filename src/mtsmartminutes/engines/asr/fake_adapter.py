"""Deterministic engine for tests: one span per whole second of audio.

Options: `delay` seconds per call; `fail_at` or `die_at` a call number, every time or, with
the path `once`, only while that file does not exist, to imitate a
bad segment or a process that is killed.
"""

from __future__ import annotations

import os
import time
from math import ceil
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import AsrProfile
from mtsmartminutes.core.contracts import SAMPLE_RATE, TextSpan


class FakeAsr:
    def __init__(self, model: str, options: dict) -> None:
        self.name = f"fake/{model}"
        self._text = model
        self._options = options
        self._calls = 0

    def _misbehave(self) -> None:
        time.sleep(self._options.get("delay", 0))
        call, self._calls = self._calls, self._calls + 1
        for kind in ("fail_at", "die_at"):
            once = self._options.get("once")
            if self._options.get(kind) == call and not (once and Path(once).exists()):
                if once:
                    Path(once).touch()
                if kind == "die_at":
                    os._exit(1)
                raise RuntimeError("imitated failure")

    def transcribe(self, samples: np.ndarray) -> list[TextSpan]:
        self._misbehave()
        if not np.any(samples):
            return []
        seconds = ceil(len(samples) / SAMPLE_RATE)
        end = len(samples) / SAMPLE_RATE
        doubt = self._options.get("doubt") if self._calls % 2 == 0 else None  # every second call
        return [TextSpan(float(i), min(i + 1.0, end), self._text, doubt) for i in range(seconds)]


def create(profile: AsrProfile, model_dir: Path) -> FakeAsr:
    return FakeAsr(profile.model, profile.options)
