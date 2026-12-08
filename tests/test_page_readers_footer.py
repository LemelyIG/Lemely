"""N (printed page number) and P (printed paper code) on synthetic footers (B9).

P is shown on two sets. ``sibling_set`` has codes one digit apart, the hard case: at this
resolution the digits cannot be told apart, so P must abstain and must never name the wrong
one. ``far_set`` has codes that differ in several characters, where P can read. Abstaining on
a hidden, missing or foreign footer is the correct answer everywhere. These prove the
mechanics, not accuracy on real photographs.
"""

from __future__ import annotations

import numpy as np
import pytest

from lemely.io.page_readers.footer import read_code, read_number
from lemely.io.page_readers.frame import FOOT_SCALE, decode_gray, locate_page, register
from lemely.io.page_readers.siblings import SiblingSet
from tests.missing_pages_synth import make_pdf, photograph, render

A = "0625/22/M/J/25"
B = "0625/23/M/J/25"
C = "0625/21/M/J/25"
BIG = (2400, 3200)

TRIALS = [
    {"angle": 0.0, "tilt": 0.0},
    {"angle": 4.0, "tilt": 0.02, "ink": "hand"},
    {"angle": -6.0, "tilt": 0.03, "blur": 1.4},
    {"angle": 180.0, "tilt": 0.0},
]


@pytest.fixture(scope="module")
def pdfs() -> dict[str, bytes]:
    return {code: make_pdf(code, variant=1) for code in (A, B, C)}  # one layout, three codes


@pytest.fixture(scope="module")
def renders(pdfs) -> dict[str, list[np.ndarray]]:
    return {code: render(data) for code, data in pdfs.items()}


@pytest.fixture(scope="module")
def sibling_set(pdfs) -> SiblingSet:
    return SiblingSet.from_pdfs(pdfs)


def _page(reference: np.ndarray, seed: int, **trial: object) -> np.ndarray:
    gray = decode_gray(photograph(reference, seed=seed, out_size=BIG, **trial))
    assert gray is not None
    quad = locate_page(gray)
    assert quad is not None
    return register(gray, quad, scale=FOOT_SCALE)


FAR = ["0625/22/M/J/25", "0580/41/O/N/24", "9709/32/F/M/23"]


@pytest.fixture(scope="module")
def far_pdfs() -> dict[str, bytes]:
    return {code: make_pdf(code, variant=1) for code in FAR}


@pytest.fixture(scope="module")
def far_renders(far_pdfs) -> dict[str, list[np.ndarray]]:
    return {code: render(data) for code, data in far_pdfs.items()}


@pytest.fixture(scope="module")
def far_set(far_pdfs) -> SiblingSet:
    return SiblingSet.from_pdfs(far_pdfs)


def test_p_names_a_code_that_differs_in_several_characters_and_never_another(
    far_set, far_renders
) -> None:
    named = wrong = total = 0
    for code in FAR:
        for ordinal in (2, 3, 4):
            for i, trial in enumerate(TRIALS):
                total += 1
                page = _page(far_renders[code][ordinal], seed=10 * ordinal + i, **trial)
                vote = read_code(page, far_set)
                if vote.state == "names":
                    named += 1
                    wrong += vote.paper != code
    assert wrong == 0
    assert named / total >= 0.5, f"only {named} of {total} named"


def test_p_abstains_between_codes_one_digit_apart_and_is_never_wrong(sibling_set, renders) -> None:
    named = wrong = 0
    for code in (A, B, C):
        for i, trial in enumerate(TRIALS):
            vote = read_code(_page(renders[code][3], seed=70 + i, **trial), sibling_set)
            named += vote.state == "names"
            wrong += vote.state == "names" and vote.paper != code
    assert wrong == 0
    # The recorded limit of this reader at this resolution: a one-digit difference is not
    # read. Loosening this needs real captures, not a synthetic pass.
    assert named == 0


def test_p_abstains_when_the_footer_is_hidden(far_set, far_renders) -> None:
    for code in FAR:
        page = _page(far_renders[code][3], seed=5, blank_footer=True)
        assert read_code(page, far_set).state == "abstains"


def test_p_does_not_name_the_nearest_code_when_the_true_one_is_missing(
    far_pdfs, far_renders
) -> None:
    without_last = SiblingSet.from_pdfs(
        {FAR[0]: far_pdfs[FAR[0]], FAR[1]: far_pdfs[FAR[1]]}, expected=FAR
    )
    for i, trial in enumerate(TRIALS):
        page = _page(far_renders[FAR[2]][3], seed=60 + i, **trial)
        assert read_code(page, without_last).state == "abstains"


def test_p_does_not_name_a_code_the_set_does_not_print(far_set) -> None:
    stranger = render(make_pdf("0653/53/M/J/22", variant=1))
    for ordinal in (2, 3):
        assert read_code(_page(stranger[ordinal], seed=ordinal), far_set).state == "abstains"


def test_p_does_not_name_a_page_with_no_footer_text_at_all(far_set) -> None:
    page = np.full((1414 * FOOT_SCALE, 1000 * FOOT_SCALE), 255, dtype=np.uint8)
    assert read_code(page, far_set).state == "abstains"


def test_n_reads_the_printed_page_number_and_never_another(sibling_set, renders) -> None:
    named = wrong = total = 0
    for ordinal in (2, 3, 4, 5, 6):
        for i, trial in enumerate(TRIALS):
            total += 1
            page = _page(renders[A][ordinal - 1], seed=20 * ordinal + i, **trial)
            vote = read_number(page, sibling_set, A)
            if vote.state == "reads":
                named += 1
                wrong += vote.ordinal != ordinal
    assert wrong == 0
    assert named / total >= 0.75, f"only {named} of {total} read"


def test_n_abstains_when_the_footer_is_hidden(sibling_set, renders) -> None:
    for ordinal in (3, 4):
        page = _page(renders[A][ordinal - 1], seed=6, blank_footer=True)
        assert read_number(page, sibling_set, A).state == "abstains"


def test_n_abstains_on_a_cover_and_without_a_paper(sibling_set, renders) -> None:
    cover = _page(renders[A][0], seed=7)
    assert read_number(cover, sibling_set, A).state == "abstains"
    page = _page(renders[A][3], seed=8)
    assert read_number(page, sibling_set, None).state == "abstains"
    assert read_number(page, sibling_set, "no/such/paper").state == "abstains"


def test_the_footer_readers_are_deterministic(sibling_set, renders) -> None:
    page = _page(renders[B][3], seed=3, angle=3.0, tilt=0.02)
    assert read_code(page, sibling_set) == read_code(page, sibling_set)
    assert read_number(page, sibling_set, B) == read_number(page, sibling_set, B)


def test_p_abstains_on_a_lone_paper_because_one_code_has_nothing_to_differ_from(renders) -> None:
    lone = SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}, expected=[A], lone=True)
    assert lone.closed
    for trial in TRIALS:
        vote = read_code(_page(renders[A][3], seed=91, **trial), lone)
        assert vote.state == "abstains"  # never names the one paper it holds
