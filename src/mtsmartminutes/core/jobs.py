"""Core Engine: every command a shell can give, the job queue and the worker process.

One thread owns the database and all state. Commands return a Future; events are sent to the
callback from that thread, so a shell must pass them on to its own thread.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import multiprocessing
import os
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from importlib.util import find_spec
from pathlib import Path

from . import registry, worker
from .config import AsrProfile, AudioConfig, Config
from .contracts import EngineError, Meeting, Run, Sentence, TextSpan
from .service import sha256
from .store import Store
from .text import clean

STOP_SECONDS = 5.0
_CACHE_VERSION = 1
_log = logging.getLogger("mtsmartminutes")


@dataclass(frozen=True)
class RunChanged:
    """The state or progress of a run changed."""

    run: int


@dataclass(frozen=True)
class StageChanged:
    run: int
    stage: str
    share: float | None = None


@dataclass(frozen=True)
class SentencesAdded:
    run: int


@dataclass(eq=False)
class _Active:
    run: int
    process: multiprocessing.Process
    stop: object
    outcome: str | None = None
    warning: str | None = None
    cancelled: bool = False
    timer: threading.Timer | None = field(default=None)


class CoreEngine:
    def __init__(self, config: Config, on_event: Callable[[object], None] = lambda e: None):
        self.config = config
        self._on_event = on_event
        self._data = Path(config.app.data_dir)
        try:
            self._data.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise EngineError("DATA_DIR") from error
        self._lock = _lock(self._data / "mtsm.lock")
        self._log_handler = _open_log(self._data / "logs")
        self._active: _Active | None = None
        self._deaths = 0
        self._closing = False
        registry.check(config)
        for left in (self._data / "cache").glob("*.partial"):  # a stopped preparation
            left.unlink(missing_ok=True)
        self._thread = ThreadPoolExecutor(1, "core")
        self._files = ThreadPoolExecutor(1, "files")  # reading a large file takes a while
        try:
            self._store: Store = self._thread.submit(Store, self._data / "mtsm.db").result()
        except BaseException:
            self._thread.shutdown()
            self._release()
            raise
        self._thread.submit(self._store.interrupt_unfinished).result()

    def close(self) -> None:
        """Stop work at once; an unfinished run can be resumed later."""
        self._files.shutdown(wait=False, cancel_futures=True)
        self._thread.submit(self._shut_down).result()
        self._thread.shutdown()
        self._release()

    def _shut_down(self) -> None:
        self._closing = True
        if self._active:
            self._kill(self._active)
            self._active.process.join()
        self._store.interrupt_unfinished()
        self._store.close()

    def _release(self) -> None:
        _log.removeHandler(self._log_handler)
        self._log_handler.close()
        os.close(self._lock)

    # Commands

    def profiles(self) -> list[str]:
        """Those that this machine can run."""
        known = self.config.asr.profiles.items()
        return [name for name, p in known if not p.needs or find_spec(p.needs)]

    def import_media(self, path: Path) -> Future[int]:
        def add() -> int:
            digest = self._check(path)
            store = lambda: self._store.add_meeting(path.resolve(), digest)  # noqa: E731
            return self._thread.submit(store).result()

        return self._files.submit(add)

    def meetings(self) -> Future[list[Meeting]]:
        return self._thread.submit(lambda: self._store.meetings())

    def start_run(
        self, meeting: int, profile: str, part_minutes: int, people: int | None = None
    ) -> Future[int]:
        """`people` who speak: 0 lets the program count them, None does not tell them apart."""
        return self._thread.submit(self._start, meeting, profile, part_minutes, people)

    def import_transcript(
        self, path: Path, profile: str, parts: list[tuple[int, int, list[TextSpan]]]
    ) -> Future[int]:
        """Open text made elsewhere for checking; each part is (start, samples, sentences)."""
        return self._thread.submit(self._import_transcript, path, profile, parts)

    def resume_run(self, run: int) -> Future[None]:
        return self._thread.submit(self._resume, run)

    def cancel_run(self, run: int) -> Future[None]:
        return self._thread.submit(self._cancel, run)

    def run(self, run: int) -> Future[Run]:
        return self._thread.submit(lambda: self._store.run(run))

    def sentences(self, run: int) -> Future[list[Sentence]]:
        return self._thread.submit(lambda: self._store.sentences(run))

    def edit_text(self, sentence: int, text: str) -> Future[None]:
        text = _one_line(text)
        return self._thread.submit(
            lambda: self._store.edit(sentence, "text", text=text, reviewed=False)
        )

    def set_review(self, sentence: int, reviewed: bool, unsure: bool) -> Future[None]:
        return self._thread.submit(
            lambda: self._store.edit(
                sentence,
                "review",
                reviewed=reviewed,
                unsure=unsure,
                **({"speaker_unsure": False} if reviewed else {}),  # the name was seen too
            )
        )

    def name_speaker(self, speaker: int, name: str) -> Future[None]:
        """The name appears everywhere in the transcript; an empty one takes it away."""
        return self._thread.submit(lambda: self._store.name_speaker(speaker, _one_line(name)))

    def set_speaker(self, sentence: int, speaker: int) -> Future[None]:
        return self._thread.submit(
            lambda: self._store.edit(sentence, "speaker", speaker_id=speaker, speaker_unsure=False)
        )

    def add_speaker(self, sentence: int) -> Future[int]:
        """Give this sentence to a person the program has not found."""
        return self._thread.submit(lambda: self._store.add_speaker(sentence))

    def join_speakers(self, speaker: int, other: int) -> Future[None]:
        """Two voices are one person: every sentence of `speaker` goes to `other`."""
        return self._thread.submit(lambda: self._store.join_speakers(speaker, other))

    def split(self, sentence: int, head: str, tail: str) -> Future[int]:
        """Cut a sentence into the two given texts; returns the new second sentence."""
        return self._thread.submit(
            lambda: self._store.split(sentence, _one_line(head), _one_line(tail))
        )

    def merge(self, first: int, second: int) -> Future[None]:
        return self._thread.submit(lambda: self._store.merge(first, second))

    def undo(self, run: int) -> Future[int | None]:
        return self._thread.submit(lambda: self._store.undo(run))

    def redo(self, run: int) -> Future[int | None]:
        return self._thread.submit(lambda: self._store.redo(run))

    def ensure_audio(self, meeting: int) -> Future[Path]:
        """Audio for playback, never with noise reduction."""

        def prepare() -> Path:
            source, digest = self._thread.submit(lambda: self._store.source(meeting)).result()
            cache = self._cache(digest, denoise=False)
            worker.ensure_cache(self.config, source, digest, cache, denoise=False)
            return cache

        return self._files.submit(prepare)

    def export(self, run: int, kind: str, path: Path) -> Future[None]:
        return self._thread.submit(
            lambda: registry.create_exporter(kind).write(
                path, self._store.run(run), self._store.sentences(run)
            )
        )

    # Work on the core thread

    def _check(self, path: Path) -> str:
        """The hash of a file that has sound."""
        if not path.is_file():
            raise EngineError("SOURCE_MISSING")
        try:
            media = registry.create_media(self.config)
            # Sound may begin later than the picture.
            sound = len(media.load(path, 0.0, 1.0)) or media.describe(path)[0]
        except FileNotFoundError as error:
            raise EngineError("FFMPEG_MISSING") from error
        except RuntimeError as error:
            raise EngineError("MEDIA_UNREADABLE") from error
        if not sound:
            raise EngineError("MEDIA_UNREADABLE")
        return sha256(path)

    def _start(self, meeting: int, profile: str, part_minutes: int, people: int | None) -> int:
        settings = self._settings(profile, part_minutes, people)
        run = self._store.create_run(meeting, profile, part_minutes, settings)
        self._changed(run)
        self._next()
        return run

    def _settings(self, profile: str, part_minutes: int, people: int | None = None) -> str:
        audio = replace(self.config.audio, part_minutes=part_minutes)  # checks the range
        settings = {"audio": asdict(audio), "asr": asdict(self.config.asr.get(profile))}
        settings["people"] = people
        return json.dumps(settings, ensure_ascii=False)

    def _import_transcript(self, path: Path, profile: str, parts: list) -> int:
        meeting = self._store.add_meeting(path.resolve(), self._check(path))
        run = self._store.create_run(meeting, profile, 5, self._settings(profile, 5))
        self._store.save_plan(run, [[(start, count)] for start, count, _ in parts])
        for number, (_, _, spans) in enumerate(parts):
            self._store.save_segment(run, number, 0, spans)
        self._store.set_state(run, "completed")
        return run

    def _resume(self, run: int) -> None:
        state = self._store.run(run).state
        if state in ("queued", "completed") or (self._active and self._active.run == run):
            return
        self._store.reopen_failed(run)
        self._deaths = 0
        self._store.set_state(run, "queued")
        self._changed(run)
        self._next()

    def _cancel(self, run: int) -> None:
        active = self._active
        if active is None or active.run != run:
            # "running" without a process: its end could not be saved, for example on a full disk.
            if self._store.run(run).state in ("queued", "running"):
                self._store.set_state(run, "cancelled")
                self._changed(run)
            return
        active.cancelled = True
        active.stop.set()
        active.timer = threading.Timer(STOP_SECONDS, self._kill, (active,))
        active.timer.daemon = True
        active.timer.start()

    def _next(self) -> None:
        if self._active or self._closing:
            return
        run = self._store.next_queued()
        if run is not None:
            self._launch(run)

    def _launch(self, run: int) -> None:
        row = self._store.run_job(run)
        settings = json.loads(row["settings_json"])
        config = replace(self.config, audio=AudioConfig(**settings["audio"]))
        source, digest = self._store.source(row["meeting_id"])
        job = worker.Job(
            config=config,
            profile=AsrProfile(**settings["asr"]),
            source=source,
            source_sha256=digest,
            cache=self._cache(digest, config.audio.denoise),
            part_minutes=row["part_minutes"],
            pending=self._store.pending(run) if self._store.is_planned(run) else None,
            people=settings.get("people"),
        )
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        stop = context.Event()
        process = context.Process(target=worker.main, args=(sender, stop, job), daemon=True)
        process.start()
        sender.close()
        self._active = active = _Active(run, process, stop)
        self._store.set_state(run, "running")
        _log.info("run %s started, audio %s", run, digest[:12])
        self._changed(run)
        threading.Thread(target=self._listen, args=(active, receiver), daemon=True).start()

    def _listen(self, active: _Active, receiver) -> None:
        try:
            while True:
                self._later(self._handle, active, receiver.recv())
        except (EOFError, OSError):
            pass
        active.process.join()
        self._later(self._ended, active)

    def _later(self, function: Callable, *values) -> None:
        def guarded() -> None:
            try:
                function(*values)
            except Exception as error:
                _log.error("run %s: %s", values[0].run, worker.safe_trace(error))
                if not self._closing:
                    values[0].outcome = getattr(error, "code", "INTERNAL")
                    self._kill(values[0])

        try:
            self._thread.submit(guarded)
        except RuntimeError:
            pass  # the program is closing

    def _handle(self, active: _Active, message: object) -> None:
        if active is not self._active or self._closing:
            return
        run = active.run
        match message:
            case worker.Stage(name, share):
                self._on_event(StageChanged(run, name, share))
            case worker.AudioShort():
                active.warning = "AUDIO_SHORT"
            case worker.PartsPlanned(parts, who):
                self._store.save_plan(run, parts, who)
                self._changed(run)
            case worker.EngineReady(engine):
                self._store.set_engine(run, engine)
            case worker.SegmentDone(part, segment, spans):
                self._store.save_segment(run, part, segment, spans)
                self._deaths = 0
                self._changed(run)
                if spans:
                    self._on_event(SentencesAdded(run))
            case worker.PartFailed(part, trace):
                _log.error("run %s part %s failed: %s", run, part, trace)
                self._store.fail_part(run, part, "INTERNAL")
                self._changed(run)
            case worker.Failed(code, trace):
                _log.error("run %s failed: %s %s", run, code, trace)
                active.outcome = active.outcome or code
            case worker.Finished():
                active.outcome = active.outcome or "finished"

    def _ended(self, active: _Active) -> None:
        if active is not self._active or self._closing:
            return
        self._active = None
        if active.timer:
            active.timer.cancel()
        run = active.run
        if active.outcome == "finished":
            done = all(part.state == "done" for part in self._store.run(run).parts)
            self._finish(run, "completed" if done else "incomplete", active.warning)
        elif active.outcome:
            self._finish(run, "failed", active.outcome)
        elif active.cancelled:
            self._finish(run, "cancelled")
        else:
            self._died(run)
        self._next()

    def _died(self, run: int) -> None:
        """The process vanished, for example because memory ran out: skip that part once."""
        self._deaths += 1
        pending = self._store.pending(run)
        if not pending or self._deaths > 1:
            self._finish(run, "failed", "WORKER_DIED")
            return
        self._store.fail_part(run, pending[0][0], "WORKER_DIED")
        if len(pending) > 1:
            self._launch(run)
        else:
            self._finish(run, "incomplete", "WORKER_DIED")

    def _finish(self, run: int, state: str, code: str | None = None) -> None:
        self._store.set_state(run, state, code)
        _log.info("run %s %s %s", run, state, code or "")
        self._changed(run)

    def _kill(self, active: _Active) -> None:
        if active.process.is_alive():
            active.process.terminate()

    def _cache(self, digest: str, denoise: bool) -> Path:
        name = f"{digest}{'-denoised' if denoise else ''}-v{_CACHE_VERSION}.wav"
        return self._data / "cache" / name

    def _changed(self, run: int) -> None:
        self._on_event(RunChanged(run))


def _lock(path: Path) -> int:
    """One program per data folder; Windows drops the lock if the program dies."""
    import msvcrt

    handle = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
    except OSError as error:
        os.close(handle)
        raise EngineError("ALREADY_OPEN") from error
    return handle


def _open_log(folder: Path) -> logging.Handler:
    folder.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        folder / "mtsm.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _log.addHandler(handler)
    _log.setLevel(logging.INFO)
    return handler


def _one_line(text: str) -> str:
    return clean(" ".join(text.splitlines()))
