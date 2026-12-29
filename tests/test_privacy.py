"""Meeting audio and transcripts must never be committed."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEDIA = {".mp3", ".wav", ".m4a", ".mp4", ".mkv", ".db", ".srt"}


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, encoding="utf-8")


def test_no_meeting_file_is_tracked():
    tracked = [Path(p) for p in _git("ls-files", "-z").stdout.split("\0") if p]
    assert tracked
    private = {"input", "samples", "results"}
    assert not [p for p in tracked if p.suffix.lower() in MEDIA or p.parts[0] in private]


@pytest.mark.parametrize(
    "path", ["input/a.m4a", "input/a.txt", "samples/a.txt", "results/a.json", "a.mp3", "a.srt"]
)
def test_git_ignores_meeting_files(path):
    assert _git("check-ignore", "-q", path).returncode == 0
