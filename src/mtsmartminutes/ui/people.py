"""Who is who: hear each voice, give it a name, and join voices that are one person."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from mtsmartminutes.core.contracts import Sentence, Speaker

from .components import Button, round_corners
from .theme import FONT, Theme, icon

SAMPLE_MS = 5000


def color_of(speaker: Speaker, theme: Theme) -> str:
    return theme.people[speaker.seq % len(theme.people)]


def badge(speaker: Speaker, theme: Theme, size: int) -> QIcon:
    """A round sign with the letter of the speaker."""
    pixmap = QPixmap(QSize(size, size) * 3)
    pixmap.setDevicePixelRatio(3)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_of(speaker, theme)))
    box = QRectF(0, 0, size, size)
    painter.drawEllipse(box)
    font = QFont(FONT)
    font.setPixelSize(round(size * 0.55))
    font.setWeight(QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QColor(theme.page))
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, speaker.letter)
    painter.end()
    return QIcon(pixmap)


def heard(speakers: tuple[Speaker, ...], rows: list[Sentence]) -> list[tuple[Speaker, int]]:
    """The speakers who have sentences, with their milliseconds."""
    talk: dict[int | None, int] = {}
    for row in rows:
        talk[row.speaker_id] = talk.get(row.speaker_id, 0) + row.end_ms - row.start_ms
    return [(s, talk[s.id]) for s in speakers if s.id in talk]


def samples(speaker: int, rows: list[Sentence]) -> list[Sentence]:
    """The sentences that tell a voice best: certain ones first, then the longest."""
    own = [r for r in rows if r.speaker_id == speaker]
    return sorted(own, key=lambda r: (r.speaker_unsure, r.start_ms - r.end_ms))[:8]


class PeopleDialog(QDialog):
    """The window gives the commands; `refresh` is called when Core has new sentences."""

    def __init__(
        self,
        parent: QWidget,
        theme: Theme,
        play: Callable[[Sentence], None],
        stop: Callable[[], None],
        name: Callable[[int, str], None],
        join: Callable[[int, int], None],
        again: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("ใครเป็นใคร")
        self.setMinimumWidth(620)
        self._theme = theme
        self._play, self._stop, self._name, self._join = play, stop, name, join
        self._rows: list[Sentence] = []
        self._turn: dict[int, int] = {}  # how often each voice was heard
        self._playing = 0
        self.names: dict[int, QLineEdit] = {}
        self.listen: dict[int, Button] = {}
        self.more: dict[int, Button] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(28, 24, 28, 24)
        column.setSpacing(6)
        column.addWidget(QLabel("ใครเป็นใคร", objectName="welcome"))
        column.addWidget(QLabel("กดฟังเสียง แล้วพิมพ์ชื่อหรือตำแหน่ง ชื่อจะขึ้นทั้งเอกสาร", objectName="muted"))
        column.addSpacing(12)
        self._list = QWidget()
        self._grid = QGridLayout(self._list)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(12)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(2, 1)
        self._scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._list)
        column.addWidget(self._scroll, 1)
        column.addSpacing(16)
        foot = QHBoxLayout()
        foot.addWidget(QLabel('คนเดียวกันแต่ถูกแยกเป็นสองคน ให้กด "รวมกับ"', objectName="muted"))
        foot.addStretch()
        redo = Button("จำนวนคนไม่ตรง ถอดใหม่", toolTip="เลือกจำนวนคนพูดเอง แล้วถอดเสียงใหม่ทั้งไฟล์")
        redo.setAutoDefault(False)
        redo.clicked.connect(lambda: (self.accept(), again()))
        foot.addWidget(redo)
        self.finish = Button("เสร็จแล้ว", objectName="primary")
        self.finish.clicked.connect(self.accept)
        self.finish.setAutoDefault(False)
        foot.addWidget(self.finish)
        column.addLayout(foot)

    def refresh(self, speakers: tuple[Speaker, ...], rows: list[Sentence], busy: bool) -> None:
        self._rows = rows
        people = heard(speakers, rows)
        if [s.id for s, _ in people] != list(self.names):
            self._fill(people)
        total = sum(ms for _, ms in people) or 1
        for speaker, ms in people:
            minutes = f"{ms // 60000} นาที" if ms >= 60000 else f"{ms // 1000} วินาที"
            self._talk[speaker.id].setText(f"{minutes} · {ms / total:.0%}")
            field = self.names[speaker.id]
            if not field.hasFocus():
                field.setText(speaker.name)
            self.more[speaker.id].setVisible(len(people) > 1)
            self.more[speaker.id].setEnabled(not busy)
            self.more[speaker.id].setToolTip(
                "รอให้ถอดเสียงเสร็จก่อน จึงจะรวมได้" if busy else "รวมกับอีกคน"
            )
        self._people = [s for s, _ in people]

    def _fill(self, people: list[tuple[Speaker, int]]) -> None:
        # A voice may arrive while a name is typed.
        typing = next((s for s, field in self.names.items() if field.hasFocus()), None)
        typed = {s: (field.text(), field.cursorPosition()) for s, field in self.names.items()}
        while self._grid.count():
            widget = self._grid.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.names, self.listen, self.more, self._talk = {}, {}, {}, {}
        for line, (speaker, _) in enumerate(people):
            sign = QLabel(pixmap=badge(speaker, self._theme, 34).pixmap(QSize(34, 34), 3.0))
            hear = Button("ฟังเสียง", objectName="outline", toolTip="กดซ้ำเพื่อฟังท่อนอื่น")
            hear.setAccessibleName(f"ฟังเสียง {speaker.title}")
            hear.setAutoDefault(False)
            hear.setMinimumWidth(116)
            hear.clicked.connect(lambda _=False, s=speaker.id: self._hear(s))
            field = QLineEdit(placeholderText=f"ผู้พูด {speaker.letter}")
            field.setAccessibleName(f"ชื่อของผู้พูด {speaker.letter}")
            field.setMaxLength(60)
            field.setText(typed[speaker.id][0] if speaker.id == typing else speaker.name)
            field.editingFinished.connect(lambda s=speaker.id: self._named(s))
            field.returnPressed.connect(lambda s=speaker.id: self._next_field(s))
            talk = QLabel(objectName="muted")
            more = Button("รวมกับ", accessibleName=f"รวม {speaker.title} กับอีกคน")
            more.setAutoDefault(False)
            more.clicked.connect(lambda _=False, s=speaker.id: self._choose_other(s))
            for place, widget in enumerate((sign, hear, field, talk, more)):
                self._grid.addWidget(widget, line, place)
            self.listen[speaker.id], self.names[speaker.id] = hear, field
            self._talk[speaker.id], self.more[speaker.id] = talk, more
        self.show_playing(False)
        wide = self._list.sizeHint()
        self._scroll.setMinimumSize(wide.width() + 20, min(wide.height(), 380))
        if typing in self.names:
            self.names[typing].setFocus()
            self.names[typing].setCursorPosition(typed[typing][1])
        elif people:
            self.names[people[0][0].id].setFocus()

    def _named(self, speaker: int) -> None:
        known = next(s for s in self._people if s.id == speaker)
        text = " ".join(self.names[speaker].text().split())
        if text != known.name:
            self._name(speaker, text)

    def _next_field(self, speaker: int) -> None:
        order = list(self.names)
        place = order.index(speaker) + 1
        if place < len(order):
            self.names[order[place]].setFocus()
            self.names[order[place]].selectAll()
        else:
            self.finish.setFocus()

    def _hear(self, speaker: int) -> None:
        if self._playing == speaker:
            self._stop()
            return
        choice = samples(speaker, self._rows)
        turn = self._turn.get(speaker, 0)
        self._turn[speaker] = turn + 1
        self._playing = 0
        self._play(choice[turn % len(choice)])
        self._playing = speaker
        self.show_playing(True)

    def show_playing(self, on: bool) -> None:
        if not on:
            self._playing = 0
        for speaker, button in self.listen.items():
            mine = speaker == self._playing
            button.setText("หยุด" if mine else "ฟังเสียง")
            name = "pause" if mine else "play"
            button.setIcon(icon(name, self._theme.text, self._theme.muted))

    def _choose_other(self, speaker: int) -> None:
        self._named(speaker)  # what was just typed
        menu = QMenu(self)
        round_corners(menu)
        menu.addSection("เป็นคนเดียวกับ")
        for other in self._people:
            if other.id != speaker:
                choice = menu.addAction(badge(other, self._theme, 18), other.title)
                choice.triggered.connect(lambda _=False, o=other.id: self._join(speaker, o))
        menu.aboutToHide.connect(menu.deleteLater)
        button = self.more[speaker]
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    def done(self, result: int) -> None:
        for speaker in self.names:
            self._named(speaker)
        super().done(result)
