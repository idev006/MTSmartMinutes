"""The desktop window with a fake model: commands reach Core and the screen shows its state."""

import os
import random
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QInputMethodEvent, QTextCursor
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from mtsmartminutes.core import jobs
from mtsmartminutes.core.config import parse_config
from mtsmartminutes.core.contracts import TextSpan
from mtsmartminutes.core.jobs import CoreEngine
from mtsmartminutes.ui import motion
from mtsmartminutes.ui.editor import PAGE_MARGIN, TranscriptEditor
from mtsmartminutes.ui.people import PeopleDialog
from mtsmartminutes.ui.player import Player
from mtsmartminutes.ui.theme import contrast, make_theme
from mtsmartminutes.ui.window import MainWindow, StartDialog


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def still(monkeypatch):
    """Tests look at where things end; the test of movement turns it on again."""
    monkeypatch.setattr(motion, "enabled", lambda: False)


@pytest.fixture
def open_window(app, config_data, tmp_path, monkeypatch):
    config_data["app"]["data_dir"] = str(tmp_path / "data")
    config_data["audio"]["max_segment_sec"] = 10.0
    problems = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: problems.append(a[-1]))
    monkeypatch.setattr(MainWindow, "confirm", lambda *a: True)
    windows = []

    def open_(**options):
        config_data["asr"]["profiles"]["fake"]["options"] = options
        config = parse_config(config_data)
        window = MainWindow(lambda on_event: CoreEngine(config, on_event))
        window.show()
        windows.append(window)
        return window

    open_.problems = problems
    yield open_
    for window in windows:
        if window.isVisible():
            window.close()


