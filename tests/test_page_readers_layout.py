"""L, LV and the cover layout on synthetic photographs of synthetic sibling papers (B9).

The planted controls of v17 §1.3 live here: identical sibling layouts and a set that is not
closed must abstain, never name; and across every clean and degraded trial a wrong name
count must be zero. These prove the mechanics. They say nothing about real papers.
"""

from __future__ import annotations

import numpy as np
import pytest

from lemely.io.page_readers.frame import decode_gray, locate_page, register
from lemely.io.page_readers.layout import read_cover, read_layout, read_position
from lemely.io.page_readers.siblings import SiblingSet
from tests.missing_pages_synth import make_pdf, photograph, render

A = "0625/22/M/J/25"
B = "0625/23/M/J/25"
C = "0625/21/M/J/25"
CODES = {A: 1, B: 2, C: 3}

TRIALS = [
    {"angle": 0.0, "tilt": 0.0},
    {"angle": 5.0, "tilt": 0.03, "ink": "hand"},
    {"angle": -7.0, "tilt": 0.02, "ink": "circles", "blur": 1.6},
    {"angle": 180.0, "tilt": 0.0},
]


@pytest.fixture(scope="module")
def pdfs() -> dict[str, bytes]:
    return {code: make_pdf(code, variant=variant) for code, variant in CODES.items()}


@pytest.fixture(scope="module")
def renders(pdfs) -> dict[str, list[np.ndarray]]:
    return {code: render(data) for code, data in pdfs.items()}


@pytest.fixture(scope="module")
def sibling_set(pdfs) -> SiblingSet:
    return SiblingSet.from_pdfs(pdfs)


def _page(reference: np.ndarray, seed: int, **trial: object) -> np.ndarray:
    gray = decode_gray(photograph(reference, seed=seed, **trial))
    assert gray is not None
    quad = locate_page(gray)
    assert quad is not None
    return register(gray, quad)


def test_lv_names_the_right_paper_and_never_a_wrong_one(sibling_set, renders) -> None:
    named = wrong = total = 0
    for code in (A, B, C):
        for ordinal in (2, 3, 4, 5):
            for i, trial in enumerate(TRIALS):
                total += 1
                read = read_layout(
                    _page(renders[code][ordinal], seed=100 * ordinal + i, **trial), sibling_set
                )
                if read.paper.state == "names":
                    named += 1
                    wrong += read.paper.paper != code
    assert wrong == 0
    assert named / total >= 0.8, f"only {named} of {total} named"


def test_lv_abstains_when_two_siblings_share_a_layout(renders) -> None:
    # B printed on A's layout: the layouts are identical, only the code differs.
    twin = {A: make_pdf(A, variant=1), B: make_pdf(B, variant=1), C: make_pdf(C, variant=3)}
    twins = SiblingSet.from_pdfs(twin)
    for ordinal in (2, 3, 4):
        for i, trial in enumerate(TRIALS[:2]):
            page = _page(renders[A][ordinal], seed=7 * ordinal + i, **trial)
            read = read_layout(page, twins)
            assert read.paper.state == "abstains"
            assert read.match.reason == "indistinct"


def test_lv_abstains_when_the_set_is_not_closed(pdfs, renders) -> None:
    partial = SiblingSet.from_pdfs({A: pdfs[A], B: pdfs[B]}, expected=[A, B, C])
    read = read_layout(_page(renders[A][3], seed=1), partial)
    assert read.paper.state == "abstains" and read.match.reason == "set_not_closed"
    lonely = SiblingSet.from_pdfs({A: pdfs[A]})
    assert read_layout(_page(renders[A][3], seed=1), lonely).paper.state == "abstains"


def test_lv_abstains_on_a_page_that_belongs_to_no_paper_in_the_set(sibling_set) -> None:
    stranger = render(make_pdf("0625/42/O/N/24", variant=77, kind="theory"))
    for ordinal in (2, 3, 4):
        read = read_layout(_page(stranger[ordinal], seed=ordinal), sibling_set)
        assert read.paper.state == "abstains"


