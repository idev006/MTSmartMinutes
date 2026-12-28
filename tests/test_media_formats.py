import subprocess

import numpy as np
import pytest

from mtsmartminutes.core.contracts import SAMPLE_RATE
from mtsmartminutes.core.registry import create_media
from mtsmartminutes.core.service import sha256
from mtsmartminutes.core.worker import _is_short


@pytest.mark.parametrize("extension", ["mp3", "wav", "m4a", "mp4", "mkv"])
def test_every_supported_format_is_decoded_and_left_untouched(config, wav, tmp_path, extension):
    path = tmp_path / f"ประชุม test.{extension}"
    command = [config.audio.ffmpeg, "-v", "error", "-i", str(wav), "-ar", "48000", "-ac", "2"]
    if extension in ("mp4", "mkv"):
        command[3:3] = ["-f", "lavfi", "-i", "color=size=64x64:rate=5"]
        command.append("-shortest")
    subprocess.run([*command, str(path)], check=True)
    before = sha256(path)
    samples = create_media(config).load(path)
    assert samples.dtype == np.float32
    assert len(samples) / SAMPLE_RATE == pytest.approx(70, abs=0.3)
    assert sha256(path) == before


def _encode(config, target, *options):
    command = [config.audio.ffmpeg, "-v", "error", "-y", *map(str, options), str(target)]
    subprocess.run(command, check=True)


def test_sound_that_begins_after_the_picture_keeps_its_time(config, wav, tmp_path):
    video = tmp_path / "late.mkv"
    picture = ("-f", "lavfi", "-i", "color=size=64x64:rate=5:duration=9")
    _encode(config, video, *picture, "-itsoffset", 5, "-t", 4, "-i", wav)
    media, cache = create_media(config), tmp_path / "late.wav"
    assert media.describe(video)[0]
    media.write_cache(video, cache, denoise=False)
    assert media.length(cache) / SAMPLE_RATE == pytest.approx(9, abs=0.1)
    assert media.is_silent(media.read_cache(cache, 0, int(4.8 * SAMPLE_RATE)))


def test_a_half_copied_recording_is_noticed(config, wav, tmp_path):
    whole, half = tmp_path / "whole.m4a", tmp_path / "half.m4a"
    _encode(config, whole, "-i", wav, "-movflags", "+faststart")
    half.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
    media = create_media(config)
    for source, short in ((whole, False), (half, True), (wav, False)):
        cache = tmp_path / f"{source.stem}-cache.wav"
        media.write_cache(source, cache, denoise=False)
        assert _is_short(media, source, cache) is short


def test_a_broken_copy_is_not_whole(config, wav, tmp_path):
    media, cut = create_media(config), tmp_path / "cut.wav"
    cut.write_bytes(wav.read_bytes()[:5000])
    assert media.is_whole(wav) and not media.is_whole(cut)
    cut.write_bytes(b"")
    assert not media.is_whole(cut) and not media.is_whole(tmp_path / "none.wav")
