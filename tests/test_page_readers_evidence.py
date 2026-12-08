"""Photographs in, ImageEvidence out, behind the off-by-default flag (B9 wiring).

Everything here is local and synthetic. It proves the wiring: the flag, what each reader is
handed, and that a record whose photographs cannot be read gets the clearer-photos request
(B3) rather than a guess. It says nothing about accuracy on real photographs.
"""

from __future__ import annotations

import numpy as np
import pytest

from lemely.core.missing_pages.admission import AdmissionKind, decide_admission
from lemely.io.page_readers.evidence import read_evidence
from lemely.io.page_readers.siblings import SiblingSet
from tests.missing_pages_synth import make_answer_sheet, make_pdf, photograph, render, stack

A = "0625/22/M/J/25"
B = "0625/23/M/J/25"
C = "0625/21/M/J/25"
CODES = {A: 1, B: 2, C: 3}
BIG = (2400, 3200)


@pytest.fixture(scope="module")
def pdfs() -> dict[str, bytes]:
    return {code: make_pdf(code, variant=variant) for code, variant in CODES.items()}


@pytest.fixture(scope="module")
def renders(pdfs) -> dict[str, list[np.ndarray]]:
    return {code: render(data) for code, data in pdfs.items()}


@pytest.fixture(scope="module")
def sibling_set(pdfs) -> SiblingSet:
    return SiblingSet.from_pdfs(pdfs)


def _photos(renders, code: str, ordinals: tuple[int, ...]) -> list[tuple[str, bytes]]:
    return stack(
        [
            photograph(renders[code][o - 1], seed=40 + o, out_size=BIG, angle=3.0, tilt=0.02)
            for o in ordinals
        ]
    )


def _admit(evidence, *, flagged: bool = True):
    return decide_admission(flagged=flagged, evidence=evidence, format="mcq", claimed_paper=None)


def test_off_by_default_reads_nothing_and_every_flagged_record_asks_for_clearer_photos(
    sibling_set, renders
) -> None:
    photos = _photos(renders, A, (2, 3))
    evidence = read_evidence(photos, sibling_set, enabled=False)
    assert evidence == ()
    assert _admit(evidence).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_an_unflagged_record_is_untouched_whether_or_not_readers_are_on(
    sibling_set, renders
) -> None:
    photos = _photos(renders, A, (2,))
    for enabled in (False, True):
        evidence = read_evidence(photos, sibling_set, enabled=enabled)
        assert _admit(evidence, flagged=False).kind is AdmissionKind.NOTHING_MISSING


def test_enabled_readers_name_the_paper_and_the_page_from_the_photographs(
    sibling_set, renders
) -> None:
    photos = _photos(renders, B, (2, 3, 4))
    evidence = read_evidence(photos, sibling_set, enabled=True)
    assert [e.image_id for e in evidence] == ["p1", "p2", "p3"]
    for e, ordinal in zip(evidence, (2, 3, 4), strict=True):
        assert e.layout.state == "names"
        assert e.layout.paper == B
        assert e.position.state == "reads"
        assert e.position.ordinal == ordinal
        assert e.sheet == "not_sheet"
        assert not e.cover
        assert e.observed.state == "abstains"  # Q only exists after a paid read
    assert _admit(evidence).kind is AdmissionKind.IDENTIFIED
    assert _admit(evidence).paper == B


def test_the_cover_is_flagged_as_a_cover_and_has_no_ordinal(sibling_set, renders) -> None:
    (cover,) = read_evidence(_photos(renders, A, (1,)), sibling_set, enabled=True)
    assert cover.cover
    assert cover.position.state == "abstains"


def test_a_set_that_is_not_closed_names_no_paper(pdfs, renders) -> None:
    open_set = SiblingSet.from_pdfs({A: pdfs[A], B: pdfs[B]}, expected=[A, B, C])
    assert not open_set.closed
    evidence = read_evidence(_photos(renders, A, (2, 3)), open_set, enabled=True)
    for e in evidence:
        assert e.layout.state == "abstains"
        assert e.code.state == "abstains"
        assert e.position.state == "abstains"
        assert e.printed.state == "abstains"
    assert _admit(evidence).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_p_names_nothing_from_a_set_that_is_not_closed_though_it_can_read_a_closed_one() -> None:
    far = ["0625/22/M/J/25", "0580/41/O/N/24", "9709/32/F/M/23"]  # codes P can tell apart
    far_pdfs = {code: make_pdf(code, variant=1) for code in far}
    closed = SiblingSet.from_pdfs(far_pdfs)
    open_set = SiblingSet.from_pdfs(far_pdfs, expected=[*far, "9999/99/M/J/25"])
    pages = render(far_pdfs[far[0]])
    photos = stack([photograph(pages[o - 1], seed=70 + o, out_size=BIG) for o in (2, 3, 4)])
    assert any(e.code.state == "names" for e in read_evidence(photos, closed, enabled=True))
    assert all(e.code.state == "abstains" for e in read_evidence(photos, open_set, enabled=True))


def test_without_a_sibling_set_nothing_is_identified_but_a_sheet_is_still_seen(renders) -> None:
    sheet = photograph(make_answer_sheet(filled=True, seed=5), seed=9, out_size=BIG)
    evidence = read_evidence(stack([sheet]), None, enabled=True)
    (only,) = evidence
    assert only.sheet == "sheet"
    assert only.layout.state == "abstains" and only.code.state == "abstains"
    assert _admit(evidence).kind is AdmissionKind.ANSWER_SHEET_UNSUPPORTED


@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64])
def test_an_unreadable_photograph_gives_all_abstentions_and_never_raises(sibling_set, data) -> None:
    (e,) = read_evidence(stack([data]), sibling_set, enabled=True)
    assert e.sheet == "unsure"
    assert not e.cover
    assert e.layout.state == e.code.state == "abstains"
    assert e.position.state == e.printed.state == e.observed.state == "abstains"
    assert _admit([e]).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_a_photograph_with_no_page_in_it_asks_for_clearer_photos(sibling_set) -> None:
    blank = photograph(np.full((1414, 1000), 128, dtype=np.uint8), seed=1, desk=False)
    (e,) = read_evidence(stack([blank]), sibling_set, enabled=True)
    assert e.layout.state == "abstains"
    assert _admit([e]).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_a_lone_march_paper_gets_cover_and_sheet_evidence_only(renders) -> None:
    lone = SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}, expected=[A], lone=True)
    cover, page = read_evidence(
        stack(
            [
                photograph(renders[A][0], seed=41, out_size=BIG, angle=3.0, tilt=0.02),
                photograph(renders[A][3], seed=42, out_size=BIG, angle=3.0, tilt=0.02),
            ]
        ),
        lone,
        enabled=True,
    )
    assert cover.cover and not page.cover  # the cover is still recognised from the paper itself
    for e in (cover, page):
        assert e.sheet != "sheet"
        assert e.code.state == e.layout.state == "abstains"  # P and LV name no paper
        assert e.position.state == e.printed.state == "abstains"  # nothing downstream of a paper
    sheet = photograph(make_answer_sheet(filled=True, seed=5), seed=9, out_size=BIG)
    assert read_evidence(stack([sheet]), lone, enabled=True)[0].sheet == "sheet"
