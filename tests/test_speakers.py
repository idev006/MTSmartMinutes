"""Who speaks when: grouping voices, cutting at changes, storing, naming and exporting."""

import sqlite3
from contextlib import closing
from dataclasses import replace

import numpy as np
import pytest
from test_core_engine import open_core, wait  # noqa: F401

from mtsmartminutes.core import store as store_module
from mtsmartminutes.core.config import AppConfig, load_config
from mtsmartminutes.core.contracts import SAMPLE_RATE, EngineError, TextSpan, Turn
from mtsmartminutes.core.registry import create_diarizer, create_exporter
from mtsmartminutes.core.store import Store
from mtsmartminutes.core.worker import one_voice_each
from mtsmartminutes.engines.diarization.cluster import assign

SECOND = SAMPLE_RATE


def voices(shares, noise=0.5, size=64):
    """Prints of people who share a room: each has a direction of their own plus a common one."""
    rng = np.random.default_rng(1)
    people = np.linalg.qr(rng.normal(size=(size, len(shares) + 1)))[0].T
    truth = np.repeat(np.arange(len(shares)), shares)
    rng.shuffle(truth)
    prints = people[truth] + 1.2 * people[-1] + noise * rng.normal(size=(len(truth), size)) / 8
    return prints, truth


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("shares", [(60, 40), (120, 40, 25, 15)])
def test_voices_are_grouped_by_person(shares, told):
    prints, truth = voices(shares)
    seconds = np.full(len(truth), 5.0)
    labels, certain = assign(prints, seconds, len(shares) if told else 0)
    assert (labels == truth).mean() > 0.97  # numbered by how much they speak
    assert certain.mean() > 0.9


def test_one_person_is_not_divided():
    prints, _ = voices((80,))
    labels, certain = assign(prints, np.full(80, 5.0), 0)
    assert set(labels) == {0} and certain.all()


def test_very_little_speech_is_no_problem():
    for count in (1, 2, 4):
        labels, _ = assign(np.eye(8)[:count], np.full(count, 1.0), 0)
        assert len(labels) == count


def test_stretches_cover_the_recording_and_change_in_the_pauses():
    turns = [
        Turn(1 * SECOND, 4 * SECOND, 0),
        Turn(5 * SECOND, 6 * SECOND, 0, False),
        Turn(8 * SECOND, 9 * SECOND, 1),
        Turn(9 * SECOND, 9 * SECOND + 3000, 2, False),  # a shard
        Turn(10 * SECOND, 12 * SECOND, 1),
    ]
    stretches = one_voice_each(turns, 20 * SECOND)
    assert [(s.start, s.end, s.speaker) for s in stretches] == [
        (0, 7 * SECOND, 0),
        (7 * SECOND, 20 * SECOND, 1),
    ]
    assert stretches[0].sure
    assert one_voice_each([], 100) == []


@pytest.fixture
def filled(tmp_path):
    store = Store(tmp_path / "a.db")
    run = store.create_run(store.add_meeting(tmp_path / "m.wav", "x"), "fake", 5, "{}")
    segments = [(i * SECOND, SECOND) for i in range(4)]
    who = {0: (0, True), SECOND: (1, True), 2 * SECOND: (1, False), 3 * SECOND: (0, True)}
    store.save_plan(run, [segments], who)
    for i in range(4):
        store.save_segment(run, 0, i, [TextSpan(i, i + 1, f"คำ{i}")])
    yield store, run
    store.close()


def spoken_by(store, run):
    names = {s.id: s.title for s in store.run(run).speakers}
    return [names[s.speaker_id][-1] for s in store.sentences(run)]


def test_sentences_take_the_speaker_of_their_segment(filled):
    store, run = filled
    assert spoken_by(store, run) == ["A", "B", "B", "A"]
    assert [s.speaker_unsure for s in store.sentences(run)] == [False, False, True, False]


def test_changing_one_sentence_and_undo(filled):
    store, run = filled
    a = store.run(run).speakers[0].id
    rows = store.sentences(run)
    store.edit(rows[2].id, "speaker", speaker_id=a, speaker_unsure=False)
    assert spoken_by(store, run) == ["A", "B", "A", "A"]
    store.undo(run)
    assert spoken_by(store, run) == ["A", "B", "B", "A"]
    assert store.sentences(run)[2].speaker_unsure


def test_joining_two_voices_is_one_step(filled):
    store, run = filled
    a, b = store.run(run).speakers
    store.join_speakers(b.id, a.id)
    assert spoken_by(store, run) == ["A"] * 4
    store.undo(run)
    assert spoken_by(store, run) == ["A", "B", "B", "A"]
    store.redo(run)
    assert spoken_by(store, run) == ["A"] * 4


