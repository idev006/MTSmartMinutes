"""The only module that opens the database. Used from one thread (see jobs.py)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .contracts import SAMPLE_RATE, EngineError, Meeting, Part, Run, Sentence, Speaker, TextSpan
from .text import clean

_SCHEMA_1 = """
CREATE TABLE meeting (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, source_path TEXT NOT NULL,
    source_sha256 TEXT NOT NULL UNIQUE, duration_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE run (
    id INTEGER PRIMARY KEY AUTOINCREMENT, meeting_id INTEGER NOT NULL REFERENCES meeting,
    profile TEXT NOT NULL, part_minutes INTEGER NOT NULL, settings_json TEXT NOT NULL,
    range_start_ms INTEGER, range_end_ms INTEGER, state TEXT NOT NULL, error_code TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT);
CREATE TABLE part (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run,
    seq INTEGER NOT NULL, start_sample INTEGER NOT NULL, sample_count INTEGER NOT NULL,
    current_attempt_id INTEGER REFERENCES attempt, UNIQUE (run_id, seq));
CREATE TABLE attempt (
    id INTEGER PRIMARY KEY AUTOINCREMENT, part_id INTEGER NOT NULL REFERENCES part,
    profile TEXT NOT NULL, engine TEXT, settings_json TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', error_code TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE segment (
    attempt_id INTEGER NOT NULL REFERENCES attempt, seq INTEGER NOT NULL,
    start_sample INTEGER NOT NULL, sample_count INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY (attempt_id, seq));
CREATE TABLE utterance (
    id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id INTEGER NOT NULL,
    segment_seq INTEGER NOT NULL, seq INTEGER NOT NULL, start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL, raw_text TEXT NOT NULL,
    FOREIGN KEY (attempt_id, segment_seq) REFERENCES segment);
CREATE TABLE block (
    id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id INTEGER NOT NULL REFERENCES attempt,
    start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
    start_estimated INTEGER NOT NULL DEFAULT 0, end_estimated INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0,
    unsure INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE block_source (
    block_id INTEGER NOT NULL REFERENCES block, utterance_id INTEGER NOT NULL REFERENCES utterance,
    PRIMARY KEY (block_id, utterance_id));
CREATE TABLE edit_batch (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run,
    kind TEXT NOT NULL, part_id INTEGER REFERENCES part,
    before_attempt_id INTEGER REFERENCES attempt, after_attempt_id INTEGER REFERENCES attempt,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, undone_at TEXT);
CREATE TABLE edit_change (
    batch_id INTEGER NOT NULL REFERENCES edit_batch ON DELETE CASCADE,
    block_id INTEGER NOT NULL REFERENCES block, before_json TEXT NOT NULL,
    after_json TEXT NOT NULL, PRIMARY KEY (batch_id, block_id));
CREATE INDEX block_by_attempt ON block (attempt_id, start_ms);
CREATE INDEX utterance_by_segment ON utterance (attempt_id, segment_seq);
"""
_SCHEMA_2 = """
CREATE TABLE speaker (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run,
    seq INTEGER NOT NULL, name TEXT NOT NULL DEFAULT '', UNIQUE (run_id, seq));
ALTER TABLE segment ADD COLUMN speaker_id INTEGER REFERENCES speaker;
ALTER TABLE segment ADD COLUMN speaker_unsure INTEGER NOT NULL DEFAULT 0;
ALTER TABLE block ADD COLUMN speaker_id INTEGER REFERENCES speaker;
ALTER TABLE block ADD COLUMN speaker_unsure INTEGER NOT NULL DEFAULT 0;
"""
_SCHEMA_3 = "ALTER TABLE utterance ADD COLUMN doubt REAL;"
MIGRATIONS = [_SCHEMA_1, _SCHEMA_2, _SCHEMA_3]
_EDITABLE = ("text", "reviewed", "unsure", "speaker_id", "speaker_unsure")
_ENDED = ("completed", "incomplete")
_TIMES = ("start_ms", "end_ms", "start_estimated", "end_estimated")
_STATE = (*_EDITABLE, *_TIMES, "active")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            self._db.close()
            raise EngineError("DB_NEWER")
        for pragma in ("journal_mode = WAL", "foreign_keys = ON", "secure_delete = ON"):
            self._db.execute(f"PRAGMA {pragma}")
        if 0 < version < len(MIGRATIONS):
            self._backup(path.parent / "backup" / path.name)
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            self._db.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")

    def _backup(self, target: Path) -> None:
        target.parent.mkdir(exist_ok=True)
        target.unlink(missing_ok=True)
        with closing(sqlite3.connect(target)) as copy:
            self._db.backup(copy)

    def close(self) -> None:
        self._db.close()

    def _change(self):
        """One transaction: all of it is saved or none."""
        return _Transaction(self._db)

    def _one(self, sql: str, *values) -> sqlite3.Row | None:
        return self._db.execute(sql, values).fetchone()

    # Meetings and runs

    def add_meeting(self, path: Path, sha256: str) -> int:
        with self._change() as db:
            db.execute(
                "INSERT INTO meeting (title, source_path, source_sha256) VALUES (?, ?, ?) "
                "ON CONFLICT (source_sha256) DO UPDATE SET source_path = excluded.source_path",
                (clean(path.stem), str(path), sha256),
            )
        return self._one("SELECT id FROM meeting WHERE source_sha256 = ?", sha256)["id"]

    def source(self, meeting: int) -> tuple[Path, str]:
        row = self._one("SELECT source_path, source_sha256 FROM meeting WHERE id = ?", meeting)
        return Path(row["source_path"]), row["source_sha256"]

    def meetings(self) -> list[Meeting]:
        rows = self._db.execute(
            "SELECT m.id, m.title, r.id AS run_id, r.state FROM meeting m LEFT JOIN run r "
            "ON r.id = (SELECT max(id) FROM run WHERE meeting_id = m.id) "
            "ORDER BY r.id IS NULL DESC, r.id DESC, m.id DESC"  # the latest work first
        )
        return [Meeting(**row) for row in rows]

    def voice_segments(self, run: int) -> list[tuple[int, int]]:
        """First sample and length of every stretch in which one known voice speaks."""
        rows = self._db.execute(
            "SELECT s.start_sample, s.sample_count FROM segment s "
            "JOIN part p ON p.current_attempt_id = s.attempt_id "
            "WHERE p.run_id = ? AND s.speaker_id IS NOT NULL ORDER BY s.start_sample",
            (run,),
        )
        return [tuple(row) for row in rows]

    def create_run(self, meeting: int, profile: str, part_minutes: int, settings: str) -> int:
        with self._change() as db:
            return db.execute(
                "INSERT INTO run (meeting_id, profile, part_minutes, settings_json, state) "
                "VALUES (?, ?, ?, ?, 'queued')",
                (meeting, profile, part_minutes, settings),
            ).lastrowid

    def run_job(self, run: int) -> sqlite3.Row:
        return self._one("SELECT meeting_id, part_minutes, settings_json FROM run WHERE id=?", run)

    def next_queued(self) -> int | None:
        row = self._one("SELECT id FROM run WHERE state = 'queued' ORDER BY id")
        return row and row["id"]

    def set_state(self, run: int, state: str, error_code: str | None = None) -> None:
        with self._change() as db:
            db.execute(
                "UPDATE run SET state = ?, error_code = ?, finished_at = "
                "CASE WHEN ? IN ('queued', 'running') THEN NULL ELSE CURRENT_TIMESTAMP END "
                "WHERE id = ?",
                (state, error_code, state, run),
            )

    def interrupt_unfinished(self) -> None:
        with self._change() as db:
            db.execute("UPDATE run SET state = 'interrupted' WHERE state IN ('queued', 'running')")

    def run(self, run: int) -> Run:
        row = self._one(
            "SELECT r.id, r.meeting_id, m.title, r.profile, r.state, r.error_code FROM run r "
            "JOIN meeting m ON m.id = r.meeting_id WHERE r.id = ?",
            run,
        )
        parts = self._db.execute(
            "SELECT p.seq, p.start_sample, p.sample_count, a.state, a.error_code, "
            "coalesce((SELECT sum(sample_count) FROM segment "
            "WHERE attempt_id = a.id AND state != 'pending'), 0) AS finished "
            "FROM part p JOIN attempt a ON a.id = p.current_attempt_id "
            "WHERE p.run_id = ? ORDER BY p.seq",
            (run,),
        )
        views = tuple(
            Part(
                p["seq"],
                _ms(p["start_sample"]),
                _ms(p["start_sample"] + p["sample_count"]),
                p["state"],
                p["finished"] / p["sample_count"],
                p["error_code"],
            )
            for p in parts
        )
        speakers = self._db.execute(
            "SELECT id, seq, name FROM speaker WHERE run_id = ? ORDER BY seq", (run,)
        )
        return Run(**row, parts=views, speakers=tuple(Speaker(**s) for s in speakers))

    # Transcription results

    def save_plan(
        self,
        run: int,
        parts: list[list[tuple[int, int]]],
        who: dict[int, tuple[int, bool]] | None = None,
    ) -> None:
        """`who` gives the speaker, and whether that is certain, by first sample."""
        who = who or {}
        with self._change() as db:
            people = {
                seq: db.execute(
                    "INSERT INTO speaker (run_id, seq) VALUES (?, ?)", (run, seq)
                ).lastrowid
                for seq in sorted({speaker for speaker, _ in who.values()})
            }
            voice = {start: (people[seq], not sure) for start, (seq, sure) in who.items()}
            row = self._one("SELECT profile, settings_json, meeting_id FROM run WHERE id = ?", run)
            for seq, segments in enumerate(parts):
                start = segments[0][0]
                count = sum(size for _, size in segments)
                part = db.execute(
                    "INSERT INTO part (run_id, seq, start_sample, sample_count) "
                    "VALUES (?, ?, ?, ?)",
                    (run, seq, start, count),
                ).lastrowid
                attempt = db.execute(
                    "INSERT INTO attempt (part_id, profile, settings_json) VALUES (?, ?, ?)",
                    (part, row["profile"], row["settings_json"]),
                ).lastrowid
                db.execute("UPDATE part SET current_attempt_id = ? WHERE id = ?", (attempt, part))
                db.executemany(
                    "INSERT INTO segment (attempt_id, seq, start_sample, sample_count, "
                    "speaker_id, speaker_unsure) VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (attempt, i, s, n, *voice.get(s, (None, False)))
                        for i, (s, n) in enumerate(segments)
                    ],
                )
            duration = _ms(sum(parts[-1][-1])) if parts else 0
            db.execute(
                "UPDATE meeting SET duration_ms = ? WHERE id = ?", (duration, row["meeting_id"])
            )
            db.execute(
                "UPDATE run SET range_start_ms = 0, range_end_ms = ? WHERE id = ?", (duration, run)
            )

    def pending(self, run: int) -> list[tuple[int, list[tuple[int, int, int]]]]:
        """Unfinished segments (seq, start, count) of every part that has not failed."""
        rows = self._db.execute(
            "SELECT p.seq AS part, s.seq, s.start_sample, s.sample_count FROM part p "
            "JOIN attempt a ON a.id = p.current_attempt_id JOIN segment s ON s.attempt_id = a.id "
            "WHERE p.run_id = ? AND s.state = 'pending' AND a.state != 'failed' "
            "ORDER BY p.seq, s.seq",
            (run,),
        )
        parts: dict[int, list[tuple[int, int, int]]] = {}
        for row in rows:
            parts.setdefault(row["part"], []).append((row[1], row[2], row[3]))
        return list(parts.items())

    def is_planned(self, run: int) -> bool:
        return self._one("SELECT 1 FROM part WHERE run_id = ?", run) is not None

    def _attempt(self, run: int, part: int) -> int:
        row = self._one(
            "SELECT current_attempt_id AS id FROM part WHERE run_id = ? AND seq = ?", run, part
        )
        return row["id"]

    def save_segment(self, run: int, part: int, seq: int, spans: list[TextSpan] | None) -> None:
        """Sentences and the segment's state together; `spans` is None for silence."""
        attempt = self._attempt(run, part)
        with self._change() as db:
            updated = db.execute(
                "UPDATE segment SET state = ? WHERE attempt_id = ? AND seq = ? "
                "AND state = 'pending'",
                ("silent" if spans is None else "done", attempt, seq),
            ).rowcount
            if not updated:
                return
            for number, span in enumerate(spans or []):
                times = (round(span.start * 1000), round(span.end * 1000))
                utterance = db.execute(
                    "INSERT INTO utterance (attempt_id, segment_seq, seq, start_ms, end_ms, "
                    "raw_text, doubt) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (attempt, seq, number, *times, span.text, span.doubt),
                ).lastrowid
                block = db.execute(
                    "INSERT INTO block (attempt_id, start_ms, end_ms, text, speaker_id, "
                    "speaker_unsure) SELECT ?, ?, ?, ?, speaker_id, speaker_unsure "
                    "FROM segment WHERE attempt_id = ? AND seq = ?",
                    (attempt, *times, span.text, attempt, seq),
                ).lastrowid
                db.execute("INSERT INTO block_source VALUES (?, ?)", (block, utterance))
            left = self._one(
                "SELECT count(*) AS n FROM segment WHERE attempt_id = ? AND state = 'pending'",
                attempt,
            )["n"]
            db.execute(
                "UPDATE attempt SET state = CASE WHEN ? = 0 THEN 'done' "
                "WHEN state = 'failed' THEN 'failed' ELSE 'running' END WHERE id = ?",
                (left, attempt),
            )

    def fail_part(self, run: int, part: int, code: str) -> None:
        with self._change() as db:
            db.execute(
                "UPDATE attempt SET state = 'failed', error_code = ? WHERE id = ?",
                (code, self._attempt(run, part)),
            )

    def reopen_failed(self, run: int) -> None:
        """Let failed parts continue; finished segments and their edits are kept."""
        with self._change() as db:
            db.execute(
                "UPDATE attempt SET state = 'pending', error_code = NULL WHERE state = 'failed' "
                "AND id IN (SELECT current_attempt_id FROM part WHERE run_id = ?)",
                (run,),
            )

    def set_engine(self, run: int, engine: str) -> None:
        """Record the model of unfinished parts; refuse to mix two models in one part."""
        unfinished = (
            "id IN (SELECT current_attempt_id FROM part WHERE run_id = ?) "
            "AND state NOT IN ('done', 'failed')"
        )
        other = self._one(
            f"SELECT 1 FROM attempt WHERE {unfinished} AND engine IS NOT NULL AND engine != ?",
            run,
            engine,
        )
        if other:
            raise EngineError("MODEL_CHANGED")
        with self._change() as db:
            db.execute(f"UPDATE attempt SET engine = ? WHERE {unfinished}", (engine, run))

    # Sentences and edits

    def sentences(self, run: int) -> list[Sentence]:
        rows = self._db.execute(
            "SELECT b.id, p.seq AS part, b.start_ms, b.end_ms, b.text, b.reviewed, b.unsure, "
            "b.start_estimated, b.end_estimated, b.speaker_id, b.speaker_unsure, "
            "(SELECT group_concat(raw_text, ' ') FROM "
            "(SELECT u.raw_text FROM block_source s JOIN utterance u ON u.id = s.utterance_id "
            "WHERE s.block_id = b.id ORDER BY u.start_ms, u.id)) AS raw_text, "
            "(SELECT max(u.doubt) FROM block_source s JOIN utterance u ON u.id = s.utterance_id "
            "WHERE s.block_id = b.id) AS doubt "
            "FROM part p JOIN block b ON b.attempt_id = p.current_attempt_id "
            "WHERE p.run_id = ? AND b.active ORDER BY p.seq, b.start_ms, b.id",
            (run,),
        )
        flags = ("reviewed", "unsure", "start_estimated", "end_estimated", "speaker_unsure")
        return [Sentence(**(dict(r) | {f: bool(r[f]) for f in flags})) for r in rows]

    def edit(self, block: int, kind: str, **values) -> None:
        """Change one sentence as one undoable step."""
        row = self._active(block)
        before = {name: row[name] for name in _EDITABLE}
        after = before | values
        if after == before:
            return
        with self._change():
            self._record(row["run_id"], kind, {block: (before, after)})

    def name_speaker(self, speaker: int, name: str) -> None:
        with self._change() as db:
            db.execute("UPDATE speaker SET name = ? WHERE id = ?", (name, speaker))

    def add_speaker(self, block: int) -> int:
        row = self._active(block)
        with self._change() as db:
            new = db.execute(
                "INSERT INTO speaker (run_id, seq) SELECT ?, coalesce(max(seq), -1) + 1 "
                "FROM speaker WHERE run_id = ?",
                (row["run_id"], row["run_id"]),
            ).lastrowid
            before = {name: row[name] for name in _EDITABLE}
            after = before | {"speaker_id": new, "speaker_unsure": 0}
            self._record(row["run_id"], "speaker", {block: (before, after)})
        return new

    def join_speakers(self, speaker: int, other: int) -> None:
        """One undoable step; the empty speaker stays, so that undo can bring it back."""
        run = self._one("SELECT run_id FROM speaker WHERE id = ?", speaker)["run_id"]
        rows = self._db.execute(
            "SELECT b.* FROM block b JOIN part p ON p.current_attempt_id = b.attempt_id "
            "WHERE p.run_id = ? AND b.speaker_id = ? AND b.active",
            (run, speaker),
        ).fetchall()
        # Sentences still to come belong to the voice as it was found.
        if self._one("SELECT state FROM run WHERE id = ?", run)["state"] not in _ENDED:
            raise EngineError("JOIN_LATER")
        changes = {}
        for row in rows:
            before = {name: row[name] for name in _EDITABLE}
            changes[row["id"]] = (before, before | {"speaker_id": other})
        if changes and speaker != other:
            with self._change():
                self._record(run, "speaker", changes)

    def split(self, block: int, head: str, tail: str) -> int:
        """Cut one sentence in two; the time of the cut is estimated from the text length."""
        row = self._active(block)
        start, end = row["start_ms"], row["end_ms"]
        cut = start + round((end - start) * len(head) / max(len(head) + len(tail), 1))
        if not head or not tail or not start < cut < end:
            raise EngineError("SPLIT_EMPTY")
        if "".join((head + tail).split()) != "".join(row["text"].split()):
            raise EngineError("SENTENCE_GONE")
        before = {name: row[name] for name in _STATE}
        first = before | {"text": head, "end_ms": cut, "end_estimated": 1, "reviewed": 0}
        second = before | {"text": tail, "start_ms": cut, "start_estimated": 1, "reviewed": 0}
        with self._change() as db:
            new = db.execute(
                "INSERT INTO block (attempt_id, start_ms, end_ms, text, active) "
                "VALUES (?, ?, ?, ?, 0)",
                (row["attempt_id"], cut, end, tail),
            ).lastrowid
            db.execute(
                "INSERT INTO block_source SELECT ?, utterance_id FROM block_source "
                "WHERE block_id = ?",
                (new, block),
            )
            changes = {block: (before, first), new: (second | {"active": 0}, second)}
            self._record(row["run_id"], "split", changes)
        return new

    def merge(self, first: int, second: int) -> None:
        """Join a sentence with the next one of the same part."""
        one, two = self._active(first), self._active(second)
        order = [s.id for s in self.sentences(one["run_id"])]
        if one["attempt_id"] != two["attempt_id"]:
            raise EngineError("MERGE_PARTS")
        if order.index(second) != order.index(first) + 1:
            raise EngineError("SENTENCE_GONE")
        sources = [self._sources(first), self._sources(second)]
        before = {name: one[name] for name in _STATE} | {"sources": sources[0]}
        longer = max(one, two, key=lambda row: row["end_ms"] - row["start_ms"])
        after = before | {
            "text": f"{one['text']} {two['text']}".strip(),
            "end_ms": max(one["end_ms"], two["end_ms"]),
            "end_estimated": two["end_estimated"],
            "reviewed": 0,
            "unsure": one["unsure"] or two["unsure"],
            "speaker_id": longer["speaker_id"],
            "speaker_unsure": int(one["speaker_id"] != two["speaker_id"]),
            "sources": sorted({*sources[0], *sources[1]}),
        }
        gone = {name: two[name] for name in _STATE}
        with self._change():
            changes = {first: (before, after), second: (gone, gone | {"active": 0})}
            self._record(one["run_id"], "merge", changes)

    def _active(self, block: int) -> sqlite3.Row:
        row = self._one(
            "SELECT p.run_id, b.* FROM block b JOIN part p ON p.current_attempt_id = b.attempt_id "
            "WHERE b.id = ? AND b.active",
            block,
        )
        if row is None:
            raise EngineError("SENTENCE_GONE")
        return row

    def _sources(self, block: int) -> list[int]:
        rows = self._db.execute(
            "SELECT utterance_id FROM block_source WHERE block_id = ? ORDER BY 1", (block,)
        )
        return [row[0] for row in rows]

    def _record(self, run: int, kind: str, changes: dict[int, tuple[dict, dict]]) -> None:
        """Apply the changes as one undoable step, inside the caller's transaction."""
        db = self._db
        db.execute("DELETE FROM edit_batch WHERE run_id = ? AND undone_at IS NOT NULL", (run,))
        batch = db.execute(
            "INSERT INTO edit_batch (run_id, kind) VALUES (?, ?)", (run, kind)
        ).lastrowid
        for block, states in changes.items():
            texts = [json.dumps(state, ensure_ascii=False) for state in states]
            db.execute("INSERT INTO edit_change VALUES (?, ?, ?, ?)", (batch, block, *texts))
            self._apply(block, states[1])

    def undo(self, run: int) -> int | None:
        return self._step(run, "undone_at IS NULL ORDER BY id DESC", "before_json", True)

    def redo(self, run: int) -> int | None:
        return self._step(run, "undone_at IS NOT NULL ORDER BY id", "after_json", False)

    def _step(self, run: int, which: str, column: str, undone: bool) -> int | None:
        """Move one step through the edit history; returns a changed sentence."""
        batch = self._one(f"SELECT id FROM edit_batch WHERE run_id = ? AND {which}", run)
        if batch is None:
            return None
        with self._change() as db:
            changes = db.execute(
                f"SELECT block_id, {column} AS state FROM edit_change WHERE batch_id = ?",
                (batch["id"],),
            ).fetchall()
            states = {c["block_id"]: json.loads(c["state"]) for c in changes}
            for block, state in states.items():
                self._apply(block, state)
            moment = "CURRENT_TIMESTAMP" if undone else "NULL"
            db.execute(f"UPDATE edit_batch SET undone_at = {moment} WHERE id = ?", (batch["id"],))
        shown = [block for block, state in states.items() if state.get("active", 1)]
        return min(shown, key=lambda block: states[block].get("start_ms", 0))

    def _apply(self, block: int, values: dict) -> None:
        columns = [name for name in _STATE if name in values]
        self._db.execute(
            f"UPDATE block SET {', '.join(f'{name} = ?' for name in columns)} WHERE id = ?",
            (*(values[name] for name in columns), block),
        )
        if "sources" in values:
            self._db.execute("DELETE FROM block_source WHERE block_id = ?", (block,))
            self._db.executemany(
                "INSERT INTO block_source VALUES (?, ?)", [(block, u) for u in values["sources"]]
            )


class _Transaction:
    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def __enter__(self) -> sqlite3.Connection:
        self._db.execute("BEGIN IMMEDIATE")
        return self._db

    def __exit__(self, kind, error, _trace) -> None:
        if kind is None:
            try:
                self._db.execute("COMMIT")
                return
            except sqlite3.Error as problem:
                error = problem
        if self._db.in_transaction:  # a full disk has already ended it
            self._db.execute("ROLLBACK")
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise EngineError("DISK_FULL") from error
        if kind is None:
            raise error


def _ms(samples: int) -> int:
    return samples * 1000 // SAMPLE_RATE
