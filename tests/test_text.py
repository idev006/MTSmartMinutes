import pytest

from mtsmartminutes.core.contracts import TextSpan
from mtsmartminutes.core.text import clean, group_spans, score


def test_cer_matches_hand_count():
    # กขคง -> กขจงฉ: ค replaced, ฉ inserted; 2 errors over 4 characters
    result = score("กขคง", "กขจงฉ")
    assert (result.substitutions, result.deletions, result.insertions) == (1, 0, 1)
    assert result.cer == pytest.approx(0.5)
    assert score("กขคง", "กข").deletions == 2


def test_cer_ignores_spacing_punctuation_case_and_digit_style():
    assert score("มติ ที่ ๑๒: Budget.", "มติที่12budget").cer == 0


def test_cer_counts_a_wrong_tone_mark():
    assert score("ใกล้", "ใกล").deletions == 1


def test_empty_reference_is_rejected():
    with pytest.raises(ValueError):
        score(" ", "ก")


def test_split_sara_am_is_joined():
    assert clean("ท\u0e4d\u0e32") == "ทำ"
    assert clean("งบ ๑๒๐,๐๐๐ บาท") == "งบ 120,000 บาท"


def test_spans_are_grouped_at_pauses_without_losing_text():
    spans = [TextSpan(0, 1, "ก"), TextSpan(1.1, 2, "ข"), TextSpan(3, 4, "ค")]
    assert group_spans(spans) == [TextSpan(0, 2, "กข"), TextSpan(3, 4, "ค")]


def test_long_speech_without_pauses_is_broken_up():
    groups = group_spans([TextSpan(i, i + 1, "ก") for i in range(40)])
    assert "".join(g.text for g in groups) == "ก" * 40
    assert all(g.end - g.start <= 15 for g in groups)


def test_long_speech_is_broken_at_its_widest_gap():
    spans = [TextSpan(i, i + (0.7 if i == 11 else 0.95), "ก") for i in range(20)]
    assert [g.start for g in group_spans(spans)] == [0, 12]
