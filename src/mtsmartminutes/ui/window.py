"""The main window: it shows Core's state and passes on the user's commands."""

from __future__ import annotations

import time
from bisect import bisect_right
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from mtsmartminutes.core.contracts import EngineError, Run, Sentence
from mtsmartminutes.core.jobs import CoreEngine, RunChanged, SentencesAdded, StageChanged

from .editor import TranscriptEditor
from .messages import PARTS, STAGES, STATES, error_text, short_time
from .player import SPEEDS, Player

FILES = "เสียงหรือวิดีโอ (*.mp3 *.wav *.m4a *.mp4 *.mkv)"
SUFFIXES = {".mp3", ".wav", ".m4a", ".mp4", ".mkv"}


class Bridge(QObject):
    """Brings Core's events and results to the window's thread."""

    event = Signal(object)
    result = Signal(object, object)

    def __init__(self) -> None:
        super().__init__()
        self.result.connect(lambda use, future: use(future))


class StartDialog(QDialog):
    def __init__(self, parent: QWidget, name: str, core: CoreEngine) -> None:
        super().__init__(parent)
        self.setWindowTitle("ถอดเสียง")
        self.profile = QComboBox()
        self.profile.addItems(core.profiles())
        self.profile.setCurrentText(core.config.asr.profile)
        self.minutes = QSpinBox(minimum=1, maximum=60, value=core.config.audio.part_minutes)
        self.minutes.setSuffix(" นาที")
        form = QFormLayout(self)
        form.addRow("ไฟล์", QLabel(name))
        form.addRow("โมเดล", self.profile)
        form.addRow("แบ่งช่วงละ", self.minutes)
        note = QLabel("เสียงไม่ออกจากเครื่องนี้ ระหว่างถอดยังตรวจแก้ส่วนที่เสร็จแล้วได้")
        form.addRow(note)
        buttons = QDialogButtonBox()
        ok = QDialogButtonBox.ButtonRole.AcceptRole
        buttons.addButton("เริ่มถอดเสียง", ok).clicked.connect(self.accept)
        cancel = QDialogButtonBox.ButtonRole.RejectRole
        buttons.addButton("ยกเลิก", cancel).clicked.connect(self.reject)
        form.addRow(buttons)


