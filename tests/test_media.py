import numpy as np
import pytest

from mtsmartminutes.core.contracts import SAMPLE_RATE
from mtsmartminutes.core.registry import create_media


def test_split_keeps_every_sample_once(config, bursts):
    segments = create_media(config).split(bursts)
    assert len(segments) > 1
    assert np.array_equal(np.concatenate([s.samples for s in segments]), bursts)
    position = 0
    for segment in segments:
        assert segment.start_sample == position
        assert segment.duration <= config.audio.max_segment_sec
        position += len(segment.samples)


def test_split_cuts_inside_pauses(config, bursts):
    for segment in create_media(config).split(bursts)[1:]:
        around = bursts[segment.start_sample - 800 : segment.start_sample + 800]
        assert not np.any(around)


def test_only_quiet_audio_is_silent(config):
    media = create_media(config)
    assert media.is_silent(np.zeros(SAMPLE_RATE, np.float32))
    one_word = np.zeros(20 * SAMPLE_RATE, np.float32)
    one_word[: SAMPLE_RATE // 4] = 0.02
    assert not media.is_silent(one_word)


def test_load_reads_the_requested_part(config, wav, bursts):
    part = create_media(config).load(wav, start=10, duration=5)
    assert len(part) == 5 * SAMPLE_RATE
    assert np.allclose(part, bursts[10 * SAMPLE_RATE : 15 * SAMPLE_RATE], atol=1e-3)


def test_unreadable_file_gives_a_clear_error(config, tmp_path):
    bad = tmp_path / "bad.mp3"
    bad.write_bytes(b"not audio")
    with pytest.raises(RuntimeError, match="bad.mp3"):
        create_media(config).load(bad)
