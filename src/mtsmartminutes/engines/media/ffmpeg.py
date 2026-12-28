"""Decode with FFmpeg and split long audio at its quietest points."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import AudioConfig
from mtsmartminutes.core.contracts import SAMPLE_RATE, AudioSegment

_FRAME = SAMPLE_RATE // 50  # 20 ms
_SMOOTH_FRAMES = 15  # a cut point is judged over 300 ms


class FfmpegMedia:
    def __init__(self, config: AudioConfig) -> None:
        self._config = config

    def load(self, path: Path, start: float = 0.0, duration: float | None = None) -> np.ndarray:
        if not path.is_file():
            raise FileNotFoundError(path)
        command = [self._config.ffmpeg, "-nostdin", "-v", "error", "-ss", str(start)]
        if duration is not None:
            command += ["-t", str(duration)]
        command += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE)]
        if self._config.denoise:
            command += ["-af", "afftdn"]
        command += ["-f", "f32le", "-"]
        result = subprocess.run(command, capture_output=True)
        if result.returncode != 0:
            message = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"FFmpeg could not read {path.name}: {message}")
        return np.frombuffer(result.stdout, dtype="<f4").astype(np.float32)

    def split(self, samples: np.ndarray) -> list[AudioSegment]:
        limit = int(self._config.max_segment_sec * SAMPLE_RATE)
        segments, position = [], 0
        while len(samples) - position > limit:
            # Search the second half of the window, so that no segment gets very short.
            window = samples[position + limit // 2 : position + limit]
            energy = _frame_energy(window)
            smooth = np.convolve(energy, np.ones(_SMOOTH_FRAMES), mode="valid")
            quiet = int(np.argmin(smooth)) + _SMOOTH_FRAMES // 2
            cut = position + limit // 2 + quiet * _FRAME
            segments.append(AudioSegment(position, samples[position:cut]))
            position = cut
        if position < len(samples):
            segments.append(AudioSegment(position, samples[position:]))
        return segments

    def is_silent(self, samples: np.ndarray) -> bool:
        loudest = float(_frame_energy(samples).max(initial=0.0))
        return loudest <= 10 ** (self._config.silence_dbfs / 10)


def _frame_energy(samples: np.ndarray) -> np.ndarray:
    count = len(samples) // _FRAME
    if count == 0:
        return np.array([np.mean(samples**2)]) if len(samples) else np.zeros(0)
    return np.mean(samples[: count * _FRAME].reshape(count, _FRAME) ** 2, axis=1)


def create(config: AudioConfig) -> FfmpegMedia:
    return FfmpegMedia(config)
