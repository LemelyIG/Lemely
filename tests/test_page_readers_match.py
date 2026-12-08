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


# --- thin, soft_overlap, glyph_vote and code_vote on crafted strokes -------------------

from lemely.io.page_readers.matching import (  # noqa: E402
    code_vote,
    glyph_vote,
    soft_overlap,
    thin,
)


def _canvas(h: int = 60, w: int = 120) -> np.ndarray:
    return np.zeros((h, w), dtype=bool)


def _hline(canvas: np.ndarray, row: int, x0: int, x1: int) -> np.ndarray:
    out = canvas.copy()
    out[row, x0 : x1 + 1] = True
    return out


def _vline(canvas: np.ndarray, col: int, y0: int, y1: int) -> np.ndarray:
    out = canvas.copy()
    out[y0 : y1 + 1, col] = True
    return out


def test_thin_reduces_a_thick_bar_to_its_centre_line_and_keeps_its_length() -> None:
    bar = _canvas(20, 60)
    bar[8:13, 5:55] = True  # five pixels thick, fifty long
    line = thin(bar)
    assert 40 <= int(line.sum()) <= 55
    assert line.sum(axis=0).max() == 1  # one pixel high everywhere
    assert (line & ~bar).sum() == 0
    assert thin(line).tolist() == line.tolist()  # a centre line stays as it is
    assert thin(_canvas(5, 5)).sum() == 0


def test_soft_overlap_is_one_for_the_same_mark_and_zero_for_an_empty_or_distant_one() -> None:
    mark = _vline(_canvas(30, 30), 10, 3, 25)
    assert soft_overlap(mark, mark) == 1.0
    assert soft_overlap(mark, _canvas(30, 30)) == 0.0
    assert soft_overlap(mark, _vline(_canvas(30, 30), 25, 3, 25)) == 0.0
    near = _vline(_canvas(30, 30), 11, 3, 25)
    assert soft_overlap(mark, near, radius=1) == 1.0
    assert soft_overlap(mark, near, radius=0) == 0.0


GLYPHS = {
    "T": lambda: _hline(_vline(_canvas(40, 30), 14, 2, 36), 2, 4, 24),
    "L": lambda: _hline(_vline(_canvas(40, 30), 6, 2, 36), 36, 6, 24),
    "H": lambda: _vline(_hline(_vline(_canvas(40, 30), 6, 2, 36), 19, 6, 24), 24, 2, 36),
}


def _placed(name: str, *, others: tuple[str, ...] = (), keep: float = 1.0) -> np.ndarray:
    photo = np.zeros((70, 70), dtype=bool)
    for glyph in (name, *others):
        photo[10:50, 20:50] |= GLYPHS[glyph]()
    if keep < 1.0:
        ys, _ = np.nonzero(photo)
        photo[: int(np.quantile(ys, 1 - keep)), :] = False
    return photo


def _glyph_templates() -> list[Template]:
    return [Template(k, 10, 20, make()) for k, make in GLYPHS.items()]


def test_glyph_vote_names_the_glyph_the_photo_shows() -> None:
    for name in GLYPHS:
        match = glyph_vote(_placed(name), _glyph_templates())
        assert (match.key, match.reason) == (name, "named")


def test_glyph_vote_abstains_when_only_a_fragment_of_the_glyph_shows() -> None:
    match = glyph_vote(_placed("T", keep=0.2), _glyph_templates())
    assert match.key is None and match.reason == "weak_match"


def test_glyph_vote_abstains_when_two_glyphs_are_equally_present() -> None:
    match = glyph_vote(_placed("L", others=("T",)), _glyph_templates())
    assert match.key is None and match.reason == "weak_margin"


def test_glyph_vote_abstains_on_an_empty_page_and_never_mutates_its_input() -> None:
    assert glyph_vote(np.zeros((70, 70), dtype=bool), _glyph_templates()).key is None
    photo = _placed("H")
    snapshot = photo.copy()
    glyph_vote(photo, _glyph_templates())
    assert (photo == snapshot).all()


def _code(shared_lines: tuple[int, ...], own_col: int, own_len: int = 29) -> np.ndarray:
    plane = _canvas(50, 120)
    for row in shared_lines:
        plane = _hline(plane, row, 5, 64)
    return _vline(plane, own_col, 8, 8 + own_len - 1)


ONE = (4,)
THREE = (4, 20, 44)
CODES = ("a", "b", "c")
COLS = {"a": 80, "b": 95, "c": 110}


def _code_templates(shared=ONE, own_len: int = 29, only=CODES) -> list[Template]:
    return [Template(k, 0, 0, _code(shared, COLS[k], own_len)) for k in only]


def test_code_vote_names_the_code_whose_own_strokes_are_there() -> None:
    for key in CODES:
        match = code_vote(_code(ONE, COLS[key]), _code_templates())
        assert (match.key, match.reason) == (key, "named")


def test_code_vote_abstains_when_the_codes_have_too_little_ink_of_their_own() -> None:
    # One candidate differs by 20 cells only: at this resolution it cannot be told apart.
    templates = [*_code_templates(only=("a",)), Template("d", 0, 0, _code(ONE, 95, own_len=20))]
    match = code_vote(_code(ONE, 80), templates)
    assert match.key is None and match.reason == "indistinct"


def test_code_vote_abstains_when_the_shared_print_is_not_there_to_align_on() -> None:
    match = code_vote(_vline(_canvas(50, 120), 80, 8, 36), _code_templates())
    assert match.key is None and match.reason == "weak_match"


def test_code_vote_abstains_when_half_of_the_codes_own_strokes_are_missing() -> None:
    half = _hline(_vline(_canvas(50, 120), 80, 8, 21), 4, 5, 64)  # 14 of 29 own cells
    match = code_vote(half, _code_templates())
    assert match.key is None and match.reason == "weak_match"


def test_code_vote_abstains_when_the_whole_code_is_not_all_there() -> None:
    # Its own strokes and about 55% of the shared print: a near-miss that resembles a.
    near_miss = _hline(_vline(_canvas(50, 120), 80, 8, 36), 4, 5, 36)
    match = code_vote(near_miss, _code_templates())
    assert match.key is None and match.reason == "weak_whole"


def test_code_vote_abstains_when_shared_print_swamps_the_difference() -> None:
    # Candidates differing by one stroke among lots of shared print: no safe name.
    match = code_vote(_code(THREE, 80), _code_templates(shared=THREE))
    assert match.key is None and match.reason == "weak_whole"


def test_code_vote_abstains_when_two_candidates_own_strokes_are_both_there() -> None:
    both = _vline(_code(ONE, 80), 95, 8, 36)
    match = code_vote(both, _code_templates())
    assert match.key is None and match.reason in ("weak_margin", "weak_whole")
