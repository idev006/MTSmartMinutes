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
from mtsmartminutes.core.text import difference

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

        self._second = _SecondReading.of(self._asr.model)

    def transcribe(self, samples: np.ndarray) -> list[TextSpan]:
        if self._second is None:
            return self._transcribe(samples)
        self._second.heard.clear()
        spans = self._transcribe(samples)
        doubt = difference(self._second.text(), "".join(s.text for s in spans))
        return [replace(s, doubt=doubt) for s in spans]

    def _transcribe(self, samples: np.ndarray) -> list[TextSpan]:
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


class _SecondReading:
    """The VISAI encoder reads the speech too, and the package throws that reading away.

    It is made without a language model. Where it differs from the real result, the result is
    more often wrong (doc/benchmarks.md). This stands in for the session of the encoder.
    """

    def __init__(self, model) -> None:
        self._model, self._session = model, model.enc_sess
        self.heard: list[np.ndarray] = []

    @classmethod
    def of(cls, model) -> _SecondReading | None:
        session = getattr(model, "enc_sess", None)
        if session is None or "ctc_ids" not in [o.name for o in session.get_outputs()]:
            return None
        model.enc_sess = cls(model)
        return model.enc_sess

    def get_outputs(self):
        return self._session.get_outputs()

    def run(self, names: list[str], feeds: dict):
        result = self._session.run(names, feeds)
        named = dict(zip(names, result, strict=True))
        self.heard.append(named["ctc_ids"][0, : int(named["enc_lens"][0])])
        return result

    def text(self) -> str:
        blank, tokens = self._model.spec.blank_id, []
        for ids in self.heard:
            changed = np.flatnonzero(np.diff(ids, prepend=-1))
            tokens += [int(i) for i in ids[changed] if i != blank]
        return self._model.detok.decode(tokens)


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
