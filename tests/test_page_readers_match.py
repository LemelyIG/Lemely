"""The shared vote: name a candidate only when the photo separates it from every rival (B9).

Arrays here are tiny and hand-made so each refusal is traceable to one rule: a weak match,
rivals that cannot be told apart, a weak margin, or too little evidence on either side.
"""

from __future__ import annotations

import numpy as np
import pytest

from lemely.io.page_readers.matching import Template, vote

SHAPE = (120, 80)


def _bars(*rows: int, thickness: int = 2, x0: int = 6, x1: int = 74) -> np.ndarray:
    ink = np.zeros(SHAPE, dtype=bool)
    for r in rows:
        ink[r : r + thickness, x0:x1] = True
    return ink


COMMON = _bars(4, 10, 114)
A = COMMON | _bars(24, 40, 56, 72)  # four unique rules
B = COMMON | _bars(32, 48, 64, 80)  # four others, more than the tolerance away
TEMPLATES = (Template("A", 0, 0, A), Template("B", 0, 0, B))


def test_the_matching_candidate_is_named() -> None:
    match = vote(A, TEMPLATES)
    assert (match.key, match.reason) == ("A", "named")
    assert vote(B, TEMPLATES).key == "B"


def test_extra_ink_on_the_page_does_not_change_the_answer() -> None:
    rng = np.random.default_rng(1)
    for _ in range(8):
        photo = A.copy()
        ys, xs = rng.integers(0, 120, 40), rng.integers(0, 80, 40)
        photo[ys, xs] = True
        assert vote(photo, TEMPLATES).key == "A"


def test_a_small_misregistration_is_tolerated() -> None:
    shifted = np.roll(np.roll(A, 2, axis=0), -2, axis=1)
    assert vote(shifted, TEMPLATES).key == "A"


def test_a_photo_that_matches_nothing_abstains() -> None:
    match = vote(np.zeros(SHAPE, dtype=bool), TEMPLATES)
    assert match.key is None and match.reason == "weak_match"
    other = _bars(14, 30, 50, 90)
    assert vote(other, TEMPLATES).key is None


def test_identical_candidates_cannot_be_told_apart() -> None:
    twins = (Template("A", 0, 0, A), Template("B", 0, 0, A.copy()))
    match = vote(A, twins)
    assert match.key is None and match.reason == "indistinct"


def test_candidates_differing_by_less_than_the_evidence_floor_abstain() -> None:
    nearly = A.copy()
    nearly[72:74, 6:10] = False  # a few cells of difference only
    match = vote(A, (Template("A", 0, 0, A), Template("B", 0, 0, nearly)))
    assert match.key is None and match.reason == "indistinct"


def test_a_candidate_inside_another_has_no_evidence_on_one_side() -> None:
    inside = (Template("big", 0, 0, A | B), Template("small", 0, 0, A))
    match = vote(A | B, inside)
    assert match.key is None and match.reason == "indistinct"


def test_a_photo_that_fits_both_rivals_has_no_margin() -> None:
    both = A | B
    match = vote(both, TEMPLATES)
    assert match.key is None and match.reason == "weak_margin"


def test_handwriting_over_a_rival_never_flips_the_answer() -> None:
    # The student writes across the cells only B prints; the photo still shows A's print.
    for seed in range(12):
        rng = np.random.default_rng(seed)
        photo = A.copy()
        for row in rng.choice([32, 48, 64, 80], size=int(rng.integers(1, 5)), replace=False):
            photo[row : row + 2, 6:74] = True
        match = vote(photo, TEMPLATES)
        assert match.key in (None, "A")


def test_an_empty_template_is_never_named() -> None:
    blank = np.zeros(SHAPE, dtype=bool)
    match = vote(A, (Template("A", 0, 0, A), Template("blank", 0, 0, blank)))
    assert match.key != "blank"


def test_templates_in_the_same_group_are_not_rivals() -> None:
    # LV compares papers, not pages: two pages of one paper never contest each other.
    templates = (Template("A1", 0, 0, A), Template("A2", 0, 0, A | _bars(50)))
    groups = {"A1": "A", "A2": "A"}
    match = vote(A, templates, groups=groups)
    assert match.key in ("A1", "A2") and match.group == "A"


def test_templates_placed_apart_are_compared_on_a_shared_canvas() -> None:
    small_a = np.zeros((6, 24), dtype=bool)
    small_a[1:3, 2:22] = True
    small_b = np.zeros((6, 24), dtype=bool)
    small_b[3:5, 2:22] = True
    photo = np.zeros(SHAPE, dtype=bool)
    photo[31:33, 12:32] = True  # A's rule, at A's place
    templates = (Template("A", 30, 10, small_a), Template("B", 30, 50, small_b))
    match = vote(photo, templates)
    assert match.key == "A"


def test_the_vote_is_deterministic_and_never_mutates_its_inputs() -> None:
    photo = A.copy()
    snapshot = photo.copy()
    first, second = vote(photo, TEMPLATES), vote(photo, TEMPLATES)
    assert first == second
    assert (photo == snapshot).all()


@pytest.mark.parametrize("bad", [np.zeros((5, 5), dtype=bool)])
def test_a_photo_smaller_than_a_template_abstains(bad) -> None:
    match = vote(bad, TEMPLATES)
    assert match.key is None


def test_a_photo_showing_only_part_of_the_page_abstains() -> None:
    # The identifying rules of A are all there, but none of the structure around them.
    partial = A & ~COMMON
    match = vote(partial, TEMPLATES)
    assert match.key is None and match.reason == "weak_match"


def test_a_photo_showing_only_some_of_the_identifying_ink_abstains() -> None:
    half = COMMON | _bars(24, 40)  # two of A's four own rules
    match = vote(half, TEMPLATES)
    assert match.key is None and match.reason == "weak_match"


def test_a_template_with_almost_no_ink_is_never_a_candidate() -> None:
    tiny = np.zeros(SHAPE, dtype=bool)
    tiny[100, 10:40] = True  # 30 cells: below the evidence floor
    match = vote(tiny, (Template("A", 0, 0, A), Template("tiny", 0, 0, tiny)))
    assert match.key is None
