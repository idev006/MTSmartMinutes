"""Documentation is a single source of truth: no dead links, no duplicate or unknown IDs."""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "doc"
HISTORY = {"design-brief.md"}
CURRENT = [ROOT / "README.md", *(p for p in DOC.glob("*.md") if p.name not in HISTORY)]

ID = r"(?:UC|FR|NFR|T|M|R|K|D)-\d+"
OWNERS = {
    "UC": "01-requirements.md",
    "FR": "01-requirements.md",
    "NFR": "01-requirements.md",
    "T": "04-test-strategy.md",
    "M": "05-project-plan.md",
    "R": "05-project-plan.md",
    "K": "06-kanban.md",
    "D": "decisions.md",
}
# A bold ID that starts a table row, a list item or a heading; decisions use plain headings.
DECLARATION = re.compile(rf"^(?:(?:\| *|[-*] +|#+ +)\*\*({ID})\*\*|#+ +(D-\d+)\b)", re.M)


def _text(path):
    return re.sub(r"`[^`\n]*`", "", path.read_text(encoding="utf-8"))


def _declared():
    return [
        (match[1] or match[2], path.name)
        for path in CURRENT
        for match in DECLARATION.finditer(_text(path))
    ]


def test_links_point_to_files():
    broken = []
    for path in CURRENT:
        for target in re.findall(r"\]\(([^)\s]+)\)", _text(path)):
            if "://" in target or target.startswith("#"):
                continue
            if not (path.parent / target.split("#")[0]).exists():
                broken.append(f"{path.name}: {target}")
    assert not broken


def test_ids_are_declared_once_and_by_their_owner():
    declared = _declared()
    repeated = [name for name, count in Counter(i for i, _ in declared).items() if count > 1]
    assert not repeated
    assert not [(i, file) for i, file in declared if OWNERS[i.split("-")[0]] != file]


def test_referenced_ids_exist():
    declared = {i for i, _ in _declared()}
    unknown = {
        f"{path.name}: {i}"
        for path in CURRENT
        for i in re.findall(rf"(?<![\w-]){ID}(?![\w-])", _text(path))
        if i not in declared
    }
    assert not unknown
