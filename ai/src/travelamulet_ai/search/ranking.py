"""Merge lists of passages, and turn passages into places."""

from collections.abc import Sequence
from dataclasses import dataclass

# How fast a rank loses value when lists are merged. 60 is the usual value.
RRF_K = 60


@dataclass(frozen=True, slots=True)
class ScoredPassage:
    id: str
    place_id: str
    score: float


@dataclass(frozen=True, slots=True)
class ScoredPlace:
    id: str
    score: float
    passages: list[ScoredPassage]


def fuse(lists: Sequence[Sequence[ScoredPassage]]) -> list[ScoredPassage]:
    """Reciprocal rank fusion: a passage's score is the sum of 1 / (k + rank) over the lists.

    It needs ranks only, so the scores of word search and vector search need no common scale.
    """
    scores: dict[str, float] = {}
    place_of: dict[str, str] = {}
    for passages in lists:
        for rank, passage in enumerate(passages, start=1):
            scores[passage.id] = scores.get(passage.id, 0) + 1 / (RRF_K + rank)
            place_of[passage.id] = passage.place_id
    merged = [ScoredPassage(key, place_of[key], score) for key, score in scores.items()]
    return sorted(merged, key=lambda passage: (-passage.score, passage.id))


def group_by_place(passages: Sequence[ScoredPassage]) -> list[ScoredPlace]:
    """Rank places by their best passage. `passages` is best first."""
    grouped: dict[str, list[ScoredPassage]] = {}
    for passage in passages:
        grouped.setdefault(passage.place_id, []).append(passage)
    return [ScoredPlace(key, found[0].score, found) for key, found in grouped.items()]
