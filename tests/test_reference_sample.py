"""The accuracy sample covers the meeting, cuts in pauses and keeps audio and text together."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reference_sample.py"
spec = importlib.util.spec_from_file_location("reference_sample", SCRIPT)
sample = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sample)
RATE = sample.SAMPLE_RATE


def test_clips_are_spread_and_cut_in_pauses():
    # Speech-like noise with half a second of silence every 4 seconds.
    seconds = 1800
    samples = np.random.default_rng(1).normal(0, 0.1, seconds * RATE).astype(np.float32)
    for second in range(0, seconds, 4):
        samples[second * RATE : second * RATE + RATE // 2] = 0
    clips = sample.choose_clips(samples)
    assert len(clips) == 5
    assert all(110 <= (end - start) / RATE <= 130 for start, end in clips)
    assert all(a[1] < b[0] for a, b in zip(clips, clips[1:], strict=False))
    for edge in (edge for clip in clips for edge in clip):
        assert not samples[edge - RATE // 10 : edge + RATE // 10].any()


def test_short_recording_is_refused():
    with pytest.raises(ValueError, match="too short"):
        sample.choose_clips(np.zeros(60 * RATE, np.float32))


def _folder(tmp_path, **changes):
    sample.write_wav(tmp_path / "clip-1.wav", np.full(3 * RATE, 0.1, np.float32))
    sample.write_wav(tmp_path / "clip-2.wav", np.full(2 * RATE, 0.2, np.float32))
    times = [(1, 0, 1), (1, 1, 3), (2, 0, 2)]
    rows = [
        {"clip": c, "start": s, "end": e, "text": f"t{i}", "done": True, "unclear": False}
        for i, (c, s, e) in enumerate(times)
    ]
    rows[1] |= changes
    clips = [{"file": "clip-1.wav", "rows": [{}, {}]}, {"file": "clip-2.wav", "rows": [{}]}]
    (tmp_path / "draft.json").write_text(json.dumps({"id": "x", "clips": clips}))
    (tmp_path / "reference.json").write_text(json.dumps({"id": "x", "rows": rows}))
    return tmp_path


def test_unclear_rows_leave_both_audio_and_text(tmp_path):
    result = sample.finish(_folder(tmp_path, done=False, unclear=True))
    assert len(sample.read_wav(result)) == (1 + 1 + 2) * RATE  # row, gap, clip 2
    assert (tmp_path / "score.txt").read_text(encoding="utf-8") == "t0\nt2"


def test_unchecked_rows_are_refused(tmp_path):
    with pytest.raises(ValueError, match="1 rows"):
        sample.finish(_folder(tmp_path, done=False))
