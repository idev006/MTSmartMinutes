import subprocess

import numpy as np
import pytest

from mtsmartminutes.core.contracts import SAMPLE_RATE
from mtsmartminutes.core.registry import create_media
from mtsmartminutes.core.service import sha256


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
