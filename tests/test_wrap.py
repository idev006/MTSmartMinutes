"""Thai lines break between words, and only on screen."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mtsmartminutes.core.contracts import Sentence
from mtsmartminutes.ui.editor import TranscriptEditor
from mtsmartminutes.ui.theme import make_theme
from mtsmartminutes.ui.wrap import breaks, utf16

# Checked by hand: | marks every place where a line may begin.
MARKED = (
    "ที่|ประชุม|มี|มติ|เห็นชอบ|ตาม|ที่|เสนอ|และ|มอบหมาย|ให้|ฝ่าย|พัสดุ|ดำเนินการ|ต่อ|"
    "เก็บ|ไว้|เป็น|หลักฐาน|อ้างอิง |งบประมาณ |120,000 |บาท |"
    "ค้นหา|คำ|สำคัญ|เพื่อ|กระโดด|ไป|ยัง|ช่วงเวลา|ที่|มี|การ|พูดถึง|ประเด็น|นั้น|อย่าง|รวดเร็ว |"
    "Project |Management |ต่าง ๆ |ถูกต้อง|แล้ว|ครับ"
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def starts(text: str) -> set[int]:
    return set(breaks(utf16(text)))


def test_words_are_kept_whole():
    text = MARKED.replace("|", "")
    allowed, position = set(), 0
    for word in MARKED.split("|"):
        position += len(word)
        allowed.add(position)
    # Joining a few more words into one is fine; breaking inside a word is not.
    assert starts(text) <= allowed
    assert len(starts(text)) > 0.7 * len(allowed)


def test_emoji_do_not_shift_the_positions():
    assert starts("😀 ที่ประชุม") == {3} | {p + 3 for p in starts("ที่ประชุม")}


def show(texts, width):
    editor = TranscriptEditor(make_theme(False, QColor("#0067c0")))
    editor.show_rows(
        [Sentence(i + 1, 0, i * 9, i * 9 + 9, t, t, False, False) for i, t in enumerate(texts)]
    )
    editor.resize(width, 700)
    editor.show()
    QApplication.processEvents()
    return editor


def line_starts(editor):
    block = editor.document().begin()
    while block.isValid():
        layout = block.layout()
        lines = [layout.lineAt(i).textStart() for i in range(1, layout.lineCount())]
        yield block.text(), lines
        block = block.next()


def test_every_line_on_screen_begins_with_a_word(app):
    text = MARKED.replace("|", "") + " "
    texts = [text[i:] + text * 4 for i in sorted(starts(text)) if i < 90]
    checked = 0
    for width in (620, 777, 1400):
        editor = show(texts, width)
        for shown, lines in line_starts(editor):
            assert set(lines) <= starts(shown)
            checked += len(lines)
        assert editor.toPlainText().split("\n") == [t for t in texts]
        assert editor._dirty is None  # laying out is not typing
        assert editor.horizontalScrollBar().maximum() == 0
    assert checked >= 200


def test_lines_follow_typing_and_very_long_words(app):
    editor = show([MARKED.replace("|", "") * 2], 700)
    editor.go_to(1, 0)
    editor.insertPlainText("ก่อนอื่น")
    ((shown, lines),) = line_starts(editor)
    assert lines and set(lines) <= starts(shown)
    editor.insertPlainText("x" * 400)
    layout = editor.document().begin().layout()
    limit = editor.lineWrapColumnOrWidth()
    assert all(layout.lineAt(i).naturalTextWidth() <= limit for i in range(layout.lineCount()))


def test_a_new_window_width_is_laid_out_again(app):
    editor = show([MARKED.replace("|", "") * 3], 1300)
    ((_, wide),) = line_starts(editor)
    editor.resize(700, 700)
    end = time.monotonic() + 20
    narrow = wide
    while len(narrow) <= len(wide) and time.monotonic() < end:
        QTest.qWait(50)
        ((shown, narrow),) = line_starts(editor)
    assert len(narrow) > len(wide) and set(narrow) <= starts(shown)
