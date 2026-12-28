"""Who speaks when: pyannote finds the changes, WeSpeaker tells the voices apart.

The ready-made pipeline of sherpa-onnx looks at every moment about ten times. This one looks
once and takes a print of each voice in each window, which gives the same groups much sooner.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import DiarizationConfig
from mtsmartminutes.core.contracts import SAMPLE_RATE, EngineError, Turn

from .cluster import assign

_WINDOW = 10 * SAMPLE_RATE  # what the model was trained on
_EDGE = SAMPLE_RATE  # answers this close to the end of a window are left to the next one
_STEP = _WINDOW - 2 * _EDGE
_SHORTEST, _BREATH = 0.25, 0.5  # seconds: a real turn, and a pause inside one
# The model answers nobody, one of three voices, or two at once (then the first goes on).
_VOICES = ((), (0,), (1,), (2,), (0, 1), (0, 2), (1, 2))


class SherpaDiarizer:
    def __init__(self, config: DiarizationConfig, model_dir: Path) -> None:
        paths = [model_dir / config.segmentation, model_dir / config.embedding]
        if not all(path.is_file() for path in paths):
            raise EngineError("SPEAKER_MODEL_MISSING")
        import onnxruntime
        import sherpa_onnx

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 4
        self._segmentation = onnxruntime.InferenceSession(
            str(paths[0]), options, providers=["CPUExecutionProvider"]
        )
        self._voice = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(paths[1]), num_threads=4)
        )

    def turns(
        self,
        read: Callable[[int, int], np.ndarray],
        total: int,
        people: int = 0,
        progress: Callable[[float], bool] = lambda share: True,
    ) -> list[Turn] | None:
        found: list[tuple[int, int, int]] = []  # first sample, last sample, print
        prints, seconds = [], []
        for start in range(0, max(total, 1), _STEP):
            if not progress(min(1.0, start / total)):
                return None
            first = max(0, start - _EDGE)
            samples = read(first, _WINDOW)
            for spans in self._voices(samples, start - first, min(start + _STEP, total) - first):
                sound = np.concatenate([samples[a:b] for a, b in spans])
                if len(sound) < _SHORTEST * SAMPLE_RATE:
                    continue
                found += [(first + a, first + b, len(prints)) for a, b in spans]
                prints.append(self._print(sound))
                seconds.append(len(sound) / SAMPLE_RATE)
        if not prints:
            return []
        who, certain = assign(np.array(prints), np.array(seconds), people)
        turns: list[Turn] = []
        for a, b, number in sorted(found):
            speaker, sure = int(who[number]), bool(certain[number])
            last = turns[-1] if turns else None
            if last and last.speaker == speaker and a - last.end <= _BREATH * SAMPLE_RATE:
                turns[-1] = Turn(last.start, b, speaker, last.sure or sure)
            else:
                turns.append(Turn(a, b, speaker, sure))
        return turns

    def _voices(self, samples: np.ndarray, low: int, high: int) -> list[list[tuple[int, int]]]:
        """The spans of each voice in one window, within the given samples."""
        padded = np.zeros(_WINDOW, np.float32)
        padded[: len(samples)] = samples
        answer = self._segmentation.run(None, {"x": padded[None, None]})[0][0].argmax(1)
        now, frames = -1, []
        for voices in (_VOICES[i] for i in answer):
            now = now if now in voices else (voices[0] if voices else -1)
            frames.append(now)
        size = _WINDOW / len(frames)
        edges = [0, *(np.flatnonzero(np.diff(frames)) + 1), len(frames)]
        result: list[list[tuple[int, int]]] = [[], [], []]
        for a, b in zip(edges, edges[1:], strict=False):
            begin, end = max(low, round(a * size)), min(high, round(b * size))
            if frames[a] >= 0 and end > begin:
                spans = result[frames[a]]
                if spans and begin - spans[-1][1] <= _SHORTEST * SAMPLE_RATE:
                    spans[-1] = (spans[-1][0], end)
                else:
                    spans.append((begin, end))
        return [spans for spans in result if spans]

    def _print(self, sound: np.ndarray) -> np.ndarray:
        stream = self._voice.create_stream()
        stream.accept_waveform(SAMPLE_RATE, sound)
        stream.input_finished()
        return np.array(self._voice.compute(stream))


def create(config: DiarizationConfig, model_dir: Path) -> SherpaDiarizer:
    return SherpaDiarizer(config, model_dir)