def until(condition, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("the window did not get there in time")


def transcribe(window, wav, monkeypatch, minutes=1):
    monkeypatch.setattr(StartDialog, "exec", lambda self: self.minutes.setValue(minutes) or 1)
    window.import_file(wav)


def completed(window):
    return window.run and window.run.state == "completed" and window.editor.rows


def put_cursor(editor, index, position):
    editor.go_to(editor.rows[index].id, position)


def test_dialog_offers_the_profiles_of_the_settings(open_window):
    window = open_window()
    dialog = StartDialog(window, "x", window.core)
    shown = [dialog.profile.itemText(i) for i in range(dialog.profile.count())]
    assert shown == list(window.core.config.asr.profiles)
    assert dialog.profile.currentText() == window.core.config.asr.profile
    assert dialog.minutes.value() == window.core.config.audio.part_minutes


def test_full_round_and_reopen(open_window, wav, tmp_path, monkeypatch):
    window = open_window()
    transcribe(window, wav, monkeypatch)
    until(lambda: completed(window) and window.player.ready)
    editor = window.editor
    assert editor.current == editor.rows[0].id  # a meeting opens at its beginning
    assert window.parts.count() == 2 and not window.notice.isVisible()

    put_cursor(editor, 0, 0)
    QTest.keyClicks(editor, "new ")
    editor.flush()  # the pause after typing
    until(lambda: editor.rows[0].text.startswith("new"))
    QTest.keyClicks(editor, "text ")
    editor.flush()
    until(lambda: editor.rows[0].text.startswith("new text"))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    until(lambda: editor.rows[0].reviewed)
    assert editor.current == editor.rows[1].id

    QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    until(lambda: not editor.rows[0].reviewed and not editor.locked)
    QTest.keyClick(editor, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    until(lambda: editor.rows[0].reviewed)

    target = tmp_path / "out.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    window.export_text()
    until(target.exists)
    assert "new text" in target.read_text(encoding="utf-8").splitlines()[0]

    put_cursor(editor, 1, 0)
    QTest.keyClicks(editor, "last")  # closing must not lose what was just typed
    window.close()
    window = open_window()
    until(lambda: window.editor.rows)
    assert window.editor.rows[0].reviewed
    assert window.editor.rows[1].text.startswith("last")
    window.import_file(wav)  # the same recording opens the old work
    until(lambda: "เคย" in window.toast.text())
    assert not open_window.problems


def test_typing_while_new_sentences_arrive(open_window, wav, monkeypatch):
    window = open_window(delay=0.25)
    transcribe(window, wav, monkeypatch)
    editor = window.editor
    until(lambda: editor.rows)
    put_cursor(editor, 0, 0)
    typed = ""
    while not completed(window):
        QTest.keyClick(editor, "x")
        typed += "x"
        QTest.qWait(40)
        if len(typed) % 7 == 0:
            editor.flush()
    editor.flush()
    until(lambda: editor.rows[0].text.startswith(typed))
    assert not editor.rows[1].text.startswith("x")
    assert editor.toPlainText().split("\n") == [r.text for r in editor.rows]


def test_stop_and_continue_from_the_window(open_window, wav, monkeypatch):
    window = open_window(delay=0.25)
    transcribe(window, wav, monkeypatch)
    until(lambda: window.editor.rows)
    window.work.click()
    until(lambda: window.run.state == "cancelled")
    assert window.work.text().strip() == "ถอดเสียงต่อ" and window.notice.isVisible()
    window.work.click()
    until(lambda: completed(window))
    assert not window.work.isEnabled()


def test_playback_uses_the_sentence_under_the_cursor(open_window, wav, monkeypatch):
    window = open_window()
    transcribe(window, wav, monkeypatch)
    until(lambda: completed(window) and window.player.ready)
    asked = []
    monkeypatch.setattr(window.player, "play_from", lambda *a: asked.append(a))
    put_cursor(window.editor, 2, 0)
    row = window.editor.rows[2]
    QTest.keyClick(window.editor, Qt.Key.Key_F9)
    window.repeat()
    assert asked[-1] == (row.start_ms, row.end_ms, row.start_ms)
    window._play_sentence(window.editor.rows[1].id)
    assert asked[-1][0] == window.editor.rows[1].start_ms


def test_unreadable_file_is_explained(open_window, tmp_path):
    window = open_window()
    broken = tmp_path / "broken.mp3"
    broken.write_bytes(b"no")
    window.import_file(broken)
    until(lambda: open_window.problems)
    assert "MEDIA_UNREADABLE" in open_window.problems[0]


@pytest.fixture
def editor(app):
    from mtsmartminutes.core.contracts import Sentence

    editor = TranscriptEditor(make_theme(False, QColor("#0067c0")))
    texts = ["หนึ่งสอง", "สามสี่", "ห้าหก"]
    editor.show_rows(
        [
            Sentence(i + 5, 0, i * 9000, i * 9000 + 9000, t, t, False, False)
            for i, t in enumerate(texts)
        ]
    )
    editor.resize(900, 500)
    editor.show()
    return editor


def test_sentences_cannot_be_joined_or_split_by_accident(editor):
    before = editor.toPlainText()
    put_cursor(editor, 1, 0)
    for key in (Qt.Key.Key_Backspace, Qt.Key.Key_Return, Qt.Key.Key_Tab):
        QTest.keyClick(editor, key)
        QTest.keyClick(editor, key, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(editor, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
    put_cursor(editor, 1, 99)
    QTest.keyClick(editor, Qt.Key.Key_Delete)
    QTest.keyClick(editor, Qt.Key.Key_Delete, Qt.KeyboardModifier.ControlModifier)
    editor.selectAll()
    QTest.keyClicks(editor, "x")
    for key in (Qt.Key.Key_X, Qt.Key.Key_V):
        QTest.keyClick(editor, key, Qt.KeyboardModifier.ControlModifier)
    event = QInputMethodEvent("", [])
    event.setCommitString("ก")
    QApplication.sendEvent(editor, event)
    assert editor.toPlainText() == before


def test_pasted_lines_stay_in_one_sentence(editor):
    QApplication.clipboard().setText("a\nb\r\nc")
    put_cursor(editor, 0, 0)
    saved = []
    editor.edited.connect(lambda *a: saved.append(a))
    editor.paste()
    put_cursor(editor, 1, 0)  # leaving the sentence saves it
    assert saved == [(5, "a b cหนึ่งสอง")]
    assert editor.document().blockCount() == 3


def test_the_current_sentence_is_on_a_card_in_the_middle(editor):
    above, below = QWidget(), QWidget()
    editor.set_tools(above, below)
    played = []
    editor.play.connect(played.append)
    layout = editor.document().documentLayout()
    for index in (2, 0, 1):
        put_cursor(editor, index, 0)
        QApplication.processEvents()
        card, offset = editor.card(), editor.verticalScrollBar().value()
        assert abs(card.center().y() - editor.viewport().height() / 2) < 3
        text = layout.blockBoundingRect(editor.document().findBlockByNumber(index))
        assert above.geometry().bottom() < text.top() - offset
        assert below.geometry().top() > text.bottom() - offset
        assert below.geometry().bottom() < card.bottom() and above.isVisible()
        for row, box in editor._others():  # the quiet sentences stay outside the card
            assert not card.intersects(box)
            editor._click_time(QPointF(5, box.top() + 5))
            assert played[-1] == row.id


def test_the_next_sentence_glides_to_the_middle(editor, monkeypatch):
    put_cursor(editor, 0, 0)
    QApplication.processEvents()
    monkeypatch.setattr(motion, "enabled", lambda: True)
    seen = []
    editor.verticalScrollBar().valueChanged.connect(
        lambda _: seen.append(editor.card().center().y())
    )
    editor.go_to(editor.rows[2].id)
    until(lambda: not editor._motion.running)
    middle = editor.viewport().height() / 2
    assert len(seen) > 2 and seen[0] > middle + 20  # it started below, where it was
    assert abs(editor.card().center().y() - middle) < 3


def test_no_movement_when_windows_shows_none(app, monkeypatch):
    steps = []
    motion.Motion(app, steps.append, 1000).go(0.0, 1.0)
    assert steps == [1.0]


def test_clicking_a_quiet_sentence_makes_it_current(editor):
    put_cursor(editor, 0, 0)
    QApplication.processEvents()
    row, box = list(editor._others())[-1]
    place = QPoint(PAGE_MARGIN + 4, round(box.top()) + 8)
    QTest.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton, pos=place)
    assert editor.current == row.id and not editor.textCursor().hasSelection()


def test_new_rows_keep_the_cursor_at_the_end_of_the_text(editor):
    from dataclasses import replace

    put_cursor(editor, 2, 99)
    rows = editor.rows
    editor.show_rows([*rows, replace(rows[2], id=99, text="ใหม่", start_ms=30000)])
    assert editor.current == 7 and editor.textCursor().atBlockEnd()
    assert editor.textCursor().block().text() == "ห้าหก"
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    assert cursor.block().userState() == 99


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("accent", ["#0067c0", "#ffb900", "#e81123", "#ffffff", "#000000"])
def test_text_is_readable_with_any_windows_accent(dark, accent):
    theme = make_theme(dark, QColor(accent))
    pairs = [(theme.on_accent, theme.accent), (theme.accent, theme.page)]
    pairs += [(theme.good, theme.good_back), (theme.warn, theme.warn_back)]
    surfaces = (theme.window, theme.panel, theme.page, theme.row, theme.hover)
    pairs += [(ink, back) for ink in (theme.text, theme.muted) for back in surfaces]
    assert {pair: contrast(*pair) for pair in pairs if contrast(*pair) < 4.5} == {}


def test_theme_choice_is_remembered(open_window):
    window = open_window()
    assert window._theme_name == "system"
    window.choose_theme("dark")
    dark = window.theme.page
    window.choose_theme("light")
    assert window.theme.page != dark
    window.choose_theme("dark")
    window.close()
    window = open_window()
    assert window._theme_name == "dark" and window.theme.page == dark
    window.choose_theme("system")


@pytest.mark.parametrize("width", [900, 1500, 1920])
def test_long_text_fits_at_any_window_width(open_window, wav, monkeypatch, width):
    window = open_window()
    window.resize(width, 1000)
    transcribe(window, wav, monkeypatch)
    until(lambda: completed(window))
    editor = window.editor
    put_cursor(editor, len(editor.rows) - 1, 0)
    editor.textCursor().insertText("ประชุม" * 80)
    QApplication.processEvents()
    layout = editor.document().documentLayout()
    assert layout.documentSize().width() <= editor.viewport().width()
    assert editor.horizontalScrollBar().maximum() == 0
    card = editor.card()
    text = layout.blockBoundingRect(editor.document().lastBlock())
    assert card.height() > text.height()  # the card covers all of it


def test_file_name_is_shown_before_transcribing(open_window, wav, monkeypatch):
    window = open_window()
    monkeypatch.setattr(StartDialog, "exec", lambda self: 0)
    window.import_file(wav)
    until(lambda: window.meetings.count() and not window.toast.text())
    assert window.title.text() == wav.stem


def test_split_and_merge_from_the_keyboard(open_window, wav, monkeypatch):
    window = open_window()
    transcribe(window, wav, monkeypatch)
    until(lambda: completed(window) and window.player.ready)
    editor, count = window.editor, len(window.editor.rows)
    old, before = editor.rows[0], editor.toPlainText()
    put_cursor(editor, 0, 0)
    editor.insertPlainText("head 😀tail ")  # not saved yet when Enter is pressed
    put_cursor(editor, 0, len("head ") + 2)
    QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(editor, "zzz")  # held until the new sentences are shown
    until(lambda: len(editor.rows) == count + 1 and not editor.locked)
    assert [r.text for r in editor.rows[:2]] == ["head 😀", f"tail {old.text}"]
    assert editor.current == editor.rows[1].id and editor.textCursor().atBlockStart()
    assert editor.toPlainText().split("\n") == [r.text for r in editor.rows]
    assert editor.rows[1].start_estimated

    QTest.keyClick(editor, Qt.Key.Key_Backspace)
    until(lambda: len(editor.rows) == count and not editor.locked)
    assert editor.rows[0].text == f"head 😀 tail {old.text}"
    assert editor.textCursor().positionInBlock() == len("head ") + 2 + 1
    for left in (count + 1, count, count):
        QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        until(lambda left=left: len(editor.rows) == left and not editor.locked)
    until(lambda: editor.toPlainText() == before)
    assert not open_window.problems


def test_split_needs_text_on_both_sides(editor):
    asked, refused = [], []
    editor.split_wanted.connect(lambda *a: asked.append(a))
    editor.refused.connect(refused.append)
    for position in (0, 99):
        put_cursor(editor, 1, position)
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not asked and len(refused) == 2
    put_cursor(editor, 1, 3)
    editor.split_here()
    assert asked == [(6, "สาม", "สี่")]


def test_rows_can_change_anywhere_in_the_list(editor):
    from dataclasses import replace

    chance = random.Random(3)
    rows = editor.rows
    for number in range(100, 400):
        index = chance.randrange(len(rows) + 1)
        if chance.random() < 0.55:
            fresh = replace(editor.rows[0], id=number, text=f"ประโยค {number}")
            rows = [*rows[:index], fresh, *rows[index:]]
        elif len(rows) > 1:
            rows = rows[:index] + rows[index + chance.randrange(1, 3) :] or rows[:1]
        editor.show_rows(rows)
        document = editor.document()
        assert editor.toPlainText().split("\n") == [r.text for r in rows]
        states = [document.findBlockByNumber(i).userState() for i in range(len(rows))]
        assert states == [r.id for r in rows]


def test_the_window_shows_only_what_the_next_step_needs(open_window, wav, monkeypatch):
    window = open_window()
    assert window.begin.isVisible() and window.begin.objectName() == "primary"
    for hidden in (window.done, window.wave, window.export, window.more, window.job):
        assert not hidden.isVisible()
    transcribe(window, wav, monkeypatch)
    until(lambda: completed(window) and window.player.ready)
    assert window.done.isVisible() and window.wave.isVisible() and not window.job.isVisible()
    assert window.wave._bars.max() > 0.5  # the sound of the sentence is drawn
    window.title.click()
    assert window.list.isVisible() and window.open.isVisible() and window.parts.isVisible()
    window.list.hide()

    played = []
    monkeypatch.setattr(window.player, "play_from", lambda *a: played.append(a[0]))
    rows = window.editor.rows
    window.unsure.click()
    until(lambda: window.editor.rows[0].unsure)
    assert not window.editor.rows[0].reviewed
    assert window.editor.current == rows[1].id and played == [rows[1].start_ms]
    for _ in rows:
        window.done.click()  # quickly; the last one is the sentence left for later
    until(lambda: not any(r.needs_review for r in window.editor.rows))
    assert "ครบ" in window.count.text()
    assert (window.export.objectName(), window.done.objectName()) == ("primary", "outline")


def spoken(window, wav, monkeypatch, people=2):
    monkeypatch.setattr(StartDialog, "exec", lambda self: True)
    monkeypatch.setattr(StartDialog, "people", people)
    window.import_file(wav)
    until(lambda: completed(window) and window.player.ready)


def test_speakers_are_named_once_for_the_whole_transcript(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch)
    until(lambda: window.hint.isVisible())
    assert window.people.text() == "ผู้พูด 2 คน" and window.speaker.text() == "ผู้พูด A"
    played = []
    monkeypatch.setattr(window.player, "play_from", lambda *a: played.append(a))

    def use(dialog):
        first, second = dialog.names
        dialog.listen[first].click()
        assert played and played[-1][1] - played[-1][0] <= 5000
        dialog.names[first].setText("ประธาน")
        QTest.keyClick(dialog.names[first], Qt.Key.Key_Return)
        until(lambda: window.run.speakers[0].name == "ประธาน")
        dialog._join(second, first)
        until(lambda: list(dialog.names) == [first])
        dialog.done(1)
        return 1

    monkeypatch.setattr(PeopleDialog, "exec", use)
    window.people.click()
    until(lambda: window.speaker.text() == "ประธาน")
    assert not window.hint.isVisible() and window.people.text() == "ผู้พูด 1 คน"
    window.undo.click()
    until(lambda: window.people.text() == "ผู้พูด 2 คน")


def test_the_speaker_of_one_sentence(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch)
    rows = window.editor.rows
    first, other = (
        rows[0].id,
        next(r.speaker_id for r in rows if r.speaker_id != rows[0].speaker_id),
    )
    window.editor.go_to(first)
    window._speaker_at(1)
    assert window.speaker.text() == "ผู้พูด B"  # at once
    until(lambda: not window.editor.locked)
    window._reload_sentences()
    until(lambda: window.editor.row(first).speaker_id == other)
    assert window.editor.rows[2].speaker_id != other  # only this one
    window._new_speaker()
    until(lambda: window.speaker.text() == "ผู้พูด C")


def test_separating_speakers_later_asks_before_leaving_checked_text(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch, people=None)
    assert window.people.text() == "แยกผู้พูด" and not window.speaker.isVisible()
    window.done.click()
    asked = []
    answer = False
    monkeypatch.setattr(MainWindow, "confirm", lambda *a: asked.append(a) or answer)
    run = window.run.id
    window.people.click()
    assert asked and window.run.id == run
    answer = True
    monkeypatch.setattr(StartDialog, "people", 2)
    window.people.click()
    until(lambda: window.run and window.run.id != run and completed(window))
    until(lambda: window.speaker.isVisible())


@pytest.mark.parametrize("dark", [False, True])
def test_speaker_colours_are_readable(dark):
    theme = make_theme(dark, QColor("#0067c0"))
    for color in theme.people:
        for back in (theme.window, theme.page, theme.panel):
            assert contrast(color, back) >= 4.5, (color, back)


def test_the_program_opens_what_was_worked_on_last(open_window, wav, tmp_path, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch, people=None)
    other = tmp_path / "other.wav"
    other.write_bytes(wav.read_bytes() + b"\0\0")
    window.import_file(other)
    until(lambda: window.run and window.run.title == "other" and completed(window))
    window.core.start_run(1, "fake", 1, 2).result()  # the older meeting again, with speakers
    until(lambda: window.core.run(3).result().state == "completed")
    assert [m.id for m in window.core.meetings().result()] == [1, 2]
    window.close()
    window = open_window()
    until(lambda: completed(window))
    assert window.run.title == "other"  # shown when the program was closed
    window._memory.remove("meeting")
    window.close()
    window = open_window()
    until(lambda: completed(window))
    assert window.run.id == 3 and window.speaker.isVisibleTo(window)


def test_an_empty_sentence_is_typed_before_it_is_correct(open_window, wav):
    window = open_window()
    parts = [(0, 48000, [TextSpan(0, 3, "")]), (48000, 48000, [TextSpan(3, 6, "")])]
    window.core.import_transcript(wav, "fake", parts).result()
    window._reload_meetings(select=1)
    until(lambda: completed(window))
    first, second = (row.id for row in window.editor.rows)
    window.editor.go_to(first)
    QTest.keyClick(window.editor, Qt.Key.Key_Return)
    assert window.editor.current == first and "พิมพ์ข้อความก่อน" in window.toast.text()
    QTest.keyClicks(window.editor, "abc")
    QTest.keyClick(window.editor, Qt.Key.Key_Return)
    assert window.editor.current == second
    until(lambda: window.core.sentences(1).result()[0].reviewed)
    assert window.core.sentences(1).result()[0].text == "abc"


def test_checking_goes_on_where_it_stopped(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch, people=None)
    window.set_speed(1.5)
    window.done.click()
    window.unsure.click()
    third = window.editor.current
    until(lambda: window.core.sentences(1).result()[1].unsure)
    window.close()
    window = open_window()
    until(lambda: window.editor.rows and window.editor.current == third)
    assert "ประโยคที่ 3" in window.toast.text() and window.speed.text() == "1.5×"


def test_doubtful_sentences_can_be_checked_first(open_window, wav, monkeypatch):
    window = open_window(doubt=0.6)
    spoken(window, wav, monkeypatch, people=None)
    rows = window.editor.rows
    doubtful = [r.id for r in rows if r.doubtful]
    assert 1 < len(doubtful) < len(rows)
    window.doubtful.click()
    for sentence in doubtful:
        assert window.editor.current == sentence and "ไม่มั่นใจ" in window.where.text()
        window.done.click()
    assert "ที่เหลือ" in window.toast.text() and window.doubtful.isHidden()
    window.done.click()  # and now the others in their order
    until(lambda: sum(r.reviewed for r in window.editor.rows) == len(doubtful) + 1)


def test_a_typed_name_survives_a_new_voice_and_a_join(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch)

    def use(dialog):
        first, second = dialog.names
        dialog.show()
        dialog.activateWindow()
        until(lambda: dialog.isActiveWindow())
        dialog.names[second].setFocus()
        dialog.names[second].setText("สมชาย")
        rows = list(window.editor.rows)
        dialog._fill([(s, 1000) for s in window.run.speakers])  # as when a voice arrives
        assert dialog.names[second].text() == "สมชาย"
        dialog.refresh(window.run.speakers, rows, False)
        dialog._named(second)
        until(lambda: window.run.speakers[1].name == "สมชาย")
        dialog._join(second, first)  # onto the one without a name
        until(lambda: list(dialog.names) == [first])
        dialog.done(1)
        return 1

    monkeypatch.setattr(PeopleDialog, "exec", use)
    window.people.click()
    until(lambda: window.speaker.text() == "สมชาย")


def test_a_draft_is_exported_only_after_a_yes(open_window, wav, tmp_path, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch, people=None)
    target = tmp_path / "draft.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    asked, answer = [], False
    monkeypatch.setattr(MainWindow, "confirm", lambda *a: asked.append(a[2]) or answer)
    window.export_text()
    QTest.qWait(200)
    assert "ยังไม่ได้ตรวจ" in asked[0] and not target.exists()
    answer = True
    window.export_text()
    until(lambda: "draft.txt" in window.hint_text.text() and window.hint.isVisible())
    assert target.exists()
    window.hint_later.click()
    assert not window.hint.isVisible()


def test_missing_audio_is_said_once_and_text_can_still_be_edited(open_window, wav, monkeypatch):
    window = open_window()
    spoken(window, wav, monkeypatch, people=None)
    window.close()
    monkeypatch.setattr(jobs, "_CACHE_VERSION", 99)  # as if the copy of the audio is gone
    away = wav.rename(wav.with_name("moved.wav"))
    window = open_window()
    until(lambda: window.hint.isVisible())
    assert "ไม่พบไฟล์เสียง" in window.hint_text.text() and not window.play.isEnabled()
    window.done.click()
    window.done.click()
    until(lambda: sum(r.reviewed for r in window.editor.rows) == 2)
    assert not open_window.problems
    window.import_file(away)
    until(lambda: window.player.ready)
    assert not window.hint.isVisible() and window.play.isEnabled()


def test_a_stopped_run_can_begin_again_with_other_choices(open_window, wav, monkeypatch):
    window = open_window(delay=0.25)
    transcribe(window, wav, monkeypatch)
    until(lambda: window.editor.rows)
    window.work.click()
    until(lambda: window.run.state == "cancelled")
    assert window.again.isVisible()
    window.again.click()
    until(lambda: window.run and window.run.id == 2)


def test_a_long_file_name_does_not_widen_the_window(open_window, wav, monkeypatch):
    window, name = open_window(), "ประชุมคณะกรรมการ" * 5
    spoken(window, wav.rename(wav.with_name(f"{name}.wav")), monkeypatch)
    assert window.title.text() == name
    window.resize(1000, 650)
    QApplication.processEvents()
    assert window.width() < 1200 and window.title.width() < 700  # the name alone needs 1200


def test_enter_in_a_question_changes_nothing(app, monkeypatch):
    chosen = []

    def press_enter(box):
        chosen.append(box.defaultButton().text())
        box.show()
        box.defaultButton().click()

    monkeypatch.setattr(QMessageBox, "exec", press_enter)
    parent = QWidget()
    assert not MainWindow.confirm(parent, "t", "q", "ถอดเสียงใหม่", "เก็บของเดิมไว้")
    assert chosen == ["เก็บของเดิมไว้"]


def test_closing_while_transcribing_asks(open_window, wav, monkeypatch):
    window = open_window(delay=0.25)
    transcribe(window, wav, monkeypatch)
    until(lambda: window.editor.rows)
    monkeypatch.setattr(MainWindow, "confirm", lambda *a: False)
    window.close()
    assert window.isVisible()
    until(lambda: completed(window))
    window.close()  # nothing is lost now, so no question
    assert not window.isVisible()


def test_the_player_seeks_and_stops_at_the_end_of_the_sentence(app):
    player, status, log = Player(), QMediaPlayer.MediaStatus, []
    now = SimpleNamespace(status=status.LoadingMedia, position=0)
    player._player = SimpleNamespace(
        mediaStatus=lambda: now.status,
        position=lambda: now.position,
        setPosition=lambda place: log.append(place),
        play=lambda: log.append("play"),
        pause=lambda: log.append("pause"),
    )
    player.play_from(5000, 7000, 5000)
    assert log == [5000, "play"] and player.position == 5000
    now.status = status.LoadedMedia
    player._on_status(now.status)  # what was set while loading is set again
    assert log[2:] == [5000]
    now.position = 6900
    player._tick()
    assert len(log) == 3
    now.position = 7010
    player._tick()
    assert log[3:] == ["pause", 5000]
