import subprocess

import numpy as np
import pytest

from mtsmartminutes.core.config import CONFIG_DIR, _read, load_config, parse_config
from mtsmartminutes.core.contracts import SAMPLE_RATE


@pytest.fixture
def config_data():
    """The shipped settings plus a fake model profile, as a plain dict."""
    data = _read(CONFIG_DIR / "default.toml")
    data["asr"]["profiles"]["fake"] = {"adapter": "fake", "model": "ก"}
    data["asr"]["profile"] = "fake"
    data["diarization"]["adapter"] = "fake"
    return data


@pytest.fixture
def config(config_data):
    return parse_config(config_data)


@pytest.fixture
def bursts():
    """70 s of noise bursts separated by pauses."""
    rng = np.random.default_rng(0)
    samples = rng.normal(0, 0.1, 70 * SAMPLE_RATE).astype(np.float32)
    for second in range(4, 70, 5):
        samples[second * SAMPLE_RATE : second * SAMPLE_RATE + SAMPLE_RATE // 2] = 0
    return samples


@pytest.fixture
def wav(tmp_path, bursts):
    path = tmp_path / "bursts.wav"
    command = [load_config().audio.ffmpeg, "-v", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE)]
    command += ["-ac", "1", "-i", "-", str(path)]
    subprocess.run(command, input=bursts.tobytes(), check=True)
    return path
