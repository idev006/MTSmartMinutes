"""Thai text clean-up, utterance grouping and accuracy scoring."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from rapidfuzz.distance import Levenshtein

from .contracts import TextSpan

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")


def clean(text: str) -> str:
    """Join a split sara am (U+0E4D U+0E32) so that search finds the word; use digits 0-9."""
    return text.replace("\u0e4d\u0e32", "\u0e33").translate(_THAI_DIGITS).strip()


def normalize_for_scoring(text: str) -> str:
    """Keep letters, marks and digits only; spacing and punctuation are not scored."""
    text = clean(unicodedata.normalize("NFC", text)).lower()
    return "".join(c for c in text if unicodedata.category(c)[0] in "LMN")


def difference(one: str, other: str) -> float:
    """0 for the same letters, 1 for nothing in common."""
    return Levenshtein.normalized_distance(normalize_for_scoring(one), normalize_for_scoring(other))


@dataclass(frozen=True)
class CerResult:
    reference_chars: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def cer(self) -> float:
        return (self.substitutions + self.deletions + self.insertions) / self.reference_chars


def score(reference: str, hypothesis: str) -> CerResult:
    ref, hyp = normalize_for_scoring(reference), normalize_for_scoring(hypothesis)
    if not ref:
        raise ValueError("reference text is empty")
    ops = [op.tag for op in Levenshtein.editops(ref, hyp)]
    return CerResult(len(ref), ops.count("replace"), ops.count("delete"), ops.count("insert"))


def group_spans(
    spans: list[TextSpan], max_gap: float = 0.5, max_duration: float = 15.0
) -> list[TextSpan]:
    """Join syllable or word spans into utterances, breaking at pauses."""
    groups: list[list[TextSpan]] = []
    for span in spans:
        if groups and span.start - groups[-1][-1].end < max_gap:
            groups[-1].append(span)
        else:
            groups.append([span])
    parts = [part for group in groups for part in _break_up(group, max_duration)]
    joined = (
        TextSpan(
            p[0].start,
            p[-1].end,
            clean("".join(s.text for s in p)),
            max((s.doubt for s in p if s.doubt is not None), default=None),
        )
        for p in parts
    )
    return [u for u in joined if u.text]


def _break_up(group: list[TextSpan], max_duration: float) -> list[list[TextSpan]]:
    """Halve speech without pauses at its widest gap, so that words stay whole if possible."""
    if len(group) < 2 or group[-1].end - group[0].start <= max_duration:
        return [group]
    middle = (group[0].start + group[-1].end) / 2

    def preference(i: int) -> tuple[float, float]:
        gap = round(group[i].start - group[i - 1].end, 3)
        return gap, -abs(group[i].start - middle)

    cut = max(range(1, len(group)), key=preference)
    return _break_up(group[:cut], max_duration) + _break_up(group[cut:], max_duration)