def test_lv_never_names_a_page_with_the_footer_hidden_as_another_paper(
    sibling_set, renders
) -> None:
    for code in (A, B, C):
        for ordinal in (2, 4):
            ref = renders[code][ordinal]
            gray = decode_gray(photograph(ref, seed=ordinal, blank_footer=True, angle=3.0))
            assert gray is not None
            quad = locate_page(gray)
            assert quad is not None
            read = read_layout(register(gray, quad), sibling_set)
            assert read.paper.state == "abstains" or read.paper.paper == code


def test_l_reads_the_ordinal_from_layout(sibling_set, renders) -> None:
    correct = wrong = total = 0
    for code in (A, B):
        for ordinal in (2, 3, 4, 5, 6):
            for i, trial in enumerate(TRIALS):
                total += 1
                vote = read_position(
                    _page(renders[code][ordinal - 1], seed=50 * ordinal + i, **trial),
                    sibling_set,
                    code,
                )
                if vote.state == "reads":
                    correct += vote.ordinal == ordinal
                    wrong += vote.ordinal != ordinal
    assert wrong == 0
    assert correct / total >= 0.8


def test_l_abstains_without_a_paper_or_on_the_wrong_paper(sibling_set, renders) -> None:
    page = _page(renders[A][2], seed=3)
    assert read_position(page, sibling_set, None).state == "abstains"
    assert read_position(page, sibling_set, "no/such/paper").state == "abstains"
    assert read_position(page, sibling_set, B).state == "abstains"


def test_l_reports_no_ordinal_for_a_cover(sibling_set, renders) -> None:
    assert read_position(_page(renders[A][0], seed=4), sibling_set, A).state == "abstains"


def test_the_cover_is_a_cover_even_though_sibling_covers_look_alike(sibling_set, renders) -> None:
    for code in (A, B, C):
        assert read_cover(_page(renders[code][0], seed=9), sibling_set)
    assert not any(read_cover(_page(renders[A][o], seed=o), sibling_set) for o in (1, 2, 3, 4, 5))


def test_layout_reading_is_deterministic(sibling_set, renders) -> None:
    page = _page(renders[B][3], seed=21, angle=4.0, tilt=0.02)
    first, second = read_layout(page, sibling_set), read_layout(page, sibling_set)
    assert first == second


def test_two_orientations_naming_different_papers_abstain() -> None:
    from lemely.io.page_readers.layout import _best
    from lemely.io.page_readers.matching import Match

    up = Match("A#3", "A", "named", recall=0.9, margin=0.6)
    down = Match("B#3", "B", "named", recall=0.8, margin=0.6)
    assert _best([up, down]).key is None
    assert _best([up, down]).reason == "orientation_conflict"
    same = Match("A#5", "A", "named", recall=0.95, margin=0.6)
    assert _best([up, same]).key == "A#5"  # one paper, the stronger read
    assert _best([up, Match(None, None, "weak_match")]).key == "A#3"


def test_lv_abstains_on_a_lone_paper_because_layout_has_nothing_to_choose_between(renders) -> None:
    lone = SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}, expected=[A], lone=True)
    assert lone.closed
    page = _page(renders[A][2], 1)
    read = read_layout(page, lone)
    assert read.paper.paper is None and read.match.reason == "lone_paper"
    # the same page against the full three-paper set is named: the abstention is about the set
    assert (
        read_layout(
            page, SiblingSet.from_pdfs({c: make_pdf(c, variant=v) for c, v in CODES.items()})
        ).paper.paper
        == A
    )


def test_a_lone_set_still_reads_covers_and_positions_within_its_paper(renders) -> None:
    lone = SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}, expected=[A], lone=True)
    assert read_cover(_page(renders[A][0], 2), lone)
    assert not read_cover(_page(renders[A][3], 3), lone)
    assert read_position(_page(renders[A][3], 4), lone, A).ordinal == 4
