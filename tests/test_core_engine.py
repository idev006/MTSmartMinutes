"""The desktop program's Core: queue, worker process, saved results and edits."""

import random
import sqlite3
import threading
import time
from contextlib import closing
from itertools import pairwise
from pathlib import Path

import pytest

from mtsmartminutes.core import jobs, registry
from mtsmartminutes.core.config import ConfigError, parse_config
from mtsmartminutes.core.contracts import EngineError, TextSpan
from mtsmartminutes.core.store import Store
from mtsmartminutes.core.worker import ensure_cache, make_parts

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
        if view.state in ("failed", "completed", "incomplete"):
            raise AssertionError(f"ended as {view.state} {view.error_code}")
        time.sleep(0.05)
    raise AssertionError(f"still {view.state}")


def first_text(core, run, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if rows := core.sentences(run).result():
            return rows
        time.sleep(0.05)
    raise AssertionError(f"no text, {core.run(run).result().state}")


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
    first_text(core, run)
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
    first_text(core, run)
    core.close()
    core = open_core()
    assert core.run(run).result().state == "interrupted"
    core.resume_run(run).result()
    assert wait(core, run, "completed").progress == 1
    other, _ = finished_run(core, wav)
    texts = [[(s.start_ms, s.text) for s in core.sentences(r).result()] for r in (run, other)]
    assert texts[0] == texts[1]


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


def test_one_bad_segment_does_not_hide_the_rest_of_its_part(open_core, wav):
    core = open_core(fail_at=1)
    run = core.start_run(core.import_media(wav).result(), "fake", 5).result()
    view = wait(core, run, "incomplete")
    assert view.parts[0].state == "failed" and 0.7 < view.progress < 1
    before = len(core.sentences(run).result())
    core.resume_run(run).result()  # only that one, which is now the first call
    assert wait(core, run, "completed").progress == 1
    assert len(core.sentences(run).result()) == before + 1


def test_a_process_that_keeps_dying_is_not_started_for_ever(open_core, wav):
    core = open_core(die_at=0)
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    assert wait(core, run, "failed").error_code == "WORKER_DIED"
    assert core.sentences(run).result() == []


def test_a_run_whose_end_was_not_saved_can_go_on(open_core, wav, monkeypatch):
    core = open_core(delay=0.1)
    run = core.start_run(core.import_media(wav).result(), "fake", 5).result()
    first_text(core, run)
    real = core._store.set_state

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(core._store, "set_state", full)
    core.cancel_run(run).result()
    end = time.monotonic() + 20
    while core._active and time.monotonic() < end:
        time.sleep(0.05)
    monkeypatch.setattr(core._store, "set_state", real)
    assert core.run(run).result().state == "running"
    core.resume_run(run).result()
    assert wait(core, run, "completed").progress == 1


def test_a_full_disk_is_named_and_the_edit_is_undone(tmp_path):
    store = Store(tmp_path / "a.db")
    run = store.create_run(store.add_meeting(tmp_path / "m.wav", "x"), "fake", 5, "{}")
    store.save_plan(run, [[(0, 16000)]])
    store.save_segment(run, 0, 0, [TextSpan(0, 1, "เดิม")])
    row = store.sentences(run)[0]
    pages = store._db.execute("PRAGMA page_count").fetchone()[0]
    store._db.execute(f"PRAGMA max_page_count = {pages}")
    with pytest.raises(EngineError, match="DISK_FULL"):
        store.edit(row.id, "text", text="x" * 500_000)
    store._db.execute(f"PRAGMA max_page_count = {pages + 1000}")
    assert store.sentences(run)[0].text == "เดิม"
    store.edit(row.id, "text", text="ใหม่")
    assert store.sentences(run)[0].text == "ใหม่"
    store.close()


def test_two_models_are_not_mixed_in_one_part(tmp_path):
    store = Store(tmp_path / "a.db")
    run = store.create_run(store.add_meeting(tmp_path / "m.wav", "x"), "fake", 5, "{}")
    store.save_plan(run, [[(0, 16000), (16000, 16000)]])
    store.set_engine(run, "one")
    store.save_segment(run, 0, 0, [TextSpan(0, 1, "ก")])
    store.set_engine(run, "one")
    with pytest.raises(EngineError, match="MODEL_CHANGED"):
        store.set_engine(run, "two")
    store.close()


def test_another_recording_is_not_taken_for_the_old_one(config, wav, tmp_path):
    with pytest.raises(EngineError, match="SOURCE_CHANGED"):
        ensure_cache(config, wav, "0" * 64, tmp_path / "c.wav", denoise=False)
    assert not list(tmp_path.glob("c*"))


def test_a_damaged_audio_copy_is_made_again(open_core, wav, tmp_path):
    core = open_core()
    meeting = core.import_media(wav).result()
    cache = core.ensure_audio(meeting).result()
    size = cache.stat().st_size
    core.close()
    cache.write_bytes(b"")
    left = cache.with_suffix(".1-1.partial")
    left.touch()
    core = open_core()
    assert core.ensure_audio(meeting).result().stat().st_size == size and not left.exists()


def test_a_wrong_name_or_folder_is_told_at_the_start(config_data, tmp_path):
    (tmp_path / "file").touch()
    config_data["app"]["data_dir"] = str(tmp_path / "file" / "below")
    with pytest.raises(EngineError, match="DATA_DIR"):
        jobs.CoreEngine(parse_config(config_data))
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    config_data["asr"]["profiles"]["fake"]["adapter"] = "nobody"
    with pytest.raises(ConfigError, match="nobody"):
        jobs.CoreEngine(parse_config(config_data))
    config_data["audio"]["silence_dbfs"] = 60
    with pytest.raises(ConfigError, match="silence"):
        parse_config(config_data)


def test_an_export_over_an_open_file_leaves_no_copy(store, tmp_path):
    target = tmp_path / "out.txt"
    target.mkdir()  # cannot be replaced, like a file that Word holds
    exporter = registry.create_exporter("txt")
    with pytest.raises(EngineError, match="EXPORT_LOCKED"):
        exporter.write(target, store.run(1), store.sentences(1))
    assert not list(tmp_path.glob("*.partial"))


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


def test_the_log_has_no_text_of_the_meeting(open_core, wav, config_data, tmp_path):
    config_data["asr"]["profiles"]["fake"]["model"] = "ข้อความในประชุม"
    core = open_core(fail_at=3)
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    wait(core, run, "incomplete")
    rows = core.sentences(run).result()
    core.edit_text(rows[0].id, "คำที่พิมพ์เอง").result()
    with pytest.raises(EngineError):
        core.split(rows[0].id, "คำอื่น", "ไม่ตรง").result()
    core.close()
    log = Path(tmp_path / "data/logs/mtsm.log").read_text(encoding="utf-8")
    assert "failed" in log and "imitated" not in log
    assert not [word for word in ("ข้อความ", "คำที่", "คำอื่น") if word in log]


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


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "mtsm.db")
    store._db.execute("PRAGMA synchronous = OFF")  # nothing here tests a power cut
    run = store.create_run(store.add_meeting(tmp_path / "a.wav", "x"), "fake", 1, "{}")
    store.save_plan(run, [[(0, MINUTE)], [(MINUTE, MINUTE)]])
    for part in range(2):
        spans = [
            TextSpan(part * 60 + i * 10, part * 60 + i * 10 + 9, f"ก{part}{i} ข้อความ ยาวพอ")
            for i in range(5)
        ]
        store.save_segment(run, part, 0, spans)
    yield store
    store.close()


