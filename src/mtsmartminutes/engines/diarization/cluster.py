"""Groups voice prints by person, with numpy only."""

from __future__ import annotations

import numpy as np

MOST = 10  # the most people counted without being told how many there are
_SAME_VOICE = 0.73  # measured: one person cut in two 0.77 or more, two people 0.69 or less
LONG = 3.0  # seconds of speech that make a dependable print
MOST_PRINTS = 1500  # keeps the time of a very long meeting short
_CLEAR = 0.15  # how much closer the chosen person must be than the next one


def unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.maximum(np.linalg.norm(rows, axis=-1, keepdims=True), 1e-9)


def centred(prints: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Without what all prints share: one room and one microphone make every voice alike."""
    prints = unit(prints)
    return unit(prints - np.average(prints, axis=0, weights=weights))


def _spectrum(prints: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    alike = prints @ prints.T
    count = len(alike)
    near = min(count, max(10, count // 20))
    rows = np.arange(count)[:, None]
    best = np.argpartition(-alike, near - 1, axis=1)[:, :near]
    graph = np.zeros_like(alike)
    graph[rows, best] = np.maximum(alike[rows, best], 0)
    graph = (graph + graph.T) / 2
    degree = np.sqrt(np.maximum(graph.sum(1), 1e-9))
    return np.linalg.eigh(np.eye(count) - graph / degree[:, None] / degree[None])


def _k_means(points: np.ndarray, weights: np.ndarray, count: int) -> np.ndarray:
    best, labels = -np.inf, np.zeros(len(points), int)
    for seed in range(20):
        rng = np.random.default_rng(seed)  # the same answer every time
        centres = points[[rng.choice(len(points), p=weights / weights.sum())]]
        while len(centres) < count:
            far = np.maximum(1 - (points @ centres.T).max(1), 1e-9) * weights
            chosen = rng.choice(len(points), p=far / far.sum())
            centres = np.vstack([centres, points[chosen]])
        for _ in range(40):
            mine = (points @ centres.T).argmax(1)
            for i in range(count):
                if (mine == i).any():
                    centres[i] = unit(weights[mine == i] @ points[mine == i])
        score = float((points @ centres.T).max(1) @ weights)
        if score > best:
            best, labels = score, (points @ centres.T).argmax(1)
    return labels


def group(prints: np.ndarray, seconds: np.ndarray, people: int = 0) -> np.ndarray:
    """A number for the person of every print; `people` is 0 when nobody knows."""
    if people == 1 or len(prints) < 3:
        return np.zeros(len(prints), int)
    weights = np.sqrt(seconds)
    values, vectors = _spectrum(centred(prints, seconds))
    count = min(people, len(prints))
    if not people:
        most = min(MOST, len(values) - 1)
        count = int(np.argmax(np.diff(values[: most + 1])[1:])) + 2
    labels = _k_means(unit(vectors[:, :count]), weights, count)
    while not people and labels.max() > 0:  # one voice divided in two is one person
        found = np.unique(labels)
        centres = np.array([unit(seconds[labels == i] @ unit(prints[labels == i])) for i in found])
        alike = np.triu(centres @ centres.T, 1)
        one, two = np.unravel_index(alike.argmax(), alike.shape)
        if alike[one, two] <= _SAME_VOICE:
            break
        labels[labels == found[two]] = found[one]
    return np.unique(labels, return_inverse=True)[1]


def assign(
    prints: np.ndarray, seconds: np.ndarray, people: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    """The person of every print, the one who speaks most first, and whether that is certain."""
    order = np.argsort(-seconds)
    long = order[seconds[order] >= LONG][:MOST_PRINTS]
    if len(long) < 10:  # a short recording: use what there is
        long = order[: max(10, len(long))]
    labels = group(prints[long], seconds[long], people)
    count = labels.max() + 1
    everyone = unit(prints)
    if count > 1:
        everyone = unit(everyone - np.average(unit(prints[long]), axis=0, weights=seconds[long]))
    centres = np.array(
        [unit(seconds[long][labels == i] @ everyone[long][labels == i]) for i in range(count)]
    )
    alike = everyone @ centres.T
    mine = alike.argmax(1)
    mine[long] = labels
    certain = np.ones(len(prints), bool)
    if count > 1:
        others = alike.copy()
        others[np.arange(len(prints)), mine] = -1
        certain = alike[np.arange(len(prints)), mine] - others.max(1) >= _CLEAR
    certain &= seconds >= 0.7
    talk = np.array([seconds[mine == i].sum() for i in range(count)])
    rank = np.empty(count, int)
    rank[np.argsort(-talk, kind="stable")] = np.arange(count)
    return rank[mine], certain
