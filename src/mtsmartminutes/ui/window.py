"""The main window: it shows Core's state and passes on the user's commands."""

from __future__ import annotations

import time
from bisect import bisect_right
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mtsmartminutes.core.contracts import EngineError, Run, Sentence
from mtsmartminutes.core.jobs import CoreEngine, RunChanged, SentencesAdded, StageChanged

from .cards import CardList
from .editor import TranscriptEditor
from .messages import PARTS, STAGES, STATES, error_text, short_time
from .player import SPEEDS, Player
from .theme import SCHEMES, THEMES, Theme, icon, make_theme, palette, style_sheet, windows_accent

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
        form.setContentsMargins(24, 20, 24, 20)
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(12)
        form.addRow("ไฟล์", QLabel(name))
        form.addRow("โมเดล", self.profile)
        form.addRow("แบ่งช่วงละ", self.minutes)
        note = QLabel("เสียงไม่ออกจากเครื่องนี้ ระหว่างถอดยังตรวจแก้ส่วนที่เสร็จแล้วได้")
        note.setObjectName("muted")
        form.addRow(note)
        buttons = QDialogButtonBox()
        ok = QDialogButtonBox.ButtonRole.AcceptRole
        start = buttons.addButton("เริ่มถอดเสียง", ok)
        start.setObjectName("primary")
        start.setDefault(True)
        start.clicked.connect(self.accept)
        cancel = QDialogButtonBox.ButtonRole.RejectRole
        stop = buttons.addButton("ยกเลิก", cancel)
        stop.setObjectName("outline")
        stop.clicked.connect(self.reject)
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
        path = Path(self.core.config.app.data_dir) / "ui.ini"
        self._memory = QSettings(str(path), QSettings.Format.IniFormat)
        remembered = str(self._memory.value("theme", self.core.config.ui.theme))
        self._theme_name = remembered if remembered in THEMES else "system"
        hints = QApplication.styleHints()
        hints.setColorScheme(SCHEMES[self._theme_name])
        hints.colorSchemeChanged.connect(self.look_changed)
        self.theme = self._current_theme()
        self.setWindowTitle("MTSmartMinutes")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._build()
        self._reload_meetings(select_first=True)

    # Layout

    def _build(self) -> None:
        self.editor = TranscriptEditor(self.theme)
        self.player = Player()
        self._icons: list[tuple[QAbstractButton, str, str]] = []
        self.open = self._button("เปิดไฟล์เสียง", "open", self.open_file, "Ctrl+O", "primary")
        self.work = self._button("เริ่มถอดเสียง", "start", self._toggle_work, "", "outline")
        self.undo = self._button(
            "", "undo", lambda: self._history(self.core.undo), "ย้อนกลับ (Ctrl+Z)"
        )
        self.redo = self._button("", "redo", lambda: self._history(self.core.redo), "ทำซ้ำ (Ctrl+Y)")
        self.next = self._button("ไปจุดที่ต้องตรวจ", "next", self.go_next)
        self.export = self._button("ส่งออก", "export", self.export_text, "ส่งออกเป็น txt")
        self.look = self._theme_menu()

        self.title, self.stage, self.count = QLabel(), QLabel(), QLabel()
        self.title.setObjectName("title")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.stage.setObjectName("muted")
        self.bar = QProgressBar(textVisible=False)
        self.bar.setFixedWidth(180)
        state = QHBoxLayout()
        state.setSpacing(12)
        state.addWidget(self.stage)
        state.addWidget(self.bar)
        state.addStretch()
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(self.title)
        names.addLayout(state)
        top = QWidget(objectName="top")
        row = QHBoxLayout(top)
        row.setContentsMargins(16, 10, 16, 10)
        row.addWidget(self.open)
        row.addWidget(self.work)
        row.addSpacing(12)
        row.addLayout(names, 1)
        for widget in (self.undo, self.redo, self.next, self.export, self.look):
            row.addWidget(widget)

        self.meetings, self.parts = CardList("การประชุม"), CardList("ช่วงงาน")
        self.meetings.currentItemChanged.connect(self._on_meeting)
        self.parts.itemClicked.connect(self._go_to_part)
        self.parts.setSelectionMode(CardList.SelectionMode.NoSelection)
        side = QWidget(objectName="side")
        column = QVBoxLayout(side)
        column.setContentsMargins(8, 4, 8, 8)
        column.setSpacing(2)
        for heading, widget, share in (("การประชุม", self.meetings, 2), ("ช่วงงาน", self.parts, 3)):
            column.addWidget(QLabel(heading, objectName="heading"))
            column.addWidget(widget, share)

        self.notice = QLabel(objectName="notice", wordWrap=True)
        controls = QWidget(objectName="controls")
        line = QHBoxLayout(controls)
        line.setContentsMargins(16, 8, 16, 8)
        self.back = self._button("3 วิ", "back", self.go_back, "ย้อน 3 วินาที (F7)")
        self.play = self._button("", "play", self.toggle_play, "เล่นหรือหยุด (F8)", "play")
        self.play.setFixedSize(40, 40)
        self.repeat_button = self._button("ฟังซ้ำ", "repeat", self.repeat, "ฟังประโยคนี้ซ้ำ (F9)")
        self.where = QLabel("00:00")
        self.slider = QSlider(Qt.Orientation.Horizontal, accessibleName="ตำแหน่งเสียง")
        self.slider.sliderMoved.connect(self.player.seek)
        self.total = QLabel("00:00", objectName="muted")
        speed = QComboBox(accessibleName="ความเร็วเสียง")
        speed.addItems([f"{s:g}×" for s in SPEEDS])
        speed.currentIndexChanged.connect(lambda i: self.player.set_speed(SPEEDS[i]))
        self.pause_box = QCheckBox("หยุดเสียงเมื่อพิมพ์")
        self.pause_box.setChecked(self.core.config.ui.pause_on_typing)
        for widget in (self.back, self.play, self.repeat_button, self.where):
            line.addWidget(widget)
        line.addWidget(self.slider, 1)
        for widget in (self.total, speed, self.pause_box):
            line.addWidget(widget)
        for widget in controls.findChildren(QWidget):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the cursor stays in the text
        self.play_controls = (self.play, self.back, self.repeat_button, self.slider)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._welcome())
        self.pages.addWidget(self.editor)
        centre = QWidget()
        page = QVBoxLayout(centre)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addWidget(self.notice)
        page.addWidget(self.pages, 1)
        page.addWidget(controls)
        split = QSplitter(handleWidth=1, childrenCollapsible=False)
        split.addWidget(side)
        split.addWidget(centre)
        split.setStretchFactor(1, 1)
        split.setSizes([280, 1080])
        whole = QWidget()
        rows = QVBoxLayout(whole)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(top)
        rows.addWidget(split, 1)
        self.setCentralWidget(whole)
        self.statusBar().addPermanentWidget(self.count)
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().setContentsMargins(10, 0, 10, 0)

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
        editor.undo_wanted.connect(self.undo.click)
        editor.redo_wanted.connect(self.redo.click)
        editor.next_wanted.connect(self.accept_and_next)
        editor.split_wanted.connect(self._split)
        editor.merge_wanted.connect(self._merge)
        editor.refused.connect(self.say)
        self.player.moved.connect(self._on_moved)
        self.player.state_changed.connect(self._on_playing)
        self.look_changed()
        self._show_run()

    def _button(self, text: str, icon_name: str, use: Callable, tip="", kind="") -> QPushButton:
        button = QPushButton(
            f" {text}" if text else "", toolTip=tip, objectName=kind, accessibleName=text or tip
        )
        button.clicked.connect(lambda: use())
        button.setIconSize(QSize(18, 18))
        self._icons.append(
            (button, icon_name, "on_accent" if kind in ("primary", "play") else "text")
        )
        return button

    def _welcome(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.addStretch()
        self.welcome_icon = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.welcome_title = QLabel(objectName="title", alignment=Qt.AlignmentFlag.AlignCenter)
        self.welcome_text = QLabel(objectName="muted", alignment=Qt.AlignmentFlag.AlignCenter)
        for label in (self.welcome_icon, self.welcome_title, self.welcome_text):
            column.addWidget(label)
        column.addStretch()
        return page

    def _theme_menu(self) -> QToolButton:
        button = QToolButton(toolTip="ธีมหน้าจอ", accessibleName="ธีมหน้าจอ")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setIconSize(QSize(18, 18))
        menu, group = QMenu(button), QActionGroup(self)
        for name, label in THEMES.items():
            choice = menu.addAction(label)
            choice.setCheckable(True)
            choice.setChecked(name == self._theme_name)
            choice.triggered.connect(lambda _=False, name=name: self.choose_theme(name))
            group.addAction(choice)
        button.setMenu(menu)
        self._icons.append((button, "theme", "text"))
        return button

    # Appearance

    def choose_theme(self, name: str) -> None:
        """Remembered for this computer, on top of the default in the settings."""
        self._theme_name = name
        self._memory.setValue("theme", name)
        QApplication.styleHints().setColorScheme(SCHEMES[name])
        self.look_changed()

    def _current_theme(self) -> Theme:
        dark = self._theme_name == "dark"
        if self._theme_name == "system":
            dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        return make_theme(dark, windows_accent())

    def look_changed(self, *_) -> None:
        theme = self.theme = self._current_theme()
        QApplication.setPalette(palette(theme))
        self.setStyleSheet(style_sheet(theme))
        for button, name, color in self._icons:
            button.setIcon(icon(name, getattr(theme, color), theme.muted))
        self.welcome_icon.setPixmap(icon("audio", theme.accent, theme.muted, 56).pixmap(56, 56))
        self.editor.set_theme(theme)
        for cards in (self.meetings, self.parts):
            cards.theme = theme
            cards.viewport().update()
        self._on_playing(self.player.playing)

    def _on_playing(self, on: bool) -> None:
        self.play.setIcon(icon("pause" if on else "play", self.theme.on_accent, self.theme.muted))

    # Talking to Core

    def ask(self, future: Future, use: Callable = lambda value: None, failed=None) -> None:
        def on_done(finished: Future) -> None:
            error = finished.exception()
            if error is None:
                use(finished.result())
            else:
                if failed:
                    failed()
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
                self.statusBar().clearMessage()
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
            tone = {"completed": "good", "failed": "bad", "running": "accent"}
            item = self.meetings.add(
                meeting.title, STATES[meeting.state], meeting, tone.get(meeting.state, "muted")
            )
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
        self.editor.locked = False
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
        scroll = self.parts.verticalScrollBar().value()
        self.parts.clear()
        for part in run.parts if run else ():
            state = PARTS[part.state]
            if 0 < part.progress < 1:
                state += f" {part.progress:.0%}"
            own = [r for r in rows if r.part == part.seq]
            if own:
                state += f" · ตรวจแล้ว {sum(not r.needs_review for r in own)}/{len(own)}"
            span = f"{short_time(part.start_ms)} – {short_time(part.end_ms)}"
            tone = {"failed": "bad", "running": "accent"}.get(part.state, "muted")
            running = part.progress if 0 < part.progress < 1 else None
            self.parts.add(span, state, part.seq, tone, running)
        self.parts.verticalScrollBar().setValue(scroll)
        item = self.meetings.currentItem()
        self.title.setText(item.text() if item else "MTSmartMinutes")
        length = run.parts[-1].end_ms if run and run.parts else 0
        self.slider.setMaximum(length)
        self.total.setText(short_time(length))
        self.pages.setCurrentIndex(1 if rows else 0)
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
        self.work.setText(" " + labels.get(run.state if run else None, "ทำต่อ"))
        working = bool(run) and run.state in ("queued", "running")
        name = "stop" if working else "start"
        self.work.setIcon(icon(name, self.theme.text, self.theme.muted))
        self.work.setVisible(self._meeting is not None and not (run and run.state == "completed"))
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
        title, more = "กำลังเตรียมข้อความ", "ประโยคแรกจะแสดงที่นี่เมื่อถอดเสียงเสร็จหนึ่งช่วงสั้น"
        if self._meeting is None:
            title, more = "ลากไฟล์ประชุมมาวางที่นี่", 'หรือกด "เปิดไฟล์เสียง" ด้านบน · mp3 wav m4a mp4 mkv'
        elif run is None:
            title, more = "ยังไม่ได้ถอดเสียงไฟล์นี้", 'กด "เริ่มถอดเสียง" ด้านบน'
        elif run.state in ("failed", "incomplete") and run.error_code:
            text = error_text(run.error_code)
        elif run.state == "incomplete":
            text = 'มีช่วงที่ถอดไม่สำเร็จ กด "ทำต่อ" เพื่อถอดเฉพาะส่วนที่ขาด'
        elif run.state in ("cancelled", "interrupted"):
            text = 'งานนี้ยังถอดไม่ครบ กด "ทำต่อ" เพื่อถอดจากจุดที่ค้าง'
        if run and run.state not in ("queued", "running"):
            title, more = "ยังไม่มีข้อความ", ""
        self.welcome_title.setText(title)
        self.welcome_text.setText(more)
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

        def failed() -> None:
            self.editor.locked = False

        self.ask(self.core.sentences(run), show, failed)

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

        def moved(sentence: int | None) -> None:
            if sentence is None:
                self.say("ไม่มีรายการแล้ว")
            self._restructured(sentence)

        self._restructure(command(self.run.id), moved)

    def _split(self, sentence: int, head: str, tail: str) -> None:
        self._restructure(self.core.split(sentence, head, tail), self._restructured)

    def _merge(self, first: int, second: int, joint: int) -> None:
        future = self.core.merge(first, second)
        self._restructure(future, lambda _: self._restructured(first, joint))

    def _restructure(self, future: Future, use: Callable) -> None:
        """Hold the keyboard until the new sentences are shown, so no typing is misplaced."""
        self._epoch += 1
        self.editor.locked = True
        self.ask(future, use, lambda: self._restructured(None))

    def _restructured(self, sentence: int | None, position: int = 0) -> None:
        def shown() -> None:
            self.editor.locked = False
            if sentence is not None:
                self.editor.go_to(sentence, position)

        self._reload_sentences(shown)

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
        self.where.setText(short_time(position))
        self.where.setToolTip(f"วินาทีที่ {inside:.0f} จาก {length:.0f} ของประโยค")
        if not self.slider.isSliderDown():
            self.slider.setValue(position)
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
