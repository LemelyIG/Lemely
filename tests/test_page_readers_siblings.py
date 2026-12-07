"""Closed, hashed sibling sets built from blank papers (v17 §1.3, build plan B9)."""

from __future__ import annotations

import pymupdf
import pytest

from lemely.io.page_readers.siblings import SiblingSet, SiblingSetError
from tests.missing_pages_synth import make_pdf

A = "0625/22/M/J/25"
B = "0625/23/M/J/25"
C = "0625/21/M/J/25"


def _pdfs(**overrides: bytes) -> dict[str, bytes]:
    base = {
        A: make_pdf(A, variant=1),
        B: make_pdf(B, variant=2),
        C: make_pdf(C, variant=3),
    }
    base.update(overrides)
    return base


@pytest.fixture(scope="module")
def sibling_set() -> SiblingSet:
    return SiblingSet.from_pdfs(_pdfs())


def test_a_set_with_every_expected_paper_is_closed(sibling_set) -> None:
    assert sibling_set.papers == tuple(sorted((A, B, C)))
    assert sibling_set.closed
    assert [p.ordinal for p in sibling_set.pages(A)] == [1, 2, 3, 4, 5, 6]


def test_a_set_missing_an_expected_sibling_is_not_closed() -> None:
    partial = SiblingSet.from_pdfs(
        {A: make_pdf(A, variant=1), B: make_pdf(B, variant=2)}, expected=[A, B, C]
    )
    assert not partial.closed


def test_a_single_paper_is_never_a_closed_set() -> None:
    assert not SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}).closed


def test_the_cover_has_no_page_number_and_the_others_do(sibling_set) -> None:
    pages = sibling_set.pages(A)
    assert pages[0].cover and pages[0].number is None
    assert not any(p.cover for p in pages[1:])
    assert all(p.number is not None for p in pages[1:])


def test_page_numbers_and_the_code_are_found_where_they_are_printed(sibling_set) -> None:
    even, odd = sibling_set.pages(A)[1], sibling_set.pages(A)[2]  # ordinals 2 and 3
    assert even.number is not None and odd.number is not None
    assert even.number.left < 200 and odd.number.left > 800  # outer corners
    assert even.number.top > 1300  # in the footer band
    code = sibling_set.code_templates[A]
    assert code.top > 1300 and 300 < code.left < 600


def test_the_manifest_hash_is_stable_and_follows_the_content(sibling_set) -> None:
    again = SiblingSet.from_pdfs(_pdfs())
    assert again.manifest_hash == sibling_set.manifest_hash
    changed = SiblingSet.from_pdfs(_pdfs(**{B: make_pdf(B, variant=9)}))
    assert changed.manifest_hash != sibling_set.manifest_hash
    reordered = SiblingSet.from_pdfs(dict(reversed(list(_pdfs().items()))))
    assert reordered.manifest_hash == sibling_set.manifest_hash
    narrower = SiblingSet.from_pdfs(_pdfs(), expected=[A, B])
    assert narrower.manifest_hash != sibling_set.manifest_hash  # the expected set is hashed


def test_layout_templates_do_not_carry_the_footer(sibling_set) -> None:
    page = sibling_set.pages(A)[2]
    footer_rows = page.layout[-8:]  # the bottom 40 px: code, page number, "[Turn over"
    assert footer_rows.sum() == 0
    assert page.layout.sum() > 150


def _pdf_without_code() -> bytes:
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((50, 100), "no footer here")
    data = doc.tobytes()
    doc.close()
    return data


def test_a_paper_whose_pages_print_no_code_is_refused() -> None:
    with pytest.raises(SiblingSetError):
        SiblingSet.from_pdfs({A: _pdf_without_code()})


def test_a_paper_that_prints_another_code_than_its_key_is_refused() -> None:
    with pytest.raises(SiblingSetError):
        SiblingSet.from_pdfs({A: make_pdf(B, variant=1)})


def test_an_empty_or_unreadable_set_is_refused() -> None:
    with pytest.raises(SiblingSetError):
        SiblingSet.from_pdfs({})
    with pytest.raises(SiblingSetError):
        SiblingSet.from_pdfs({A: b"not a pdf"})
