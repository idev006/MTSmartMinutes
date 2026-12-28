"""One continuous page of sentences, with times on the left and review marks on the right.

Each text block is one sentence and carries its id. Core owns the text and the undo history:
typing is reported after a short pause. Joining and splitting sentences is asked of Core, which
then sends the new sentences; until then the keyboard is held (`locked`).
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QTextBlockFormat,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import QTextEdit, QWidget

from mtsmartminutes.core.contracts import Sentence

from .messages import ERRORS, short_time
from .theme import FONT, Theme
from .wrap import ThaiWrap, breaks, utf16

LEFT, RIGHT = 92, 232  # least room for the time and the two marks
TEXT_WIDTH = 820  # longer lines are hard to read
PAGE_MARGIN = 16
SPACE = 24  # below each sentence
_PILLS = ((14, 96), (116, 92))  # left edge and width of each mark
SAVE_AFTER_MS = 1000
_EDIT_KEYS = (QKeySequence.StandardKey.Cut, QKeySequence.StandardKey.Paste)


class _Gutter(QWidget):
    def __init__(self, editor: TranscriptEditor, paint, click) -> None:
        super().__init__(editor)
        self._paint, self._click = paint, click
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._editor = editor

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint(painter)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._click(event.position())

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._editor.point_at(event.position().y())

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._editor.point_at(None)


class TranscriptEditor(QTextEdit):
    edited = Signal(int, str)
    review = Signal(int, bool, bool)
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
        self._playing = 0
        self._pointed = 0  # the sentence beside the mouse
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
        self.setViewportMargins(LEFT, 0, RIGHT, 0)
        self._left = _Gutter(self, self._paint_times, self._click_time)
        self._right = _Gutter(self, self._paint_marks, self._click_mark)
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
        self._refresh()

    # Content

    @property
    def rows(self) -> list[Sentence]:
        return self._rows

    def row(self, sentence: int) -> Sentence | None:
        index = self._index.get(sentence)
        return None if index is None else self._rows[index]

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
        self._fit_blocks(old, new)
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
        self.verticalScrollBar().setValue(bar)
        self._loading = False
        self._on_cursor()
        self._refresh()

    def _fit_blocks(self, old: list[int], new: list[int]) -> None:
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
            QTextCursor(document).setBlockFormat(_block_format())
            old = new[:1]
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
        self.ensureCursorVisible()

    def select_only(self, sentence: int) -> None:
        """Follow playback when the user is not typing."""
        self._place(sentence, 0, focus=False)
        self.ensureCursorVisible()

    def set_playing(self, sentence: int) -> None:
        if sentence != self._playing:
            self._playing = sentence
            self._refresh()

    def point_at(self, y: float | None) -> None:
        hit = None if y is None else self._at(y)
        pointed = hit[0].id if hit else 0
        if pointed != self._pointed:
            self._pointed = pointed
            self._refresh()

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
            self._current = sentence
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
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                return self.next_wanted.emit()
            return self.split_here()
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
            menu = self.createStandardContextMenu()
            first = menu.actions()[0] if menu.actions() else None
            split = QAction("แยกประโยคตรงเคอร์เซอร์ (Enter)", menu)
            split.triggered.connect(self.split_here)
            merge = QAction("รวมกับประโยคก่อนหน้า", menu)
            merge.triggered.connect(lambda: self.merge_here(-1))
            menu.insertActions(first, [split, merge])
            menu.insertSeparator(first)
            menu.exec(event.globalPos())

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
        self.setLineWrapColumnOrWidth(self._text_width)
        self._wrap.set_width(self._text_width - 2 * PAGE_MARGIN)
        self._loading = loading
        self._refresh()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self.viewport())
        self._paint_current(painter, self.viewport().width())
        painter.end()
        super().paintEvent(event)

    def _paint_current(self, painter: QPainter, width: int, left: int = 0) -> None:
        """One quiet band behind the current sentence, across the text and both margins."""
        for row, box in self._visible():
            if row.id == self._current:
                band = QRectF(left, box.top() - 8, width - left, box.height())
                painter.fillRect(band, QColor(self._theme.row))

    def _refresh(self, *_) -> None:
        self.viewport().update()
        self._left.update()
        self._right.update()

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
            row, after = self.row(self._block_id(block)), block.next()
            # The space below belongs to the sentence above it.
            if after.isValid():
                box.setBottom(layout.blockBoundingRect(after).top() - offset)
            else:
                box.setBottom(box.bottom() + SPACE)
            if row:
                yield row, box
            block = after

    def _paint_times(self, painter: QPainter) -> None:
        width = self._left.width()
        self._paint_current(painter, width, width - LEFT)
        painter.setFont(QFont(FONT, 11))
        for row, box in self._visible():
            if row.id == self._playing:
                bar = QRectF(width - LEFT, box.top() - 8, 4, box.height())
                painter.fillRect(bar, QColor(self._theme.accent))
            if row.id in (self._current, self._pointed):  # the time plays the sentence
                x, y = width - LEFT + 9, box.top() + 9
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(self._theme.accent))
                painter.drawPolygon([QPointF(x, y), QPointF(x + 9, y + 5.5), QPointF(x, y + 11)])
            painter.setPen(QColor(self._theme.accent))
            text = ("~" if row.start_estimated else "") + short_time(row.start_ms)
            place = QRectF(width - LEFT, box.top() + 2, LEFT - 10, 26)
            painter.drawText(place, Qt.AlignmentFlag.AlignRight, text)

    def _paint_marks(self, painter: QPainter) -> None:
        theme = self._theme
        self._paint_current(painter, RIGHT)
        painter.setFont(QFont(FONT, 10))
        for row, box in self._visible():
            marks = (
                ("ตรวจแล้ว", row.reviewed and row.id != self._dirty, theme.good, theme.good_back),
                ("ไม่แน่ใจ", row.unsure, theme.warn, theme.warn_back),
            )
            for (left, width), (label, on, color, back) in zip(_PILLS, marks, strict=True):
                if not on and row.id != self._pointed:
                    continue  # the buttons below the page mark the current sentence
                pill = QRectF(left + 0.5, box.top() + 1.5, width, 26)
                painter.setPen(QColor(color if on else theme.line))
                painter.setBrush(QColor(back) if on else Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(pill, 13, 13)
                painter.setPen(QColor(color if on else theme.muted))
                text = f"✓ {label}" if on else label
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def _at(self, y: float) -> tuple[Sentence, float] | None:
        for row, box in self._visible():
            if box.top() <= y < box.bottom():
                return row, y - box.top()
        return None

    def _click_time(self, point) -> None:
        hit = self._at(point.y())
        if hit:
            self.play.emit(hit[0].id)

    def _click_mark(self, point) -> None:
        hit = self._at(point.y())
        x = point.x()
        mark = next((i for i, (left, wide) in enumerate(_PILLS) if left <= x < left + wide), None)
        if not hit or mark is None or hit[1] > 32:
            return
        self.flush()
        row, first = self.row(hit[0].id), mark == 0
        reviewed = not row.reviewed if first else row.reviewed
        self.review.emit(row.id, reviewed, row.unsure if first else not row.unsure)


def _block_format() -> QTextBlockFormat:
    form = QTextBlockFormat()
    form.setLineHeight(130, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
    form.setBottomMargin(SPACE)
    return form
