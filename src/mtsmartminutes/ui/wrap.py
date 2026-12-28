"""Break Thai lines between words. Qt has no Thai dictionary and breaks anywhere.

Windows finds the words (ICU); a word list then joins the compounds that ICU takes apart. To
make Qt break where we want, the last letter of a line is widened up to the margin. That is
display formatting only: the text, the cursor positions and the clipboard never change.
"""

from __future__ import annotations

import ctypes
import re
from array import array
from bisect import bisect_left
from functools import cache, lru_cache
from itertools import pairwise
from pathlib import Path

from PySide6.QtGui import (
    QColor,
    QFont,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextDocument,
    QTextLayout,
    QTextOption,
)

# thai_words.txt is words_th.txt of PyThaiNLP 5.4.1, released under CC0 1.0.
_WORDS = Path(__file__).parent / "thai_words.txt"
_LINE_BREAKS, _DONE = 2, -1
_LONGEST, _CERTAIN = 24, 5  # letters in a word
_JOINS_PREVIOUS = re.compile("[\u0e31\u0e33-\u0e3a\u0e47-\u0e4e\udc00-\udfff]")  # vowels, tones


@cache
def _icu():
    """The break iterator of Windows 10 (1903) and later, or None."""
    try:
        library = ctypes.CDLL("icu.dll")
    except (OSError, AttributeError):
        return None
    pointer, number = ctypes.c_void_p, ctypes.c_int32
    library.ubrk_open.restype = pointer
    library.ubrk_open.argtypes = (number, ctypes.c_char_p, pointer, number, pointer)
    library.ubrk_next.argtypes = library.ubrk_close.argtypes = (pointer,)
    library.ubrk_close.restype = None
    return library


@cache
def _words() -> frozenset[str]:
    return frozenset(_WORDS.read_text(encoding="utf-8").split("\n"))


def utf16(text: str) -> str:
    """One character per UTF-16 unit, because Qt and ICU count positions that way."""
    return "".join(map(chr, array("H", text.encode("utf-16-le", "surrogatepass"))))


@lru_cache(4096)  # a new window width asks again for every sentence
def breaks(units: str) -> tuple[int, ...]:
    """Positions where a new line may begin, the end included; empty without ICU."""
    library = _icu()
    if library is None or not units:
        return ()
    buffer = (ctypes.c_uint16 * len(units))(*map(ord, units))
    error = ctypes.c_int32(0)
    iterator = library.ubrk_open(_LINE_BREAKS, b"th", buffer, len(units), ctypes.byref(error))
    if error.value > 0 or not iterator:
        return ()
    found = [0]
    while (position := library.ubrk_next(iterator)) != _DONE:
        found.append(position)
    library.ubrk_close(iterator)
    # Drop every break that may be inside a word, however the pieces around it are read:
    # "เป็น|หลัก|ฐาน" holds both "เป็นหลัก" and "หลักฐาน", so only its ends remain.
    inside, last = set(), len(found) - 1
    places = {len(units[:position].rstrip()) for position in found}
    for first in range(last):
        if units[found[first]] == "\u0e46":  # the repeat sign follows its word
            inside.add(first)
        start = found[first]
        for end in range(start + 2, min(start + _LONGEST, len(units)) + 1):
            # A long word counts even if ICU ended it elsewhere: "ประ|โย|คนั้น" is "ประโยค" + "นั้น".
            if units[start:end] in _words() and (end in places or end - start >= _CERTAIN):
                inside.update(range(first + 1, bisect_left(found, end)))
    return tuple(found[n] for n in range(1, last + 1) if n not in inside)


LARGER = 1.25


class ThaiWrap(QSyntaxHighlighter):
    def __init__(self, document: QTextDocument) -> None:
        super().__init__(document)
        self._width = 0.0
        self.current = 0  # the block with this state is shown large, the others quietly
        self.quiet = QColor()

    def font_of(self, state: int) -> QFont:
        font = QFont(self.document().defaultFont())
        if state == self.current:
            font.setPointSizeF(font.pointSizeF() * LARGER)
        return font

    def set_width(self, width: float) -> None:
        if width != self._width:
            self._width = width
            self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if not text:
            return
        units, font = utf16(text), self.font_of(self.currentBlockState())
        base = QTextCharFormat()
        if self.currentBlockState() == self.current:
            base.setFontPointSize(font.pointSizeF())
        else:
            base.setForeground(self.quiet)
        self.setFormat(0, len(units), base)
        if self._width <= 0:
            return
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(1e7)
        layout.endLayout()

        def at(position: int) -> float:
            return line.cursorToX(position)[0]

        if at(len(units)) <= self._width:
            return
        for start, end in pairwise(self._lines(units, at)):
            last = end - 1
            while last > start and _JOINS_PREVIOUS.match(units[last]):
                last -= 1
            gap = self._width - (at(end) - at(start)) - 1
            if gap > 0:
                wide = QTextCharFormat(base)
                wide.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
                wide.setFontLetterSpacing(gap)
                self.setFormat(last, end - last, wide)

    def _lines(self, units: str, at) -> list[int]:
        """Where each line starts, filling every line with as many words as fit."""
        starts, last = [0], 0
        for position in breaks(units):
            while at(len(units[:position].rstrip())) - at(starts[-1]) > self._width:
                if last == starts[-1]:  # one word longer than a line
                    last = self._cut(units, at, last)
                starts.append(last)
            last = position
        return starts

    def _cut(self, units: str, at, start: int) -> int:
        end = start + 1
        for position in range(start + 1, len(units)):
            if at(position + 1) - at(start) > self._width - 1:
                break
            if not _JOINS_PREVIOUS.match(units[position]):
                end = position
        return end