def test_a_new_person_and_names(filled):
    store, run = filled
    new = store.add_speaker(store.sentences(run)[3].id)
    assert spoken_by(store, run) == ["A", "B", "B", "C"]
    store.name_speaker(new, "ประธาน")
    assert [s.title for s in store.run(run).speakers] == ["ผู้พูด A", "ผู้พูด B", "ประธาน"]


def test_split_keeps_the_speaker_and_merge_takes_the_longer(filled):
    store, run = filled
    rows = store.sentences(run)
    store.split(rows[1].id, "ค", "ำ1")
    assert spoken_by(store, run) == ["A", "B", "B", "B", "A"]
    rows = store.sentences(run)
    store.merge(rows[0].id, rows[1].id)  # one second of A and half a second of B
    first = store.sentences(run)[0]
    assert spoken_by(store, run)[0] == "A" and first.speaker_unsure


def test_export_reads_like_a_conversation(filled, tmp_path):
    store, run = filled
    store.name_speaker(store.run(run).speakers[0].id, "ประธาน")
    create_exporter("txt").write(tmp_path / "o.txt", store.run(run), store.sentences(run))
    assert (tmp_path / "o.txt").read_text(encoding="utf-8").split("\n\n") == [
        "[00:00:00] ประธาน: คำ0",
        "[00:00:01] ผู้พูด B: คำ1 คำ2",
        "[00:00:03] ประธาน: คำ3\n",
    ]


def test_a_database_without_speakers_is_brought_up_to_date(tmp_path, monkeypatch):
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:1])
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(store_module.MIGRATIONS[0] + "PRAGMA user_version = 1;")
        db.executescript(
            "INSERT INTO meeting (id, title, source_path, source_sha256) VALUES (1,'m','p','x');"
            "INSERT INTO run (id, meeting_id, profile, part_minutes, settings_json, state)"
            " VALUES (1, 1, 'fake', 5, '{}', 'completed');"
            "INSERT INTO part (id, run_id, seq, start_sample, sample_count) VALUES (1,1,0,0,9);"
            "INSERT INTO attempt (id, part_id, profile, settings_json) VALUES (1,1,'fake','{}');"
            "UPDATE part SET current_attempt_id = 1;"
            "INSERT INTO block (id, attempt_id, start_ms, end_ms, text, reviewed)"
            " VALUES (1, 1, 0, 9, 'ใหม่', 1);"
            "INSERT INTO edit_batch (id, run_id, kind) VALUES (1, 1, 'text');"
            'INSERT INTO edit_change VALUES (1, 1, \'{"text": "เก่า", "reviewed": 0, "unsure": 0}\','
            ' \'{"text": "ใหม่", "reviewed": 1, "unsure": 0}\');'
        )
    monkeypatch.undo()
    with closing(Store(path)) as store:
        (row,) = store.sentences(1)
        assert (row.text, row.reviewed, row.speaker_id) == ("ใหม่", True, None)
        assert store.run(1).speakers == ()
        store.undo(1)  # a step recorded by the older program
        assert store.sentences(1)[0].text == "เก่า"
    assert (tmp_path / "backup" / "old.db").exists()


def test_core_finds_speakers_and_cuts_between_them(open_core, wav):  # noqa: F811
    core = open_core()
    run = core.start_run(core.import_media(wav).result(), "fake", 1, 3).result()
    view = wait(core, run, "completed")
    assert [s.title for s in view.speakers] == ["ผู้พูด A", "ผู้พูด B", "ผู้พูด C"]
    order = {s.id: s.seq for s in view.speakers}
    for row in core.sentences(run).result():  # the fake engine changes every seven seconds
        assert order[row.speaker_id] == row.start_ms // 7000 % 3


def test_without_speakers_nothing_changes(open_core, wav):  # noqa: F811
    core = open_core()
    run = core.start_run(core.import_media(wav).result(), "fake", 1).result()
    assert wait(core, run, "completed").speakers == ()
    assert all(s.speaker_id is None for s in core.sentences(run).result())


def test_stopping_while_listening_for_speakers_and_starting_again(open_core, wav):  # noqa: F811
    core = open_core()
    run = core.start_run(core.import_media(wav).result(), "fake", 1, 0).result()
    core.cancel_run(run).result()
    wait(core, run, "cancelled", "completed")
    core.resume_run(run).result()
    assert len(wait(core, run, "completed").speakers) == 2


def test_missing_models_are_named(config, tmp_path):
    settings = replace(config.diarization, adapter="sherpa")
    with pytest.raises(EngineError) as problem:
        create_diarizer(replace(config, diarization=settings, app=AppConfig(str(tmp_path))))
    assert problem.value.code == "SPEAKER_MODEL_MISSING"


@pytest.mark.model
def test_real_models_hear_nobody_in_silence():
    engine = create_diarizer(load_config())
    assert engine.turns(lambda start, count: np.zeros(count, np.float32), 25 * SECOND) == []
