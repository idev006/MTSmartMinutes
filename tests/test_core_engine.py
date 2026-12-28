"""The desktop program's Core: queue, worker process, saved results and edits."""

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from mtsmartminutes.core import jobs
from mtsmartminutes.core.config import parse_config
from mtsmartminutes.core.contracts import EngineError
from mtsmartminutes.core.store import Store
from mtsmartminutes.core.worker import make_parts

MINUTE = 60 * 16_000


@pytest.fixture
def open_core(config_data, tmp_path):
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    config_data["audio"]["max_segment_sec"] = 10.0
    opened = []

    def open_(**options):
        config_data["asr"]["profiles"]["fake"]["options"] = options
        core = jobs.CoreEngine(parse_config(config_data))
        opened.append(core)
        return core

    yield open_
    for core in opened:
        try:
            core.close()
        except RuntimeError:
            pass  # closed by the test


def wait(core, run, *states, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        view = core.run(run).result()
        if view.state in states:
            return view
        time.sleep(0.05)
    raise AssertionError(f"still {view.state}")


def finished_run(core, wav):
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    return run, wait(core, run, "completed")


def test_parts_end_at_segment_edges_after_the_set_length():
    segments = [(i * MINUTE * 2 // 5, MINUTE * 2 // 5) for i in range(12)]
    parts = make_parts(segments, 1)
    assert [s for part in parts for s in part] == segments
    assert [len(part) for part in parts] == [3, 3, 3, 3]


def test_transcribe_edit_reopen_and_export(open_core, wav, tmp_path):
    core = open_core()
    run, view = finished_run(core, wav)
    assert len(view.parts) == 2 and view.progress == 1
    assert core.import_media(wav).result() == view.meeting_id  # same audio, same meeting
    rows = core.sentences(run).result()
    assert rows and all(a.start_ms <= b.start_ms for a, b in zip(rows, rows[1:], strict=False))

    raw = rows[0].text
    core.set_review(rows[0].id, reviewed=True, unsure=True).result()
    core.edit_text(rows[0].id, "แก้\nแล้ว").result()
    core.close()

    core = open_core()
    first = core.sentences(run).result()[0]
    assert (first.text, first.raw_text) == ("แก้ แล้ว", raw)
    assert not first.reviewed and first.unsure  # an edit asks for a new check, keeps the mark
    core.export(run, "txt", tmp_path / "out.txt").result()
    lines = (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(rows) and lines[0].endswith("แก้ แล้ว [ไม่แน่ใจ]")


def test_undo_and_redo_survive_reopening(open_core, wav):
    core = open_core()
    run, _ = finished_run(core, wav)
    original = core.sentences(run).result()
    core.edit_text(original[0].id, "หนึ่ง").result()
    core.edit_text(original[1].id, "สอง").result()
    core.close()
    core = open_core()
    assert core.undo(run).result() == original[1].id
    assert core.undo(run).result() == original[0].id
    assert core.undo(run).result() is None
    assert core.sentences(run).result() == original
    core.redo(run).result()
    assert core.sentences(run).result()[0].text == "หนึ่ง"
    core.edit_text(original[2].id, "ใหม่").result()
    assert core.redo(run).result() is None  # a new edit ends the redo list


def test_cancel_keeps_results_and_resume_matches_an_uninterrupted_run(open_core, wav):
    core = open_core(delay=0.25)
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    while not core.sentences(run).result():
        time.sleep(0.05)
    core.cancel_run(run).result()
    stopped = wait(core, run, "cancelled")
    kept = core.sentences(run).result()
    assert kept and stopped.progress < 1
    core.resume_run(run).result()
    wait(core, run, "completed")
    other, _ = finished_run(core, wav)
    result = [(s.start_ms, s.end_ms, s.text) for s in core.sentences(run).result()]
    assert result == [(s.start_ms, s.end_ms, s.text) for s in core.sentences(other).result()]
    assert core.sentences(run).result()[: len(kept)] == kept


def test_closing_mid_run_can_be_resumed(open_core, wav):
    core = open_core(delay=0.25)
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    while not core.sentences(run).result():
        time.sleep(0.05)
    core.close()
    core = open_core()
    assert core.run(run).result().state == "interrupted"
    core.resume_run(run).result()
    assert wait(core, run, "completed").progress == 1


@pytest.mark.parametrize("how", ["fail_at", "die_at"])
def test_one_bad_part_does_not_stop_the_others(open_core, wav, tmp_path, how):
    flag = tmp_path / "once"
    core = open_core(**{how: 1, "once": str(flag)})
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    view = wait(core, run, "incomplete")
    assert [p.state for p in view.parts] == ["failed", "done"]
    kept = core.sentences(run).result()
    core.export(run, "txt", tmp_path / "out.txt").result()
    assert "ขาดบางส่วน" in (tmp_path / "out.txt").read_text(encoding="utf-8")
    core.resume_run(run).result()
    wait(core, run, "completed")
    ids = [s.id for s in core.sentences(run).result()]
    assert set(ids) > {s.id for s in kept} and len(ids) == len(set(ids))


def test_problems_have_codes_and_logs_have_no_private_text(open_core, wav, tmp_path):
    core = open_core()
    broken = tmp_path / "ชื่อลับ.mp3"
    broken.write_bytes(b"not audio")
    for path, code in ((broken, "MEDIA_UNREADABLE"), (tmp_path / "none.wav", "SOURCE_MISSING")):
        with pytest.raises(EngineError) as error:
            core.import_media(path).result()
        assert error.value.code == code
    with pytest.raises(EngineError, match="ALREADY_OPEN"):
        open_core()
    secret = tmp_path / "ประชุมลับ.wav"
    secret.write_bytes(wav.read_bytes())
    meeting = core.import_media(secret).result()
    secret.unlink()
    run = core.start_run(meeting, "fake", 5).result()
    assert wait(core, run, "failed").error_code == "SOURCE_MISSING"
    core.close()
    log = Path(tmp_path / "data/logs/mtsm.log").read_text(encoding="utf-8")
    assert "SOURCE_MISSING" in log and "ลับ" not in log


def test_events_arrive_while_the_caller_is_free(config_data, tmp_path, wav):
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    seen, done = [], threading.Event()

    def on_event(event):
        seen.append(type(event).__name__)
        if len(seen) > 5:
            done.set()

    core = jobs.CoreEngine(parse_config(config_data), on_event)
    core.start_run(core.import_media(wav).result(), "fake", 5).result()
    assert done.wait(30)
    core.close()
    assert {"RunChanged", "StageChanged"} <= set(seen)


def test_newer_database_is_left_alone(tmp_path):
    path = tmp_path / "mtsm.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 99")
    before = path.read_bytes()
    with pytest.raises(EngineError, match="DB_NEWER"):
        Store(path)
    assert path.read_bytes() == before


def test_thai_digits_become_arabic_everywhere(tmp_path):
    store = Store(tmp_path / "mtsm.db")
    store.add_meeting(tmp_path / "ครั้งที่ ๑๒.wav", "x")
    assert [m.title for m in store.meetings()] == ["ครั้งที่ 12"]
    store.close()