class MainWindow(QMainWindow):
    def __init__(self, open_core: Callable[[Callable], CoreEngine]) -> None:
        super().__init__()
        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.core = open_core(self.bridge.event.emit)
        self.run: Run | None = None
        self._meeting: int | None = None
        self._epoch = 0  # grows with every edit, so that older answers are not shown
        self._starts: list[int] = []
        self._speech_began: tuple[float, float] | None = None
        self.setWindowTitle("MTSmartMinutes")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._build()
        self._reload_meetings(select_first=True)

    # Layout

    def _build(self) -> None:
        self.editor = TranscriptEditor()
        self.player = Player()
        bar = QToolBar(movable=False)
        bar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(bar)

        def action(text: str, use: Callable, tip: str = "") -> QAction:
            item = QAction(text, self)
            item.triggered.connect(lambda: use())
            item.setToolTip(tip or text)
            bar.addAction(item)
            return item

        action("เปิดไฟล์เสียง", self.open_file)
        self.work = action("เริ่มถอดเสียง", self._toggle_work)
        bar.addSeparator()
        self.undo = action("ย้อนกลับ", lambda: self._history(self.core.undo), "Ctrl+Z")
        self.redo = action("ทำซ้ำ", lambda: self._history(self.core.redo), "Ctrl+Y")
        self.next = action("ไปจุดที่ต้องตรวจ", self.go_next)
        bar.addSeparator()
        self.export = action("ส่งออก txt", self.export_text)

        self.meetings = QListWidget()
        self.meetings.currentItemChanged.connect(self._on_meeting)
        self.parts = QListWidget()
        self.parts.itemClicked.connect(self._go_to_part)
        side = QWidget()
        column = QVBoxLayout(side)
        for title, widget in (("การประชุม", self.meetings), ("ช่วงงาน", self.parts)):
            column.addWidget(QLabel(title))
            column.addWidget(widget)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setContentsMargins(12, 8, 12, 8)
        self.notice.setStyleSheet("background:#fbeed6; color:#7d4a08")
        self.play = QPushButton("เล่น (F8)")
        self.play.clicked.connect(self.toggle_play)
        back = QPushButton("ย้อน 3 วินาที (F7)")
        back.clicked.connect(self.go_back)
        repeat = QPushButton("ฟังประโยคนี้ซ้ำ (F9)")
        repeat.clicked.connect(self.repeat)
        speed = QComboBox()
        speed.addItems([f"{s:g}×" for s in SPEEDS])
        speed.currentIndexChanged.connect(lambda i: self.player.set_speed(SPEEDS[i]))
        self.pause_box = QCheckBox("หยุดเสียงเมื่อพิมพ์")
        self.pause_box.setChecked(self.core.config.ui.pause_on_typing)
        self.where = QLabel()
        controls = QHBoxLayout()
        for widget in (self.play, back, repeat, speed, self.pause_box, self.where):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the cursor stays in the text
            controls.addWidget(widget)
        controls.addStretch()
        self.play_controls = (self.play, back, repeat)

        centre = QWidget()
        page = QVBoxLayout(centre)
        page.setContentsMargins(0, 0, 0, 8)
        page.addWidget(self.notice)
        page.addWidget(self.editor, 1)
        page.addLayout(controls)
        split = QSplitter()
        split.addWidget(side)
        split.addWidget(centre)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 1010])
        self.setCentralWidget(split)
        self.stage, self.bar, self.count = QLabel(), QProgressBar(), QLabel()
        self.bar.setMaximumWidth(260)
        self.statusBar().addWidget(self.stage)
        self.statusBar().addWidget(self.bar)
        self.statusBar().addPermanentWidget(self.count)

        for key, use in (
            ("F7", self.go_back),
            ("F8", self.toggle_play),
            ("F9", self.repeat),
            ("Ctrl+O", self.open_file),
        ):
            QShortcut(QKeySequence(key), self, activated=use)
        editor = self.editor
        editor.edited.connect(self._save_text)
        editor.review.connect(self._save_review)
        editor.play.connect(self._play_sentence)
        editor.typing.connect(self._on_typing)
        editor.current_changed.connect(self._on_current)
        editor.undo_wanted.connect(self.undo.trigger)
        editor.redo_wanted.connect(self.redo.trigger)
        editor.next_wanted.connect(self.accept_and_next)
        editor.refused.connect(self.say)
        self.player.moved.connect(self._on_moved)
        self.player.state_changed.connect(
            lambda on: self.play.setText("หยุด (F8)" if on else "เล่น (F8)")
        )
        self._show_run()

    # Talking to Core

    def ask(self, future: Future, use: Callable = lambda value: None) -> None:
        def on_done(finished: Future) -> None:
            error = finished.exception()
            if error is None:
                use(finished.result())
            else:
                self.problem(error)

        def forward(finished: Future) -> None:
            try:
                self.bridge.result.emit(on_done, finished)
            except RuntimeError:
                pass  # the window is gone

        future.add_done_callback(forward)

    def problem(self, error: BaseException) -> None:
        code = error.code if isinstance(error, EngineError) else "INTERNAL"
        QMessageBox.warning(self, "MTSmartMinutes", error_text(code))

    def say(self, text: str) -> None:
        self.statusBar().showMessage(text, 5000)

    def _on_event(self, event: object) -> None:
        if isinstance(event, RunChanged):
            self._reload_meetings()
        if self.run is None or event.run != self.run.id:
            return
        match event:
            case RunChanged(run):
                self.ask(self.core.run(run), self._update_run)
            case SentencesAdded():
                self._reload_sentences()
            case StageChanged(_, stage):
                self.stage.setText(STAGES[stage])
                self._speech_began = None
                if stage == "speech":
                    self._speech_began = (time.monotonic(), self.run.progress)

    # Meetings

    def open_file(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "เปิดไฟล์เสียง", "", FILES)
        if name:
            self.import_file(Path(name))

    def import_file(self, path: Path) -> None:
        self.say("กำลังตรวจไฟล์")
        self.ask(self.core.import_media(path), self._imported)

    def _imported(self, meeting: int) -> None:
        def show(meetings) -> None:
            found = next(m for m in meetings if m.id == meeting)
            self._fill_meetings(meetings, meeting)
            if found.run_id is None:
                self._start(meeting, found.title)
            else:
                self.say("ไฟล์นี้เคยนำเข้าแล้ว จึงเปิดงานเดิมให้")

        self.ask(self.core.meetings(), show)

    def _start(self, meeting: int, title: str) -> None:
        dialog = StartDialog(self, title, self.core)
        if dialog.exec():
            self.start_run(meeting, dialog.profile.currentText(), dialog.minutes.value())

    def start_run(self, meeting: int, profile: str, minutes: int) -> None:
        def started(_run: int) -> None:
            self._meeting = None  # show the new run even if the meeting is already selected
            self._reload_meetings(select=meeting)

        self.ask(self.core.start_run(meeting, profile, minutes), started)

    def _reload_meetings(self, select: int | None = None, select_first: bool = False) -> None:
        def show(meetings) -> None:
            first = meetings[0].id if select_first and meetings else None
            self._fill_meetings(meetings, select or first)

        self.ask(self.core.meetings(), show)

    def _fill_meetings(self, meetings, select: int | None) -> None:
        chosen = self.meetings.currentItem()
        select = select or (chosen and chosen.data(Qt.ItemDataRole.UserRole).id)
        self.meetings.blockSignals(True)
        self.meetings.clear()
        for meeting in meetings:
            item = QListWidgetItem(f"{meeting.title}\n{STATES[meeting.state]}")
            item.setData(Qt.ItemDataRole.UserRole, meeting)
            self.meetings.addItem(item)
            if meeting.id == select:
                self.meetings.setCurrentItem(item)
        self.meetings.blockSignals(False)
        current = self.meetings.currentItem()
        meeting = current and current.data(Qt.ItemDataRole.UserRole)
        if meeting and meeting.id != self._meeting:
            self._on_meeting(current)

    def _on_meeting(self, item: QListWidgetItem | None, _old=None) -> None:
        if item is None:
            return
        self.editor.flush()
        meeting = item.data(Qt.ItemDataRole.UserRole)
        self._meeting, self.run = meeting.id, None
        self._epoch += 1
        self.player.load(None)
        self.stage.clear()
        self.editor.show_rows([])
        if meeting.run_id is None:
            self._show_run()
            return

        def show(run: Run) -> None:
            if self._meeting == run.meeting_id:
                self._update_run(run)
                self._reload_sentences()

        self.ask(self.core.run(meeting.run_id), show)

    def _update_run(self, run: Run) -> None:
        if run.meeting_id != self._meeting or (self.run and run.id < self.run.id):
            return
        self.run = run
        self._show_run()

    def _show_run(self) -> None:
        run, rows = self.run, self.editor.rows
        self.parts.clear()
        for part in run.parts if run else ():
            state = PARTS[part.state]
            if 0 < part.progress < 1:
                state += f" {part.progress:.0%}"
            own = [r for r in rows if r.part == part.seq]
            if own:
                state += f" · ตรวจแล้ว {sum(not r.needs_review for r in own)}/{len(own)}"
            span = f"{short_time(part.start_ms)} – {short_time(part.end_ms)}"
            item = QListWidgetItem(f"{span}\n{state}")
            item.setData(Qt.ItemDataRole.UserRole, part.seq)
            if part.state == "failed":
                item.setForeground(Qt.GlobalColor.darkRed)
            self.parts.addItem(item)
        busy = bool(run) and run.state in ("queued", "running")
        self.bar.setVisible(busy)
        self.bar.setRange(0, 1000 if run and run.parts else 0)
        self.bar.setValue(round(1000 * run.progress) if run else 0)
        if run and not busy:
            self.stage.setText(STATES[run.state])
        elif run and self._speech_began and run.progress > self._speech_began[1]:
            began, before = self._speech_began
            left = (time.monotonic() - began) * (1 - run.progress) / (run.progress - before)
            self.stage.setText(f"กำลังถอดเสียง เหลืออีกราว {max(1, round(left / 60))} นาที")
        labels = {None: "เริ่มถอดเสียง", "queued": "หยุดถอด", "running": "หยุดถอด"}
        self.work.setText(labels.get(run.state if run else None, "ทำต่อ"))
        self.work.setEnabled(self._meeting is not None and not (run and run.state == "completed"))
        for item in (self.undo, self.redo, self.next, self.export):
            item.setEnabled(bool(rows))
        for widget in self.play_controls:
            widget.setEnabled(bool(rows))
        left = sum(r.needs_review for r in rows)
        self.count.setText(f"ต้องตรวจอีก {left} จาก {len(rows)} ประโยค" if rows else "")
        self._show_notice()

    def _show_notice(self) -> None:
        run, text = self.run, ""
        if self._meeting is None:
            text = 'เริ่มใช้งาน: กด "เปิดไฟล์เสียง" หรือลากไฟล์มาวางในหน้าต่างนี้'
        elif run is None:
            text = 'ยังไม่ได้ถอดเสียงไฟล์นี้ กด "เริ่มถอดเสียง"'
        elif run.state in ("failed", "incomplete") and run.error_code:
            text = error_text(run.error_code)
        elif run.state == "incomplete":
            text = 'มีช่วงที่ถอดไม่สำเร็จ กด "ทำต่อ" เพื่อถอดเฉพาะส่วนที่ขาด'
        elif run.state in ("cancelled", "interrupted"):
            text = 'งานนี้ยังถอดไม่ครบ กด "ทำต่อ" เพื่อถอดจากจุดที่ค้าง'
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def _toggle_work(self) -> None:
        if self.run is None:
            item = self.meetings.currentItem()
            if item:
                meeting = item.data(Qt.ItemDataRole.UserRole)
                self._start(meeting.id, meeting.title)
        elif self.run.state in ("queued", "running"):
            self.stage.setText("กำลังหยุด")
            self.ask(self.core.cancel_run(self.run.id))
        else:
            self.ask(self.core.resume_run(self.run.id))

    # Sentences

    def _reload_sentences(self, then: Callable = lambda: None) -> None:
        if self.run is None:
            return
        run, epoch = self.run.id, self._epoch

        def show(rows: list[Sentence]) -> None:
            if self.run is None or self.run.id != run:
                return
            if epoch != self._epoch:  # an edit was made meanwhile
                self._reload_sentences(then)
                return
            self.editor.show_rows(rows)
            self._starts = [r.start_ms for r in self.editor.rows]
            self._show_run()
            if rows and not self.player.ready:
                self.ask(self.core.ensure_audio(self.run.meeting_id), self._audio_ready)
            then()

        self.ask(self.core.sentences(run), show)

    def _save_text(self, sentence: int, text: str) -> None:
        self._epoch += 1
        self.ask(self.core.edit_text(sentence, text), lambda _: self._reload_sentences())

    def _save_review(self, sentence: int, reviewed: bool, unsure: bool) -> None:
        self._epoch += 1
        future = self.core.set_review(sentence, reviewed, unsure)
        self.ask(future, lambda _: self._reload_sentences())

    def _history(self, command: Callable) -> None:
        if self.run is None:
            return
        self.editor.flush()
        self._epoch += 1

        def moved(sentence: int | None) -> None:
            if sentence is None:
                self.say("ไม่มีรายการแล้ว")
            else:
                self._reload_sentences(lambda: self.editor.go_to(sentence))

        self.ask(command(self.run.id), moved)

    def accept_and_next(self) -> None:
        self.editor.flush()
        row = self.editor.row(self.editor.current)
        if row:
            self._save_review(row.id, True, row.unsure)
            self.go_next()

    def go_next(self) -> None:
        rows = self.editor.rows
        here = next((i for i, r in enumerate(rows) if r.id == self.editor.current), -1)
        for row in rows[here + 1 :] + rows[: max(here, 0)]:
            if row.needs_review:
                self.editor.go_to(row.id)
                return
        self.say("ไม่มีประโยคอื่นที่ต้องตรวจ")

    def _go_to_part(self, item: QListWidgetItem) -> None:
        seq = item.data(Qt.ItemDataRole.UserRole)
        row = next((r for r in self.editor.rows if r.part == seq), None)
        if row:
            self.editor.go_to(row.id)
        else:
            self.say("ช่วงนี้ยังไม่มีข้อความ")

    # Playback

    def _audio_ready(self, path: Path) -> None:
        if not self.player.ready:
            self.player.load(path)
            self._on_current(self.editor.current)

    def _part_end(self, row: Sentence) -> int:
        return self.run.parts[row.part].end_ms

    def _play_sentence(self, sentence: int) -> None:
        row = self.editor.row(sentence)
        if row and self.player.ready:
            self.editor.go_to(sentence)
            self.player.play_from(row.start_ms, self._part_end(row))

    def toggle_play(self) -> None:
        row = self.editor.row(self.editor.current)
        if self.player.playing:
            self.player.pause()
        elif row and self.player.ready:
            inside = row.start_ms <= self.player.position < row.end_ms
            position = self.player.position if inside else row.start_ms
            self.player.play_from(position, self._part_end(row))

    def repeat(self) -> None:
        row = self.editor.row(self.editor.current)
        if row and self.player.ready:
            self.player.play_from(row.start_ms, row.end_ms, row.start_ms)

    def go_back(self) -> None:
        if self.player.ready:
            self.player.seek(self.player.position - 3000)

    def _on_typing(self) -> None:
        if self.pause_box.isChecked() and self.player.playing:
            self.player.pause()

    def _on_current(self, sentence: int) -> None:
        row = self.editor.row(sentence)
        if row and self.player.ready and not self.player.playing:
            self.player.seek(row.start_ms)

    def _on_moved(self, position: int) -> None:
        index = bisect_right(self._starts, position) - 1
        rows = self.editor.rows
        if not 0 <= index < len(rows):
            return
        row = rows[index]
        self.editor.set_playing(row.id)
        inside = max(0, position - row.start_ms) / 1000
        length = (row.end_ms - row.start_ms) / 1000
        self.where.setText(f"{short_time(position)} · {inside:.0f} จาก {length:.0f} วินาที")
        if self.player.playing and not self.editor.hasFocus() and row.id != self.editor.current:
            self.editor.select_only(row.id)

    # Files and closing

    def export_text(self) -> None:
        if self.run is None:
            return
        self.editor.flush()
        left = sum(r.needs_review for r in self.editor.rows)
        if self.run.state != "completed" or left:
            missing = "ยังถอดเสียงไม่ครบ" if self.run.state != "completed" else ""
            checks = f"ยังต้องตรวจอีก {left} ประโยค" if left else ""
            why = " และ".join(filter(None, (missing, checks)))
            answer = QMessageBox.question(self, "ส่งออก", f"{why} ส่งออกเป็นฉบับร่างหรือไม่")
            if answer != QMessageBox.StandardButton.Yes:
                return
        name, _ = QFileDialog.getSaveFileName(
            self, "ส่งออกบทถอดเทป", f"{self.run.title}.txt", "ข้อความ (*.txt)"
        )
        if name:
            self.ask(
                self.core.export(self.run.id, "txt", Path(name)), lambda _: self.say("ส่งออกแล้ว")
            )

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._dropped(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        path = self._dropped(event)
        if path:
            QTimer.singleShot(0, lambda: self.import_file(path))

    @staticmethod
    def _dropped(event) -> Path | None:
        urls = event.mimeData().urls()
        path = Path(urls[0].toLocalFile()) if len(urls) == 1 else None
        return path if path and path.suffix.lower() in SUFFIXES else None

    def closeEvent(self, event) -> None:  # noqa: N802
        self.editor.flush()
        self.player.load(None)
        self.core.close()
        event.accept()