def test_split_and_merge(store):
    first, second = store.sentences(1)[:2]
    store.edit(first.id, "review", reviewed=True, unsure=True)
    new = store.split(first.id, "ก00 ข้อ", "ความ ยาวพอ")
    a, b = store.sentences(1)[:2]
    assert (a.id, b.id) == (first.id, new)
    assert (a.start_ms, b.end_ms) == (first.start_ms, first.end_ms)
    assert a.start_ms < a.end_ms == b.start_ms and a.end_estimated and b.start_estimated
    assert not (a.start_estimated or b.end_estimated or a.reviewed or b.reviewed)
    assert a.unsure and b.unsure and a.raw_text == b.raw_text == first.raw_text

    store.merge(new, second.id)
    merged = store.sentences(1)[1]
    assert merged.id == new and merged.text == f"ความ ยาวพอ {second.text}"
    assert merged.end_ms == second.end_ms and merged.raw_text == f"{b.raw_text} {second.raw_text}"
    assert store.undo(1) == new and store.sentences(1)[:2] == [a, b]
    assert store.undo(1) == first.id and store.sentences(1)[1] == second
    assert store.redo(1) and store.redo(1) and store.sentences(1)[1] == merged


def test_split_and_merge_refuse_what_would_lose_text(store):
    rows = store.sentences(1)
    refused = [
        ("SPLIT_EMPTY", lambda: store.split(rows[0].id, "", rows[0].text)),
        ("SENTENCE_GONE", lambda: store.split(rows[0].id, "อื่น", "ไป")),
        ("MERGE_PARTS", lambda: store.merge(rows[4].id, rows[5].id)),
        ("SENTENCE_GONE", lambda: store.merge(rows[0].id, rows[2].id)),
        ("SENTENCE_GONE", lambda: store.merge(rows[1].id, rows[0].id)),
    ]
    for code, attempt in refused:
        with pytest.raises(EngineError, match=code):
            attempt()
    assert store.sentences(1) == rows


def test_a_thousand_random_edits_can_all_be_undone(store):
    chance = random.Random(7)
    start = store.sentences(1)
    raw = {r.id: r.raw_text for r in start}
    history = [start]
    for _ in range(1000):
        rows = store.sentences(1)
        index = chance.randrange(len(rows))
        row, action = rows[index], chance.choice("eesmmrur")
        try:
            if action == "e":
                store.edit(row.id, "text", text=f"คำ{chance.random():.6f}", reviewed=False)
            elif action == "s":
                cut = chance.randrange(len(row.text) + 1)
                store.split(row.id, row.text[:cut].strip(), row.text[cut:].strip())
            elif action == "m":
                store.merge(row.id, rows[(index + 1) % len(rows)].id)
            elif action == "r":
                store.edit(row.id, "review", reviewed=not row.reviewed)
            else:
                assert store.undo(1) is None or history.pop()
        except EngineError as error:
            assert error.code in ("SPLIT_EMPTY", "MERGE_PARTS", "SENTENCE_GONE")
            continue
        now = store.sentences(1)
        if action == "u":
            assert now == history[-1]
        else:
            history.append(now)
        assert len({r.id for r in now}) == len(now)
        assert all(a.end_ms <= b.start_ms for a, b in pairwise(now))
        assert all(r.raw_text for r in now)
    assert len(history) > 300
    for expected in reversed(history[:-1]):
        store.undo(1)
        assert store.sentences(1) == expected
    assert store.undo(1) is None and store.sentences(1) == start
    assert {r.id: r.raw_text for r in store.sentences(1)} == raw
    for expected in history[1:]:
        store.redo(1)
        assert store.sentences(1) == expected
