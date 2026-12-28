"""The sentences, one at a time: the current one on a card in the middle, the others quiet.

Each text block is one sentence and carries its id. Core owns the text and the undo history:
typing is reported after a short pause. Joining and splitting sentences is asked of Core, which
then sends the new sentences; until then the keyboard is held (`locked`). The window supplies the
player and the buttons on the card (`set_tools`); they move with the text.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPen,
    QTextBlockFormat,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import QApplication, QMenu, QTextEdit, QWidget

from mtsmartminutes.core.contracts import Sentence

from .messages import ERRORS, UNSURE, short_time
from .motion import NORMAL, Motion
from .theme import FONT, Theme
from .wrap import ThaiWrap, breaks, utf16

LEFT, RIGHT = 132, 92  # least room for the speaker with the time, and for the mark
TEXT_WIDTH = 884  # longer lines are hard to read
PAGE_MARGIN = 40
EDGE = 12  # room beside the card for its shadow
SPACE = 22  # between sentences
ABOVE, BELOW = 112, 72  # room on the card for the player with the speaker, and the buttons
SAVE_AFTER_MS = 1000
_EDIT_KEYS = (QKeySequence.StandardKey.Cut, QKeySequence.StandardKey.Paste)


class _Gutter(QWidget):
    def __init__(self, editor: TranscriptEditor, paint, click) -> None:
        super().__init__(editor)
        self._paint, self._click = paint, click
        if click:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint(painter)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._click and event.button() == Qt.MouseButton.LeftButton:
            self._click(event.position())


class TranscriptEditor(QTextEdit):
    edited = Signal(int, str)
    play = Signal(int)
    typing = Signal()
    current_changed = Signal(int)
    undo_wanted = Signal()
    redo_wanted = Signal()
    next_wanted = Signal()
    refused = Signal(str)
    split_wanted = Signal(int, str, str)  # the sentence, the texts before and after the cursor
    merge_wanted = Signal(int, int, int)  # two sentences, the cursor position afterwards

    def __init__(self, theme: Theme) -> None:
        super().__init__()
        self._theme = theme
        self._side = LEFT
        self._rows: list[Sentence] = []
        self._index: dict[int, int] = {}
        self._loading = False
        self._dirty: int | None = None
        self._current = 0
        self._tools: tuple[QWidget, ...] = ()
        self._people: dict[int, tuple[str, str]] = {}  # name and colour of each speaker
        self._motion = Motion(self, self._scroll_to, NORMAL)
        self._marked = (0, 1.0)  # the last sentence marked, and how far its mark has grown
        self._pop = Motion(self, self._grow_mark, NORMAL)
        self.locked = False
        self.setUndoRedoEnabled(False)
        self.setAcceptRichText(False)
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        font = QFont(FONT, 13)
        self.document().setDefaultFont(font)
        self.document().setDocumentMargin(PAGE_MARGIN)
        self.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("ข้อความถอดเสียง")
        option = QTextOption()
        modes = QTextOption.WrapMode
        option.setWrapMode(
            modes.WrapAnywhere if breaks("ก") else modes.WrapAtWordBoundaryOrAnywhere
        )
        self.document().setDefaultTextOption(option)
        self._wrap = ThaiWrap(self.document())
        self._wrap.quiet = QColor(theme.muted)
        self.setViewportMargins(LEFT, 0, RIGHT, 0)
        self._left = _Gutter(self, self._paint_times, self._click_time)
        self._right = _Gutter(self, self._paint_marks, None)
        self._timer = QTimer(self, singleShot=True, interval=SAVE_AFTER_MS)
        self._timer.timeout.connect(self.flush)
        self._settle = QTimer(self, singleShot=True, interval=120)
        self._settle.timeout.connect(self._lay_out)
        self.document().contentsChange.connect(self._on_change)
        self.cursorPositionChanged.connect(self._on_cursor)
        self.verticalScrollBar().valueChanged.connect(self._refresh)
        self.document().documentLayout().update.connect(self._refresh)

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self._wrap.quiet = QColor(theme.muted)
        loading, self._loading = self._loading, True
        self._wrap.rehighlight()
        self._loading = loading
        self._refresh()

    def set_people(self, people: dict[int, tuple[str, str]]) -> None:
        if people != self._people:
            self._people = people
            self._left.update()

    def set_tools(self, above: QWidget, below: QWidget) -> None:
        self._tools = (above, below)
        for tool in self._tools:
            tool.setParent(self)
            tool.hide()

    # Content

    @property
    def rows(self) -> list[Sentence]:
        return self._rows

    def row(self, sentence: int) -> Sentence | None:
        index = self._index.get(sentence)
        return None if index is None else self._rows[index]

    def mark(self, row: Sentence) -> None:
        """Show a mark at once, before Core has answered."""
        self._rows[self._index[row.id]] = row
        self._marked = (row.id, 0.0)
        self._pop.go(0.0, 1.0)

    def _grow_mark(self, share: float) -> None:
        self._marked = (self._marked[0], share)
        self._right.update()

    @property
    def current(self) -> int:
        return self._current

    def show_rows(self, rows: list[Sentence]) -> None:
        """Show Core's sentences, keeping the cursor, the scroll position and unsaved typing."""
        old = [r.id for r in self._rows]
        new = [r.id for r in rows]
        self._loading = True
        cursor, bar = self.textCursor(), self.verticalScrollBar().value()
        kept = (self._block_id(cursor.block()), cursor.positionInBlock())
        unsaved = self._unsaved_text()
        self._rows, self._index = list(rows), {r.id: i for i, r in enumerate(rows)}
        if self._dirty is not None and self._dirty not in self._index:
            self._dirty = None
        self._fit_blocks(old, new, rows)
        block = self.document().begin()
        for row in rows:
            text = unsaved if row.id == self._dirty else row.text
            # Core trims and joins spaces; do not take away the space just typed.
            if block.text().split() != text.split():
                edit = QTextCursor(block)
                edit.movePosition(
                    QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
                )
                edit.insertText(text)
            if block.userState() != row.id:
                block.setUserState(row.id)
            block = block.next()
        if kept[0] in self._index:
            self._place(*kept, focus=False)
        elif rows:
            self._place(rows[0].id, 0, focus=False)
        self._style()
        self.verticalScrollBar().setValue(bar)
        self._loading = False
        self._on_cursor()
        self._refresh()

    def _fit_blocks(self, old: list[int], new: list[int], rows: list[Sentence]) -> None:
        """Add or remove text blocks where the lists differ, so the rest stays as it is."""
        same = 0
        while same < min(len(old), len(new)) and old[same] == new[same]:
            same += 1
        end = 0
        while end < min(len(old), len(new)) - same and old[-1 - end] == new[-1 - end]:
            end += 1
        document = self.document()
        if not same and not end:
            document.clear()
            self._frame()
            start = QTextCursor(document)
            start.setBlockFormat(_block_format())
            start.insertText("\n".join(" ".join(r.text.splitlines()) for r in rows))  # at once
            return
        extra = len(new) - max(len(old), 1)
        if not extra or not new:
            return
        cursor = QTextCursor(document.findBlockByNumber(max(same - 1, 0)))
        if extra > 0:
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            cursor.beginEditBlock()
            for _ in range(extra):
                cursor.insertBlock(_block_format())
            cursor.endEditBlock()
            return
        if same:
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        last = document.findBlockByNumber(max(same - 1, 0) - extra)
        stop = last.position() + (last.length() - 1 if same else 0)
        cursor.setPosition(stop, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()

    def _unsaved_text(self) -> str:
        if self._dirty is None:
            return ""
        return self.document().findBlockByNumber(self._index[self._dirty]).text()

    def shown_text(self) -> str:
        """The current sentence as it stands on the screen."""
        return self.document().findBlockByNumber(self._index.get(self._current, -1)).text()

    def flush(self) -> None:
        """Hand unsaved typing to Core."""
        self._timer.stop()
        if self._dirty is None:
            return
        sentence, text = self._dirty, self._unsaved_text()
        self._dirty = None
        self.edited.emit(sentence, text)

    def go_to(self, sentence: int, position: int = 0) -> None:
        self._place(sentence, position, focus=True)
        self.centre()

    def _style(self) -> None:
        """Give the current sentence the room of a card, and only that one."""
        loading, self._loading = self._loading, True  # this is not typing
        self._wrap.current = self._current
        changed = []
        block = self.document().begin()
        while block.isValid():
            card = bool(self._rows) and block.userState() == self._current
            if card != (block.blockFormat().topMargin() > SPACE):
                changed.append((block.blockNumber(), card))
            block = block.next()
        for number, card in changed:
            QTextCursor(self.document().findBlockByNumber(number)).setBlockFormat(
                _block_format(card)
            )
            self._wrap.rehighlightBlock(self.document().findBlockByNumber(number))
        self._loading = loading

    def _frame(self) -> None:
        """Room before the first and after the last sentence, so that they reach the middle."""
        form = self.document().rootFrame().frameFormat()
        # The card is not even around its text: more of it is above.
        room = max(PAGE_MARGIN, round(self.viewport().height() * 0.5) + (ABOVE - BELOW) // 2)
        if form.topMargin() != room or form.leftMargin() != PAGE_MARGIN:
            form.setMargin(PAGE_MARGIN)
            form.setTopMargin(room)
            form.setBottomMargin(room)
            self.document().rootFrame().setFrameFormat(form)

    def centre(self) -> None:
        if not self._motion.running:  # a movement ends in the middle by itself
            self._scroll_to(0.0)

    def _scroll_to(self, away: float) -> None:
        """Put the card this many pixels below the middle."""
        card = self.card()
        if card:
            bar = self.verticalScrollBar()
            bar.setValue(round(bar.value() + card.top() - self._middle(card) - away))
            self._refresh()

    def _middle(self, card: QRectF) -> float:
        return max(8.0, (self.viewport().height() - card.height()) / 2)

    def _glide_from(self, top: float) -> None:
        """Move the new card to the middle from where its text was on screen."""
        card = self.card()
        if card:
            far = self.viewport().height() * 0.6
            away = top - ABOVE - self._middle(card)
            self._motion.go(min(far, max(-far, away)), 0.0)

    def _top(self, sentence: int) -> float | None:
        index = self._index.get(sentence)
        if index is None:
            return None
        block = self.document().findBlockByNumber(index)
        box = self.document().documentLayout().blockBoundingRect(block)
        return box.top() - self.verticalScrollBar().value()

    def card(self) -> QRectF | None:
        """The current sentence with its tools, in the coordinates of the page on screen."""
        index = self._index.get(self._current)
        if index is None:
            return None
        block = self.document().findBlockByNumber(index)
        box = self.document().documentLayout().blockBoundingRect(block)
        box.translate(0, -self.verticalScrollBar().value())
        width = self.viewport().width() - 2 * EDGE
        return QRectF(EDGE, box.top() - ABOVE, width, box.height() + ABOVE + BELOW)

    def _place(self, sentence: int, position: int, focus: bool) -> None:
        index = self._index.get(sentence)
        if index is None:
            return
        block = self.document().findBlockByNumber(index)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + min(position, block.length() - 1))
        self.setTextCursor(cursor)
        if focus:
            self.setFocus()

    @staticmethod
    def _block_id(block) -> int:
        return max(block.userState(), 0)

    # Reactions to the document

    def _on_change(self, _position: int, removed: int, added: int) -> None:
        if self._loading or not (removed or added):
            return
        if self.document().blockCount() != max(len(self._rows), 1):
            # Never expected; show Core's text again rather than mix up sentences.
            QTimer.singleShot(0, lambda: self._rebuild())
            return
        sentence = self._block_id(self.textCursor().block())
        if sentence not in self._index:
            return
        if self._dirty not in (None, sentence):
            self.flush()
        self._dirty = sentence
        self._timer.start()
        self.typing.emit()

    def _rebuild(self) -> None:
        rows, self._rows, self._index, self._dirty = self._rows, [], {}, None
        self.show_rows(rows)
        self.refused.emit("การแก้นี้ทำให้ประโยคปนกัน จึงคืนข้อความล่าสุดที่บันทึกไว้")

    def _on_cursor(self) -> None:
        if self._loading:
            return
        sentence = self._block_id(self.textCursor().block())
        if self._dirty not in (None, sentence):
            self.flush()
        if sentence != self._current:
            old, top = self._current, self._top(sentence)
            self._current = sentence
            self._style()
            if old in self._index and top is not None:
                self._glide_from(top)
            else:
                self.centre()
            self.current_changed.emit(sentence)
        self._refresh()

    def split_here(self) -> None:
        cursor, text = self.textCursor(), self.textCursor().block().text()
        if not self._rows or self._refuse_span():
            return
        units = text.encode("utf-16-le", "surrogatepass")  # Qt counts UTF-16 units
        cut = 2 * cursor.positionInBlock()
        head, tail = (part.decode("utf-16-le", "replace") for part in (units[:cut], units[cut:]))
        if not head.strip() or not tail.strip():
            self.refused.emit("วางเคอร์เซอร์กลางประโยค ตรงจุดที่ต้องการแยก")
            return
        self.flush()
        self.split_wanted.emit(self._current, head, tail)

    def merge_here(self, step: int = -1) -> None:
        """Join the current sentence with the one before it (-1) or after it (1)."""
        index = self._index.get(self._current)
        if index is None or not 0 <= index + step < len(self._rows):
            return
        first, second = sorted((index, index + step))
        if self._rows[first].part != self._rows[second].part:
            self.refused.emit(ERRORS["MERGE_PARTS"])
            return
        self.flush()
        text = self.document().findBlockByNumber(first).text()
        joint = len(utf16(text.strip())) + 1
        self.merge_wanted.emit(self._rows[first].id, self._rows[second].id, joint)

    # Keys: nothing may join or split blocks here

    def _spans_sentences(self) -> bool:
        cursor = self.textCursor()
        document = self.document()
        first = document.findBlock(cursor.selectionStart())
        return first != document.findBlock(cursor.selectionEnd())

    def _refuse_span(self) -> bool:
        if not self._rows:
            return True
        if self._spans_sentences():
            self.refused.emit("แก้ได้ทีละประโยค ให้เลือกข้อความภายในประโยคเดียว")
            return True
        return False

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.locked:
            return None
        if event.matches(QKeySequence.StandardKey.Undo):
            return self.undo_wanted.emit()
        if event.matches(QKeySequence.StandardKey.Redo):
            return self.redo_wanted.emit()
        key, cursor = event.key(), self.textCursor()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.isAutoRepeat():
                return None
            held = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
            return self.split_here() if event.modifiers() & held else self.next_wanted.emit()
        erases = key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) or any(
            event.matches(k) for k in _EDIT_KEYS
        )
        if (erases or event.text().isprintable() and event.text()) and self._refuse_span():
            return None
        if not cursor.hasSelection():
            plain = not event.modifiers() and not event.isAutoRepeat()
            if key == Qt.Key.Key_Backspace and cursor.atBlockStart():
                return self.merge_here(-1) if plain else None
            if key == Qt.Key.Key_Delete and cursor.atBlockEnd():
                return self.merge_here(1) if plain else None
        if key == Qt.Key.Key_Tab:
            return None
        return super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        self._motion.stop()  # the user scrolls now
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        cursor = self.cursorForPosition(event.position().toPoint())
        sentence = self._block_id(cursor.block())
        if self._rows and sentence != self._current:
            # The text moves to the middle now, so the rest of this click must not select.
            return self.go_to(sentence, cursor.positionInBlock())
        return super().mousePressEvent(event)

    def inputMethodEvent(self, event) -> None:  # noqa: N802
        text = event.commitString() or event.preeditString()
        if self.locked or text and self._refuse_span():
            return
        super().inputMethodEvent(event)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        if source.hasText() and not self.locked and not self._refuse_span():
            self.textCursor().insertText(" ".join(source.text().split()))

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if self._rows and not self._spans_sentences():
            menu, cursor = QMenu(self), self.textCursor()
            split = QAction("แยกประโยคตรงเคอร์เซอร์ (Ctrl+Enter)", menu)
            split.triggered.connect(self.split_here)
            merge = QAction("รวมกับประโยคก่อนหน้า", menu)
            merge.triggered.connect(lambda: self.merge_here(-1))
            menu.addActions([split, merge])
            menu.addSeparator()
            chosen = cursor.hasSelection()
            pasted = bool(QApplication.clipboard().text())
            for label, use, on in (
                ("ตัด", self.cut, chosen),
                ("คัดลอก", self.copy, chosen),
                ("วาง", self.paste, pasted),
                ("เลือกทั้งประโยค", self._select_sentence, True),
            ):
                action = menu.addAction(label)
                action.setEnabled(on)
                action.triggered.connect(use)
            menu.exec(event.globalPos())

    def _select_sentence(self) -> None:
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    # Margins

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        area = self.contentsRect()
        bar = self.verticalScrollBar()
        room = area.width() - bar.sizeHint().width()  # the same with and without the bar
        spare = max(0, room - LEFT - RIGHT - TEXT_WIDTH)
        side = LEFT + spare // 2
        if side != self._side:
            self._side = side
            self.setViewportMargins(side, 0, RIGHT + spare - spare // 2, 0)
        # Qt keeps the old line width when the margins change while the page is hidden.
        self._text_width = max(200, room - side - RIGHT - spare + spare // 2)
        if self._rows and self.lineWrapColumnOrWidth():
            self._settle.start()  # a long meeting takes a moment; wait for the end of a drag
        else:
            self._lay_out()
        view = self.viewport().geometry()
        self._left.setGeometry(area.left(), area.top(), view.left() - area.left(), area.height())
        self._right.setGeometry(
            view.right() + 1, area.top(), area.right() - view.right(), area.height()
        )

    def _lay_out(self) -> None:
        loading, self._loading = self._loading, True  # new line breaks are not typing
        self._frame()
        self.setLineWrapColumnOrWidth(self._text_width)
        self._wrap.set_width(self._text_width - 2 * PAGE_MARGIN)
        self._loading = loading
        self.centre()
        self._refresh()

    def paintEvent(self, event) -> None:  # noqa: N802
        card = self.card()
        if card:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            # A soft shadow as rings, a little lower than the card; filling it takes longer.
            strength = 3 if self._theme.window > "#8" else 6
            for spread in range(-3, EDGE, 2):  # the first ones show only below the card
                painter.setPen(QPen(QColor(0, 0, 0, strength * (EDGE - spread + 1) // 2), 2))
                around = card.adjusted(-spread, 3 - spread, spread, 3 + spread)
                painter.drawRoundedRect(around, 12 + spread, 12 + spread)
            painter.setPen(QColor(self._theme.line))
            painter.setBrush(QColor(self._theme.page))
            painter.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
            block = self.document().findBlockByNumber(self._index[self._current])
            if not block.text() and not block.layout().preeditAreaText():
                box = self.document().documentLayout().blockBoundingRect(block)
                box.translate(8, -self.verticalScrollBar().value())
                painter.setFont(block.charFormat().font())
                painter.setPen(QColor(self._theme.muted))
                painter.drawText(box, Qt.AlignmentFlag.AlignVCenter, "พิมพ์ตามที่ได้ยิน")
            painter.end()
        super().paintEvent(event)

    def _refresh(self, *_) -> None:
        self.viewport().update()
        self._left.update()
        self._right.update()
        if not self._tools:
            return
        card, view = self.card(), self.viewport().geometry()
        for tool, below in zip(self._tools, (False, True), strict=True):
            if card:
                y = card.bottom() - BELOW + 6 if below else card.top() + 12
                height = BELOW - 18 if below else ABOVE - 18
                tool.setGeometry(
                    view.left() + PAGE_MARGIN - 6,
                    round(view.top() + y),
                    view.width() - 2 * PAGE_MARGIN + 12,
                    height,
                )
            tool.setVisible(card is not None)

    def _visible(self):
        """(row, rectangle in gutter coordinates) of the sentences on screen."""
        if not self._rows:
            return
        layout, offset = self.document().documentLayout(), self.verticalScrollBar().value()
        block = self.cursorForPosition(self.viewport().rect().topLeft()).block()
        if block.previous().isValid():
            block = block.previous()
        while block.isValid():
            box = layout.blockBoundingRect(block).translated(0, -offset)
            if box.top() > self.viewport().height():
                return
            row = self.row(self._block_id(block))
            if row:
                yield row, box
            block = block.next()

    def _others(self):
        return ((row, box) for row, box in self._visible() if row.id != self._current)

    def _paint_times(self, painter: QPainter) -> None:
        painter.setFont(QFont(FONT, 10))
        painter.setPen(QColor(self._theme.muted))
        for row, box in self._others():
            text = ("~" if row.start_estimated else "") + short_time(row.start_ms)
            place = QRectF(0, box.top() + 3, self._left.width() - 4, 20)
            person = self._people.get(row.speaker_id)
            index = self._index[row.id]
            if person and (not index or self._rows[index - 1].speaker_id != row.speaker_id):
                name, color = person
                name = painter.fontMetrics().elidedText(
                    name + (" ?" if row.speaker_unsure else ""),
                    Qt.TextElideMode.ElideRight,
                    LEFT - 8,
                )
                painter.setPen(QColor(color))
                painter.drawText(place, Qt.AlignmentFlag.AlignRight, name)
                painter.setPen(QColor(self._theme.muted))
                place.translate(0, 19)
            painter.drawText(place, Qt.AlignmentFlag.AlignRight, text)

    def _paint_marks(self, painter: QPainter) -> None:
        painter.setFont(QFont(FONT, 10))
        for row, box in self._others():
            if row.needs_review and not row.unsure:
                continue
            t = self._theme
            size = self._marked[1] if row.id == self._marked[0] else 1.0
            width = painter.fontMetrics().horizontalAdvance(UNSURE) + 16 if row.unsure else 22
            painter.save()
            painter.translate(4 + width / 2, box.top() + 14)
            painter.scale(size, size)
            place = QRectF(-width / 2, -11, width, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.warn_back if row.unsure else t.good_back))
            painter.drawRoundedRect(place, 11, 11)
            painter.setPen(QColor(t.warn if row.unsure else t.good))
            painter.drawText(place, Qt.AlignmentFlag.AlignCenter, UNSURE if row.unsure else "✓")
            painter.restore()

    def _click_time(self, point) -> None:
        for row, box in self._others():
            if box.top() <= point.y() < box.top() + 44:
                self.play.emit(row.id)
                return


def _block_format(card: bool = False) -> QTextBlockFormat:
    form = QTextBlockFormat()
    form.setLineHeight(130, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
    form.setTopMargin(ABOVE + SPACE if card else 0)
    form.setBottomMargin(BELOW + SPACE if card else SPACE)
    return form
