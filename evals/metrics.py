"""Scores for a ranked list of places against graded labels. Standard library only.

A result is a match in one of two ways, and the two are never mixed:

- strict: the result is the labelled article.
- family: the result is the labelled article, its direct parent, or its direct child.
"""

import math
import random
from collections.abc import Callable, Mapping, Sequence

CUT = 10
DEEP_CUT = 20
RESAMPLES = 10_000
SEED = 20261223

# Which labelled places a result stands for, itself first.
Family = Callable[[str], Sequence[str]]


def strict(title: str) -> Sequence[str]:
    return (title,)


def family_of(parents: Mapping[str, str | None]) -> Family:
    """Match a place to itself, its parent, and its children, from a title-to-parent mapping."""
    children: dict[str, list[str]] = {}
    for title, parent in parents.items():
        if parent:
            children.setdefault(parent, []).append(title)

    def family(title: str) -> Sequence[str]:
        parent = parents.get(title)
        return (title, *([parent] if parent else []), *children.get(title, []))

    return family


def gains(results: Sequence[str], grades: Mapping[str, int], family: Family) -> list[int]:
    """The grade each result earns. A label is used once, so two districts of a labelled city
    do not count twice. A result takes its own label if it has one, and else the best one left."""
    left = {title: grade for title, grade in grades.items() if grade > 0}
    own = set(results) & left.keys()
    earned = []
    for title in results:
        if title in left:
            earned.append(left.pop(title))
            continue
        # Leave a label to the result that names it exactly, even if that one ranks lower.
        candidates = [t for t in family(title) if t in left and t not in own]
        best = max(candidates, key=lambda t: left[t], default=None)
        earned.append(left.pop(best) if best else 0)
    return earned


def score(
    results: Sequence[str], grades: Mapping[str, int], family: Family = strict
) -> dict[str, float]:
    """Every metric for one question. `results` is best first, without repeats."""
    relevant = sorted((grade for grade in grades.values() if grade > 0), reverse=True)
    if not relevant:
        raise ValueError("a question without a labelled place cannot be scored")
    earned = gains(results[:DEEP_CUT], grades, family)
    first = next((rank for rank, grade in enumerate(earned, start=1) if grade), None)
    return {
        "hit_10": float(any(earned[:CUT])),
        "recall_10": sum(grade > 0 for grade in earned[:CUT]) / len(relevant),
        "recall_20": sum(grade > 0 for grade in earned) / len(relevant),
        "ndcg_10": _dcg(earned[:CUT]) / _dcg(relevant[:CUT]),
        "mrr": 1 / first if first else 0.0,
    }


def _dcg(grades: Sequence[int]) -> float:
    return sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, start=1))


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def interval(values: Sequence[float], seed: int = SEED) -> tuple[float, float]:
    """A 95% bootstrap interval of the mean: how far it could move with other questions."""
    generator = random.Random(seed)  # noqa: S311 - not a secret; the seed makes runs equal.
    means = sorted(mean(generator.choices(values, k=len(values))) for _ in range(RESAMPLES))
    return means[int(RESAMPLES * 0.025)], means[int(RESAMPLES * 0.975)]
