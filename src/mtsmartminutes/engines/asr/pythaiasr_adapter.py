"""Every model that the pythaiasr package supports, behind the AsrEngine contract."""

from __future__ import annotations

import os
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from statistics import median

import numpy as np

from mtsmartminutes.core.config import AsrProfile, ConfigError
from mtsmartminutes.core.contracts import SAMPLE_RATE, TextSpan

_OPTIONS = {"timestamps", "num_beams", "pauses_in_spans"}


class PyThaiAsr:
    def __init__(self, profile: AsrProfile, model_dir: Path) -> None:
        unknown = set(profile.options) - _OPTIONS
        if unknown:
            raise ConfigError(f"pythaiasr adapter: unknown options {sorted(unknown)}")

        # Both libraries read these at import time and otherwise fill drive C.
        os.environ["PYTHAIASR_DATA_DIR"] = str(model_dir / "pythaiasr")
        os.environ["HF_HOME"] = str(model_dir / "hf")
        from pythaiasr import ASR

        self.name = f"{profile.model} (pythaiasr {version('pythaiasr')})"
        self._timestamps = profile.options.get("timestamps", True)
        self._pauses_in_spans = profile.options.get("pauses_in_spans", False)
        self._asr = ASR(model=profile.model, device="cpu")
        if "num_beams" in profile.options:
            generation = getattr(self._asr.model, "generation_config", None)
            if generation is None:
                raise ConfigError(f"{profile.model} has no num_beams option")
            generation.num_beams = profile.options["num_beams"]

    def transcribe(self, samples: np.ndarray) -> list[TextSpan]:
        duration = len(samples) / SAMPLE_RATE
        result = self._asr(samples, sampling_rate=SAMPLE_RATE, return_timestamps=self._timestamps)
        if isinstance(result, str):
            return [TextSpan(0.0, duration, result)] if result.strip() else []
        spans = [
            TextSpan(min(c["start"], duration), min(c["end"], duration), c["text"])
            for c in result["chunks"]
        ]
        if not spans and result["text"].strip():
            return [TextSpan(0.0, duration, result["text"])]
        return expose_pauses(spans) if self._pauses_in_spans else spans


def expose_pauses(spans: list[TextSpan]) -> list[TextSpan]:
    """Paxa gives spans without gaps: a pause is hidden at the start of the next syllable,

    or at the end of the last one, because nothing follows it.
    """
    if not spans:
        return spans
    usual = median(s.end - s.start for s in spans)
    result = [
        replace(s, start=s.end - 2 * usual) if s.end - s.start > 3 * usual else s for s in spans
    ]
    last = spans[-1]
    if len(spans) > 1 and last.end - last.start > 3 * usual:
        result[-1] = replace(last, end=last.start + 2 * usual)
    return result


def create(profile: AsrProfile, model_dir: Path) -> PyThaiAsr:
    return PyThaiAsr(profile, model_dir)
