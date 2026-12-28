"""The main window: it shows Core's state and passes on the user's commands."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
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
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mtsmartminutes.core.contracts import EngineError, Run, Sentence, Speaker
from mtsmartminutes.core.jobs import CoreEngine, RunChanged, SentencesAdded, StageChanged

from .cards import CardList
from .components import Button, DropArea, SmoothBar, Toast, round_corners
from .editor import TranscriptEditor
from .messages import PARTS, STAGES, STATES, UNSURE, error_text, short_time
from .motion import FAST, Motion
from .people import SAMPLE_MS, PeopleDialog, badge, color_of, heard
from .player import SPEEDS, Player
from .theme import (
    SCHEMES,
    THEMES,
    Theme,
    icon,
    logo,
    make_theme,
    palette,
    style_sheet,
    windows_accent,
)
from .waveform import Waveform

FILES = "เสียงหรือวิดีโอ (*.mp3 *.wav *.m4a *.mp4 *.mkv)"
SUFFIXES = {".mp3", ".wav", ".m4a", ".mp4", ".mkv"}


def _restyle(widget: QWidget, name: str) -> None:
    if widget.objectName() != name:
        widget.setObjectName(name)
        for each in (widget, *widget.findChildren(QWidget)):
            each.style().unpolish(each)
            each.style().polish(each)
        widget.updateGeometry()  # bold words are wider
        widget.update()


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
        self._people = QComboBox(accessibleName="จำนวนคนพูด")
        self._people.addItem("ไม่แน่ใจ ให้โปรแกรมนับ", 0)
        for count in range(1, 21):
            self._people.addItem(f"{count} คน", count)
        self._people.addItem("ไม่ต้องแยกผู้พูด", None)
        form.addRow("คนพูดในไฟล์", self._people)
        hint = QLabel("ถ้ารู้จำนวน เลือกให้ตรง จะแยกคนได้แม่นขึ้น", objectName="muted")
        form.addRow("", hint)
        more = QCheckBox("ตั้งค่าเพิ่มเติม")
        form.addRow(more)
        form.addRow("โมเดล", self.profile)
        form.addRow("แบ่งช่วงละ", self.minutes)
        for field in (self.profile, self.minutes):
            form.setRowVisible(field, False)
            more.toggled.connect(lambda on, field=field: form.setRowVisible(field, on))
        more.toggled.connect(lambda _: QTimer.singleShot(0, self.adjustSize))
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

    @property
    def people(self) -> int | None:
        return self._people.currentData()


class MainWindow(QMainWindow):
    def __init__(self, open_core: Callable[[Callable], CoreEngine]) -> None:
        super().__init__()
        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.core = open_core(self.bridge.event.emit)
        self.run: Run | None = None
        self._meeting: int | None = None
        self._epoch = 0  # grows with every edit, so that older answers are not shown
        self._speech_began: tuple[float, float] | None = None
        self._stage = ""
        self._people_dialog: PeopleDialog | None = None
        path = Path(self.core.config.app.data_dir) / "ui.ini"
        self._memory = QSettings(str(path), QSettings.Format.IniFormat)
        remembered = str(self._memory.value("theme", self.core.config.ui.theme))
        self._theme_name = remembered if remembered in THEMES else "system"
        hints = QApplication.styleHints()
        hints.setColorScheme(SCHEMES[self._theme_name])
        hints.colorSchemeChanged.connect(self.look_changed)
        self.theme = Button.theme = self._current_theme()
        self.setWindowTitle("MTSmartMinutes")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._build()
        self._reload_meetings(select_first=True)

    # Layout

    def _build(self) -> None:
        self.toast = Toast(self)
        self.editor = TranscriptEditor(self.theme)
        self.player = Player()
        self._icons: list[tuple[QAbstractButton, str, str]] = []
        self.open = self._button("เปิดไฟล์อื่น", "open", self.open_file, "Ctrl+O", "outline")
        self.begin = self._button("เลือกไฟล์เสียง", "open", self._begin, "", "primary")
        self.work = Button(objectName="work")
        self.work.clicked.connect(self._toggle_work)
        self.undo = self._button(
            "ย้อนกลับ", "undo", lambda: self._history(self.core.undo), "ยกเลิกการแก้ล่าสุด (Ctrl+Z)"
        )
        self.redo = self._button("", "redo", lambda: self._history(self.core.redo), "ทำซ้ำ (Ctrl+Y)")
        self.export = self._button("ส่งออก", "export", self.export_text, "ส่งออกเป็น txt", "outline")
        self.people = self._button("ผู้พูด", "people", self.open_people)
        self.look = self._settings_menu()

        self.title = QPushButton(objectName="title", toolTip="เลือกการประชุมหรือช่วงเวลา")
        self.title.clicked.connect(self._open_list)
        self.more = self._button("", "down", self._open_list, "เลือกการประชุมหรือช่วงเวลา")
        self.stage, self.count = QLabel(), QLabel(objectName="muted")
        self.bar = QProgressBar(textVisible=False)
        self.checked = SmoothBar()
        self.checked.setFixedWidth(180)
        state = QHBoxLayout()
        state.setSpacing(12)
        state.setContentsMargins(4, 0, 0, 0)
        state.addWidget(self.count)
        state.addWidget(self.checked)
        state.addStretch()
        names = QVBoxLayout()
        names.setSpacing(0)
        heading = QHBoxLayout()
        heading.setSpacing(0)
        heading.addWidget(self.title)
        heading.addWidget(self.more)
        heading.addStretch()
        names.addLayout(heading)
        names.addLayout(state)
        top = QWidget(objectName="top")
        row = QHBoxLayout(top)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(8)
        mark = QLabel(pixmap=logo(36))
        row.addWidget(mark)
        row.addLayout(names, 1)
        for widget in (self.people, self.undo, self.redo, self.export, self.look):
            row.addWidget(widget)

        self.meetings, self.parts = CardList("การประชุม"), CardList("ช่วงเวลา")
        self.meetings.currentItemChanged.connect(self._on_meeting)
        self.parts.itemClicked.connect(self._go_to_part)
        self.parts.setSelectionMode(CardList.SelectionMode.NoSelection)
        self.parts_heading = QLabel("ไปที่ช่วงเวลา", objectName="heading")
        self.list = QFrame(self, Qt.WindowType.Popup, objectName="popup")  # opens at the title
        self.list.setFixedWidth(360)
        round_corners(self.list)
        self._list_motion = Motion(self, self._slide_list, FAST)
        column = QVBoxLayout(self.list)
        column.setContentsMargins(8, 4, 8, 10)
        column.setSpacing(2)
        column.addWidget(QLabel("การประชุมทั้งหมด", objectName="heading"))
        column.addWidget(self.meetings)
        column.addWidget(self.parts_heading)
        column.addWidget(self.parts)
        column.addSpacing(8)
        column.addWidget(self.open)
        for each in (self.meetings, self.parts):
            each.itemClicked.connect(self.list.hide)

        self.notice = QLabel(wordWrap=True)
        self.job = QWidget(objectName="job")  # what happens to this recording, and one button
        job = QHBoxLayout(self.job)
        job.setContentsMargins(16, 8, 16, 8)
        job.setSpacing(16)
        job.addWidget(self.notice, 1)
        job.addWidget(self.stage)
        job.addWidget(self.bar, 1)
        job.addWidget(self.work)
        self.hint = QWidget(objectName="job")  # the step after transcribing: names
        self.hint_text = QLabel()
        later = self._button("ไว้ทีหลัง", "", self._hide_hint)
        name = self._button("ฟังเสียงและตั้งชื่อ", "people", self.open_people, "", "outline")
        hint = QHBoxLayout(self.hint)
        hint.setContentsMargins(16, 8, 16, 8)
        hint.addWidget(self.hint_text, 1)
        hint.addWidget(later)
        hint.addWidget(name)
        self.back = self._button("", "back", self.go_back, "ย้อน 3 วินาที (F7)")
        self.play = self._button("", "play", self.toggle_play, "เล่นหรือหยุด (F8)", "play")
        self.play.setFixedSize(40, 40)
        self.wave = Waveform()
        self.wave.theme = self.theme
        self.wave.clicked.connect(self._play_at)
        self.speed = Button("1×", objectName="outline", toolTip="ความเร็วเสียง")
        self.speed.setAccessibleName("ความเร็วเสียง")
        self.speed.setFixedWidth(64)
        self.speed.clicked.connect(self._choose_speed)
        above, below = QWidget(), QWidget()
        both = QVBoxLayout(above)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(8)
        line, who = QHBoxLayout(), QHBoxLayout()
        both.addLayout(line)
        both.addLayout(who)
        line.setSpacing(12)
        line.addWidget(self.play)
        line.addWidget(self.back)
        line.addWidget(self.wave, 1)
        line.addWidget(self.speed)
        self.where = QLabel(objectName="muted")
        self.speaker = Button(objectName="outline", toolTip="เปลี่ยนผู้พูดของประโยคนี้")
        self.speaker.clicked.connect(self._choose_speaker)
        who.addWidget(self.speaker)
        who.addWidget(self.where)
        who.addStretch()
        self.unsure = self._button(
            UNSURE, "next", self.skip, "ทำเครื่องหมายไว้ แล้วไปประโยคถัดไป", "outline"
        )
        self.done = self._button(
            "ถูกต้อง", "check", self.accept_and_next, "ไปประโยคถัดไป", "primary", "Enter"
        )
        line = QHBoxLayout(below)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addStretch()
        line.addWidget(self.unsure)
        line.addWidget(self.done)
        for widget in (*above.findChildren(QWidget), *below.findChildren(QWidget)):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the cursor stays in the text
        self.editor.set_tools(above, below)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._welcome())
        self.pages.addWidget(self.editor)
        centre = QWidget()
        page = QVBoxLayout(centre)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addWidget(self.job)
        page.addWidget(self.hint)
        page.addWidget(self.pages, 1)
        whole = QWidget()
        rows = QVBoxLayout(whole)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(top)
        rows.addWidget(centre, 1)
        self.setCentralWidget(whole)

        for key, use in (
            ("F7", self.go_back),
            ("F8", self.toggle_play),
            ("F9", self.repeat),
            ("Ctrl+O", self.open_file),
        ):
            QShortcut(QKeySequence(key), self, activated=use)
        for number in range(1, 10):
            QShortcut(
                QKeySequence(f"Alt+{number}"),
                self,
                activated=lambda place=number - 1: self._speaker_at(place),
            )
        editor = self.editor
        editor.edited.connect(self._save_text)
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

    def _button(self, text: str, icon_name: str, use: Callable, tip="", kind="", key="") -> Button:
        button = Button(text, key, toolTip=tip, objectName=kind, accessibleName=text or tip)
        button.clicked.connect(lambda: use())
        self._icons.append(
            (button, icon_name, "on_accent" if kind in ("primary", "play") else "text")
        )
        return button

    def _welcome(self) -> QWidget:
        page, self.drop = QWidget(), DropArea()
        QVBoxLayout(page).addWidget(self.drop, alignment=Qt.AlignmentFlag.AlignCenter)
        column = QVBoxLayout(self.drop)
        column.setSpacing(8)
        column.addStretch()
        self.welcome_icon = QLabel(pixmap=logo(72), alignment=Qt.AlignmentFlag.AlignCenter)
        self.welcome_title = QLabel(objectName="welcome", alignment=Qt.AlignmentFlag.AlignCenter)
        self.welcome_text = QLabel(objectName="muted", alignment=Qt.AlignmentFlag.AlignCenter)
        for label in (self.welcome_icon, self.welcome_title, self.welcome_text):
            column.addWidget(label)
        self.kinds = QWidget()
        chips = QHBoxLayout(self.kinds)
        chips.setContentsMargins(0, 0, 0, 0)
        for suffix in ("mp3", "wav", "m4a", "mp4", "mkv"):
            chips.addWidget(QLabel(suffix, objectName="chip"))
        column.addSpacing(8)
        column.addWidget(self.begin, alignment=Qt.AlignmentFlag.AlignCenter)
        column.addSpacing(8)
        column.addWidget(self.kinds, alignment=Qt.AlignmentFlag.AlignCenter)
        column.addStretch()
        return page

    def _settings_menu(self) -> QToolButton:
        button = QToolButton(toolTip="ตั้งค่า", accessibleName="ตั้งค่า")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setIconSize(QSize(18, 18))
        menu, group = QMenu(button), QActionGroup(self)
        round_corners(menu)
        menu.addSection("หน้าจอ")
        for name, label in THEMES.items():
            choice = menu.addAction(label)
            choice.setCheckable(True)
            choice.setChecked(name == self._theme_name)
            choice.triggered.connect(lambda _=False, name=name: self.choose_theme(name))
            group.addAction(choice)
        menu.addSection("เสียง")
        self.pause_box = menu.addAction("หยุดเสียงเมื่อพิมพ์")
        self.pause_box.setCheckable(True)
        self.pause_box.setChecked(self.core.config.ui.pause_on_typing)
        button.setMenu(menu)
        self._icons.append((button, "settings", "text"))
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
        theme = self.theme = Button.theme = self._current_theme()
        for part in (self.toast, self.checked, self.drop):
            part.theme = theme
            part.update()
        QApplication.setPalette(palette(theme))
        self.setStyleSheet(style_sheet(theme))
        for button, name, color in self._icons:
            if name:
                button.setIcon(icon(name, getattr(theme, color), theme.muted))
        self.editor.set_theme(theme)
        self.wave.theme = theme
        self.wave.update()
        for cards in (self.meetings, self.parts):
            cards.theme = theme
            cards.viewport().update()
        self._on_playing(self.player.playing)
        self._show_run()

    def _on_playing(self, on: bool) -> None:
        self.play.setIcon(icon("pause" if on else "play", self.theme.on_accent, self.theme.muted))
        if self._people_dialog and not on:
            self._people_dialog.show_playing(False)

    def _open_list(self) -> None:
        self.list.adjustSize()
        self._list_motion.go(0.0, 1.0)
        self.list.show()

    def _slide_list(self, share: float) -> None:
        place = self.title.mapToGlobal(self.title.rect().bottomLeft())
        self.list.move(place.x(), place.y() + 4 - round(10 * (1 - share)))
        self.list.setWindowOpacity(max(share, 0.01))

    def _choose_speed(self) -> None:
        menu = QMenu(self)
        round_corners(menu)
        for speed in sorted(SPEEDS):
            choice = menu.addAction(f"{speed:g}×")
            choice.setCheckable(True)
            choice.setChecked(choice.text() == self.speed.text())
            choice.triggered.connect(lambda _=False, speed=speed: self.set_speed(speed))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.speed.mapToGlobal(self.speed.rect().bottomLeft()))

    def set_speed(self, speed: float) -> None:
        self.player.set_speed(speed)
        self.speed.setText(f"{speed:g}×")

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
        self.toast.say(text)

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
            case StageChanged(_, stage, share):
                self.stage.setText(STAGES[stage])
                if share is not None:
                    self.stage.setText(f"{STAGES[stage]} {share:.0%}")
                    self.bar.setRange(0, 1000)
                    self.bar.setValue(round(1000 * share))
                if stage != self._stage:
                    self._stage = stage
                    self._show_notice()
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
                self.toast.clear()
                self._start(meeting, found.title)
            else:
                self.say("ไฟล์นี้เคยนำเข้าแล้ว จึงเปิดงานเดิมให้")

        self.ask(self.core.meetings(), show)

    def _start(self, meeting: int, title: str) -> None:
        dialog = StartDialog(self, title, self.core)
        if dialog.exec():
            self.start_run(
                meeting, dialog.profile.currentText(), dialog.minutes.value(), dialog.people
            )

    def start_run(
        self, meeting: int, profile: str, minutes: int, people: int | None = None
    ) -> None:
        def started(_run: int) -> None:
            self._meeting = None  # show the new run even if the meeting is already selected
            self._reload_meetings(select=meeting)

        self.ask(self.core.start_run(meeting, profile, minutes, people), started)

    def _reload_meetings(self, select: int | None = None, select_first: bool = False) -> None:
        def show(meetings) -> None:
            first = None
            if select_first and meetings:
                last = str(self._memory.value("meeting"))
                first = next((m.id for m in meetings if str(m.id) == last), meetings[0].id)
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
        self.meetings.fit(5)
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
        self._memory.setValue("meeting", str(meeting.id))
        self._epoch += 1
        self.player.load(None)
        self.wave.set_audio(None)
        self.stage.clear()
        self._stage = ""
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
            if own and part.state == "done":
                state = f"ตรวจแล้ว {sum(not r.needs_review for r in own)} จาก {len(own)}"
            span = f"{short_time(part.start_ms)} – {short_time(part.end_ms)}"
            tone = {"failed": "bad", "running": "accent"}.get(part.state, "muted")
            running = part.progress if 0 < part.progress < 1 else None
            self.parts.add(span, state, part.seq, tone, running)
        self.parts.verticalScrollBar().setValue(scroll)
        self.parts.fit(6)
        item = self.meetings.currentItem()
        self.title.setText(item.text() if item else "MTSmartMinutes")
        self.pages.setCurrentIndex(1 if rows else 0)
        busy = bool(run) and run.state in ("queued", "running")
        self.title.setEnabled(self.meetings.count() > 0)
        self.more.setVisible(self.meetings.count() > 0)
        several = bool(run) and len(run.parts) > 1
        self.parts_heading.setVisible(several)
        self.parts.setVisible(several)
        self.bar.setRange(0, 1000 if run and run.parts else 0)
        self.bar.setValue(round(1000 * run.progress) if run else 0)
        if busy and self._speech_began and run.progress > self._speech_began[1]:
            began, before = self._speech_began
            left = (time.monotonic() - began) * (1 - run.progress) / (run.progress - before)
            self.stage.setText(f"กำลังถอดเสียง เหลืออีกราว {max(1, round(left / 60))} นาที")
        finished = bool(run) and run.state == "completed"
        self.work.setText("หยุดถอดเสียง" if busy else "ถอดเสียงต่อ")
        self.work.setIcon(
            icon(
                "stop" if busy else "start",
                self.theme.text if busy else self.theme.on_accent,
                self.theme.muted,
            )
        )
        self.work.setEnabled(bool(run) and not finished)
        self.job.setVisible(bool(run) and not finished)
        for widget in (self.stage, self.bar):
            widget.setVisible(busy)
        self.notice.setVisible(not busy)
        _restyle(self.job, "job" if busy else "warning")
        _restyle(self.work, "outline" if busy else "primary")

        untouched = sum(not r.reviewed and not r.unsure for r in rows)
        unsure = sum(r.unsure for r in rows)
        ready = bool(rows) and finished and not untouched
        for widget in (self.undo, self.redo, self.export, self.count, self.checked):
            widget.setVisible(bool(rows))
        checked = f"ตรวจแล้ว {len(rows) - untouched} จาก {len(rows)}"
        if ready:
            checked = "ตรวจครบแล้ว ส่งออกได้เลย"
        self.count.setText(checked + (f" · {UNSURE} {unsure}" if unsure else ""))
        self.checked.complete = ready
        self.checked.update()
        self.checked.set_progress(len(rows) - untouched, max(len(rows), 1))
        # One filled button at a time: the next thing to do.
        _restyle(self.export, "primary" if ready else "outline")
        color = self.theme.on_accent if ready else self.theme.text
        self.export.setIcon(icon("export", color, self.theme.muted))
        _restyle(self.done, "outline" if ready else "primary")
        color = self.theme.text if ready else self.theme.on_accent
        self.done.setIcon(icon("check", color, self.theme.muted))
        self._show_people(finished, busy)
        self._show_current()
        self._show_notice()

    def _show_people(self, finished: bool, busy: bool) -> None:
        run, rows = self.run, self.editor.rows
        speakers = run.speakers if run else ()
        people = heard(speakers, rows)
        self.editor.set_people({s.id: (s.title, color_of(s, self.theme)) for s in speakers})
        self.people.setVisible(bool(rows) and (bool(people) or not busy))
        self.people.setText(f"ผู้พูด {len(people)} คน" if people else "แยกผู้พูด")
        tip = "ฟังเสียงและตั้งชื่อ" if people else "ถอดเสียงใหม่โดยแยกว่าใครพูด"
        self.people.setToolTip(tip)
        self.people.updateGeometry()
        unnamed = bool(people) and not any(s.name for s, _ in people)
        later = bool(run) and self._memory.value("no_names_for") == str(run.id)
        self.hint_text.setText(f"พบผู้พูด {len(people)} คน ฟังเสียงแล้วบอกว่าใครเป็นใคร")
        self.hint.setVisible(finished and unnamed and not later)
        if self._people_dialog and run:
            self._people_dialog.refresh(speakers, rows, busy)

    def _show_notice(self) -> None:
        run = self.run
        text = "ไฟล์นี้ยังถอดเสียงไม่ครบ ทำต่อจากจุดที่ค้างได้"
        if run and run.state in ("failed", "incomplete") and run.error_code:
            text = error_text(run.error_code)
        elif run and run.state == "incomplete":
            text = "มีบางช่วงที่ถอดไม่สำเร็จ ลองใหม่เฉพาะส่วนที่ขาดได้"
        self.notice.setText(text)
        title, more, button = "ยังไม่มีข้อความ", "", ""
        if self._meeting is None:
            title, more = "ลากไฟล์เสียงประชุมมาวางที่นี่", "เสียงไม่ออกจากเครื่องนี้"
            button = "เลือกไฟล์เสียง"
        elif run is None:
            title, more = "ยังไม่ได้ถอดเสียงไฟล์นี้", "เสียงไม่ออกจากเครื่องนี้"
            button = "เริ่มถอดเสียง"
        elif run.state in ("queued", "running") and self._stage == "speakers":
            title = STAGES["speakers"]
            more = "ฟังทั้งไฟล์ก่อนหนึ่งรอบ แล้วข้อความจะทยอยขึ้นที่นี่"
        elif run.state in ("queued", "running"):
            title, more = "กำลังถอดเสียง", "ข้อความแรกจะขึ้นที่นี่ในอีกสักครู่ แล้วเริ่มตรวจได้ทันที"
        self.drop.framed = self._meeting is None
        self.kinds.setVisible(self._meeting is None)
        self.drop.update()
        self.welcome_title.setText(title)
        self.welcome_text.setText(more)
        self.begin.setText(button)
        self.begin.setVisible(bool(button))

    def _begin(self) -> None:
        if self._meeting is None:
            self.open_file()
        else:
            self._toggle_work()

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
        # Shown at once: a quick next click must not come back to this sentence.
        self.editor.mark(replace(self.editor.row(sentence), reviewed=reviewed, unsure=unsure))
        self._show_run()
        future = self.core.set_review(sentence, reviewed, unsure)
        self.ask(future, lambda _: self._reload_sentences(), self._reload_sentences)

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

    # Speakers

    def open_people(self) -> None:
        if self.run is None or not self.editor.rows:
            return
        if not self.run.speakers:
            self._separate()
            return
        self.editor.flush()
        self.player.pause()
        dialog = PeopleDialog(
            self, self.theme, self._play_sample, self.player.pause, self._name_speaker, self._join
        )
        self._people_dialog = dialog
        self._show_run()
        dialog.exec()
        self._people_dialog = None
        self.player.pause()
        self._on_current(self.editor.current)

    def _separate(self) -> None:
        """Sentences follow the speakers, so the recording is transcribed again."""
        checked = sum(r.reviewed or r.unsure for r in self.editor.rows)
        if checked:
            question = (
                f"ต้องถอดเสียงใหม่ทั้งไฟล์ {checked} ประโยคที่ตรวจไว้จะไม่ย้ายมา "
                "และจะเปิดดูจากหน้านี้ไม่ได้อีก ทำต่อหรือไม่"
            )
            answer = QMessageBox.question(self, "แยกผู้พูด", question)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._start(self.run.meeting_id, self.run.title)

    def _hide_hint(self) -> None:
        self._memory.setValue("no_names_for", str(self.run.id))
        self.hint.hide()

    def _play_sample(self, row: Sentence) -> None:
        if self.player.ready:
            self.player.play_from(row.start_ms, min(row.end_ms, row.start_ms + SAMPLE_MS))

    def _name_speaker(self, speaker: int, name: str) -> None:
        self.ask(self.core.name_speaker(speaker, name), lambda _: self._reload_run())

    def _join(self, speaker: int, other: int) -> None:
        self._epoch += 1
        self.ask(self.core.join_speakers(speaker, other), lambda _: self._reload_sentences())

    def _reload_run(self) -> None:
        if self.run:
            self.ask(self.core.run(self.run.id), self._update_run)

    def _present(self) -> list[Speaker]:
        speakers = self.run.speakers if self.run else ()
        return [speaker for speaker, _ in heard(speakers, self.editor.rows)]

    def _choose_speaker(self) -> None:
        row = self.editor.row(self.editor.current)
        if row is None:
            return
        menu, group = QMenu(self), QActionGroup(self)
        round_corners(menu)
        for number, speaker in enumerate(self._present(), 1):
            keys = f"\tAlt+{number}" if number < 10 else ""
            choice = menu.addAction(badge(speaker, self.theme, 18), speaker.title + keys)
            choice.triggered.connect(lambda _=False, s=speaker.id: self.set_speaker(s))
            group.addAction(choice)
        menu.addSeparator()
        menu.addAction("คนอื่นที่ไม่อยู่ในรายการ").triggered.connect(self._new_speaker)
        menu.addAction("ฟังเสียงและตั้งชื่อ").triggered.connect(self.open_people)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.speaker.mapToGlobal(self.speaker.rect().bottomLeft()))

    def _speaker_at(self, place: int) -> None:
        people = self._present()
        if place < len(people):
            self.set_speaker(people[place].id)

    def set_speaker(self, speaker: int) -> None:
        self.editor.flush()
        row = self.editor.row(self.editor.current)
        if row is None:
            return
        self._epoch += 1
        self.editor.mark(replace(row, speaker_id=speaker, speaker_unsure=False))
        self._show_run()
        future = self.core.set_speaker(row.id, speaker)
        self.ask(future, lambda _: self._reload_sentences(), self._reload_sentences)

    def _new_speaker(self) -> None:
        self.editor.flush()
        self._epoch += 1

        def added(_speaker: int) -> None:
            self._reload_run()
            self._reload_sentences()

        self.ask(self.core.add_speaker(self.editor.current), added)

    def accept_and_next(self) -> None:
        self._mark_and_next(reviewed=True, unsure=False)

    def skip(self) -> None:
        self._mark_and_next(reviewed=False, unsure=True)

    def _mark_and_next(self, reviewed: bool, unsure: bool) -> None:
        self.editor.flush()
        row = self.editor.row(self.editor.current)
        if row and reviewed and not (self.editor.shown_text() + row.raw_text).strip():
            self.say(f'พิมพ์ข้อความก่อน หรือกด "{UNSURE}"')
        elif row:
            self._save_review(row.id, reviewed, unsure)
            if self.go_next(again=reviewed):
                self.repeat()  # the next sentence is heard at once

    def go_next(self, again: bool = True) -> bool:
        """To the next unmarked sentence, else an unsure one (`again`: also from the top)."""
        rows = self.editor.rows
        here = next((i for i, r in enumerate(rows) if r.id == self.editor.current), -1)
        after, before = rows[here + 1 :], rows[: max(here, 0)]
        waiting = [r for r in after + before if not r.reviewed and not r.unsure]
        waiting += [r for r in after + (before if again else []) if r.unsure]
        if waiting:
            self.editor.go_to(waiting[0].id)
            return True
        self.player.pause()
        self.say("ครบทุกประโยคแล้ว")
        return False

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
            self.wave.set_audio(path)
            self._on_current(self.editor.current)

    def _play_sentence(self, sentence: int) -> None:
        row = self.editor.row(sentence)
        if row and self.player.ready:
            self.editor.go_to(sentence)
            self.repeat()

    def toggle_play(self) -> None:
        row = self.editor.row(self.editor.current)
        if self.player.playing:
            self.player.pause()
        elif row and self.player.ready:
            inside = row.start_ms <= self.player.position < row.end_ms
            self._play_at(self.player.position if inside else row.start_ms)

    def _play_at(self, position: int) -> None:
        row = self.editor.row(self.editor.current)
        if row and self.player.ready:
            self.player.play_from(position, row.end_ms, row.start_ms)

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
        self._show_current()
        if row and self.player.ready:
            if self.player.playing:
                self.player.pause()
            self.player.seek(row.start_ms)

    def _show_current(self) -> None:
        row = self.editor.row(self.editor.current)
        if row is None or self.run is None:
            return
        self.wave.set_span(row.start_ms, row.end_ms)
        about = "~" if row.start_estimated else ""
        person = next((s for s in self.run.speakers if s.id == row.speaker_id), None)
        self.speaker.setVisible(person is not None)
        if person:
            self.speaker.setText(person.title + (" ?" if row.speaker_unsure else ""))
            self.speaker.setIcon(badge(person, self.theme, 18))
            self.speaker.setToolTip(
                "โปรแกรมไม่แน่ใจว่าเป็นคนนี้ กดเพื่อเลือก" if row.speaker_unsure else "เปลี่ยนผู้พูดของประโยคนี้"
            )
            self.speaker.updateGeometry()
        state = UNSURE if row.unsure else "ตรวจแล้ว" if row.reviewed else "แก้ข้อความได้เลย"
        if person and row.speaker_unsure and not row.reviewed:
            state = "ไม่แน่ใจว่าใครพูด กดที่ชื่อเพื่อเลือก"
        self.where.setText(f"{about}{short_time(row.start_ms)}  ·  {state}")

    def _on_moved(self, position: int) -> None:
        self.wave.set_position(position)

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
            self.drop.invite(True)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.drop.invite(False)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.toast.place()

    def dropEvent(self, event) -> None:  # noqa: N802
        self.drop.invite(False)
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
