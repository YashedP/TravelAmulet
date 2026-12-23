import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import metrics

GRADES = {"Kalymnos": 2, "Leonidio": 1}
PARENTS = {
    "Kalymnos": "Dodecanese",
    "Masouri": "Kalymnos",
    "Pothia": "Kalymnos",
    "Leonidio": "Peloponnese",
    "Dodecanese": "Greece",
}


def test_strict_scores():
    score = metrics.score(["Athens", "Leonidio", "Kalymnos"], GRADES)
    assert score["hit_10"] == 1
    assert score["recall_10"] == 1
    assert score["mrr"] == 0.5
    ideal = 3 + 1 / math.log2(3)
    assert score["ndcg_10"] == pytest.approx((1 / math.log2(3) + 3 / 2) / ideal)
    assert metrics.score(["Kalymnos", "Leonidio"], GRADES)["ndcg_10"] == 1


def test_only_the_first_places_count():
    late = [f"Place {n}" for n in range(12)] + ["Kalymnos"]
    score = metrics.score(late, GRADES)
    assert (score["hit_10"], score["recall_10"], score["recall_20"]) == (0, 0, 0.5)
    assert score["mrr"] == pytest.approx(1 / 13)
    assert metrics.score([], GRADES)["hit_10"] == 0


def test_a_grade_of_zero_is_no_label():
    assert metrics.score(["Athens"], {**GRADES, "Athens": 0})["hit_10"] == 0
    with pytest.raises(ValueError, match="without a labelled place"):
        metrics.score(["Athens"], {"Athens": 0})


def test_family_accepts_a_direct_parent_or_child():
    family = metrics.family_of(PARENTS)
    assert metrics.score(["Masouri"], GRADES)["hit_10"] == 0
    assert metrics.score(["Masouri"], GRADES, family)["hit_10"] == 1
    assert metrics.score(["Dodecanese"], GRADES, family)["hit_10"] == 1
    # Two steps away is not family.
    assert metrics.score(["Greece"], GRADES, family)["hit_10"] == 0


def test_a_label_counts_once():
    family = metrics.family_of(PARENTS)
    assert metrics.gains(["Masouri", "Pothia"], GRADES, family) == [2, 0]
    # The exact article keeps its label, although a relative ranks higher.
    assert metrics.gains(["Masouri", "Kalymnos"], GRADES, family) == [0, 2]


def test_the_interval_holds_the_mean_and_repeats():
    values = [0.0] * 30 + [1.0] * 70
    low, high = metrics.interval(values)
    assert low < 0.7 < high
    assert 0.15 < high - low < 0.22
    assert metrics.interval(values) == (low, high)
