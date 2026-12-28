"""The accuracy sample covers the meeting, cuts in pauses and keeps audio and text together."""

import importlib.util
import json
import time
from pathlib import Path

import numpy as np
import pytest

from mtsmartminutes.core.config import parse_config
from mtsmartminutes.core.jobs import CoreEngine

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


@pytest.fixture
def folder(tmp_path, config_data, monkeypatch):
    """Two clips opened in the program: rows of 1 and 2 s, then one of 2 s."""
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    config = parse_config(config_data)
    monkeypatch.setattr(sample, "load_config", lambda: config)
    lengths = [[1, 2], [2]]
    clips = []
    for number, rows in enumerate(lengths, 1):
        sound = np.full(sum(rows) * RATE, number / 10, np.float32)
        sample.write_wav(tmp_path / f"clip-{number}.wav", sound)
        edges = np.cumsum([0, *rows]).tolist()
        times = zip(edges, edges[1:], strict=False)
        rows = [{"start": s, "end": e, "text": f"t{number}{s}"} for s, e in times]
        clips.append({"file": f"clip-{number}.wav", "rows": rows})
    draft = {"id": "x", "draft_profile": config.asr.profile, "clips": clips}
    (tmp_path / "draft.json").write_text(json.dumps(draft))
    sample.open_sample(tmp_path)
    return tmp_path


def check(*marks, split=False):
    """Mark the sentences as the window does: True is checked, False unsure, None untouched."""
    core = CoreEngine(sample.load_config())
    (meeting,) = core.meetings().result()
    assert meeting.state == "completed"
    if split:
        core.split(core.sentences(meeting.run_id).result()[1].id, "t", "11").result()
    for row, mark in zip(core.sentences(meeting.run_id).result(), marks, strict=True):
        if mark is not None:
            core.set_review(row.id, mark, not mark).result()
    core.edit_text(core.sentences(meeting.run_id).result()[0].id, "new").result()
    core.set_review(core.sentences(meeting.run_id).result()[0].id, True, False).result()
    return core


def test_unsure_sentences_leave_both_audio_and_text(folder):
    core = check(True, False, True)
    result = sample.finish(folder)  # the program may stay open
    core.close()
    audio = sample.read_wav(result)
    assert len(audio) == (1 + 1 + 2) * RATE  # sentence, gap, clip 2
    assert audio[RATE // 2] == pytest.approx(0.1, abs=0.01)
    assert audio[-1] == pytest.approx(0.2, abs=0.01)
    assert (folder / "score.txt").read_text(encoding="utf-8") == "new\nt20"


def test_a_guessed_cut_is_not_scored_beside_an_unsure_sentence(folder):
    check(True, True, False, True, split=True).close()
    assert len(sample.read_wav(sample.finish(folder))) == (1 + 1 + 2) * RATE


def test_unchecked_sentences_are_refused(folder):
    check(True, None, True).close()
    with pytest.raises(ValueError, match="1 sentences"):
        sample.finish(folder)
    with pytest.raises(ValueError, match="already"):
        sample.open_sample(folder)


def test_turns_are_chosen_over_the_whole_meeting_without_what_was_read():
    turns = [(float(t), t + 4.0) for t in range(0, 4000, 10)] + [(5.0, 25.0), (4000.0, 4001.0)]
    chosen = sample.choose_turns(turns, seen=[(0.0, 1000.0)])
    assert len(set(chosen)) == sample.BLIND_CLIPS and chosen == sorted(chosen)
    assert chosen[0][0] >= 1000 and all(3 <= end - start <= 6 for start, end in chosen)
    assert max(b[0] - a[0] for a, b in zip(chosen, chosen[1:], strict=False)) < 500
    assert chosen == sample.choose_turns(turns, seen=[(0.0, 1000.0)])  # can be repeated
    with pytest.raises(ValueError, match="only 1"):
        sample.choose_turns(turns[:1])


def test_a_blind_sample_shows_no_text_and_needs_some(tmp_path, config_data, wav, monkeypatch):
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    config = parse_config(config_data)
    monkeypatch.setattr(sample, "load_config", lambda: config)
    monkeypatch.setattr(sample, "BLIND_CLIPS", 2)
    monkeypatch.setattr(sample, "BLIND_SEC", (3.0, 8.0))
    core = CoreEngine(config)
    run = core.start_run(core.import_media(wav).result(), "fake", 5, 2).result()
    while core.run(run).result().state != "completed":
        time.sleep(0.05)
    core.close()
    folder = sample.blind(run).parent
    core = CoreEngine(config)
    try:
        blind = core.meetings().result()[0]
        rows = core.sentences(blind.run_id).result()
        assert blind.title == Path(sample.BLIND).stem and [r.text for r in rows] == ["", ""]
        assert all(3000 <= r.end_ms - r.start_ms <= 8300 for r in rows)
        core.edit_text(rows[0].id, "หนึ่ง").result()
        for row in rows:
            core.set_review(row.id, True, False).result()
        with pytest.raises(ValueError, match="no text"):
            sample.finish(folder)
        core.set_review(rows[1].id, False, True).result()
        sample.finish(folder)
    finally:
        core.close()
    assert (folder / "score.txt").read_text(encoding="utf-8") == "หนึ่ง"
