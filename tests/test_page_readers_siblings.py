"""Closed, hashed sibling sets built from blank papers (v17 §1.3, build plan B9)."""

from __future__ import annotations

import pymupdf
import pytest

from lemely.io.page_readers.frame import FOOT_SCALE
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
    assert even.number.left < 200 * FOOT_SCALE  # outer corners
    assert odd.number.left > 800 * FOOT_SCALE
    assert even.number.top > 1300 * FOOT_SCALE  # in the footer band
    code = sibling_set.code_templates[A]
    assert code.top > 1300 * FOOT_SCALE
    assert 300 * FOOT_SCALE < code.left < 600 * FOOT_SCALE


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


# --- which papers are siblings, and loading them from blank-paper files -----------------

from lemely.io.page_readers.siblings import (  # noqa: E402
    blank_pdf_name,
    load_sibling_set,
    sibling_codes,
)


def test_siblings_of_a_caie_code_are_its_three_variants() -> None:
    assert sibling_codes(A) == (C, A, B)  # 21, 22, 23: sorted, the paper itself included
    assert sibling_codes(B) == sibling_codes(A)
    assert sibling_codes("0625/41/O/N/24") == (
        "0625/41/O/N/24",
        "0625/42/O/N/24",
        "0625/43/O/N/24",
    )


@pytest.mark.parametrize(
    "code",
    [
        "",
        "0625/22/M/J",
        "0625/20/M/J/25",  # variant 0
        "0625/24/M/J/25",  # variant 4
        "../0625/22/M/J/25",
        "0625/22/X/Y/25",
    ],
)
def test_a_code_that_is_not_a_known_shape_has_no_siblings(code) -> None:
    assert sibling_codes(code) == ()


def test_blank_pdf_names_follow_the_corpus_convention() -> None:
    assert blank_pdf_name(A) == "0625_s25_qp_22.pdf"
    assert blank_pdf_name("0625/41/O/N/24") == "0625_w24_qp_41.pdf"
    assert blank_pdf_name("0580/12/F/M/23") == "0580_m23_qp_12.pdf"
    assert blank_pdf_name("nonsense") is None


def test_a_set_loads_from_a_folder_and_is_closed_when_every_sibling_is_there(tmp_path) -> None:
    for code, variant in ((A, 1), (B, 2), (C, 3)):
        name = blank_pdf_name(code)
        assert name is not None
        (tmp_path / name).write_bytes(make_pdf(code, variant=variant, pages=3))
    loaded = load_sibling_set(A, tmp_path)
    assert loaded.closed and loaded.papers == tuple(sorted((A, B, C)))


def test_a_missing_sibling_file_leaves_the_set_open(tmp_path) -> None:
    for code, variant in ((A, 1), (B, 2)):
        name = blank_pdf_name(code)
        assert name is not None
        (tmp_path / name).write_bytes(make_pdf(code, variant=variant, pages=3))
    loaded = load_sibling_set(A, tmp_path)
    assert not loaded.closed and loaded.papers == tuple(sorted((A, B)))


def test_loading_refuses_an_unknown_code_and_an_empty_folder(tmp_path) -> None:
    with pytest.raises(SiblingSetError):
        load_sibling_set("nonsense", tmp_path)
    with pytest.raises(SiblingSetError):
        load_sibling_set(A, tmp_path)


def test_loading_refuses_a_file_larger_than_a_blank_paper_can_be(tmp_path, monkeypatch) -> None:
    import lemely.io.page_readers.siblings as siblings

    name = blank_pdf_name(A)
    assert name is not None
    (tmp_path / name).write_bytes(make_pdf(A, variant=1, pages=3))
    monkeypatch.setattr(siblings, "_MAX_PDF_BYTES", 1000)
    with pytest.raises(SiblingSetError, match="larger"):
        load_sibling_set(A, tmp_path)


# --- what Cambridge printed: a March session has variant 2 only (F1, decision 116 Q7) ---------

MARCH = "0625/22/F/M/23"
MARCH_PUBLISHED = {"0625/2/F/M/23": {2}}


def test_published_key_leaves_the_variant_out() -> None:
    from lemely.io.page_readers.siblings import published_key

    assert published_key(MARCH) == "0625/2/F/M/23"
    assert published_key(A) == "0625/2/M/J/25" == published_key(B)
    assert published_key("nonsense") is None


def test_a_march_paper_is_its_own_only_sibling_when_the_catalogue_says_so() -> None:
    assert sibling_codes(MARCH, MARCH_PUBLISHED) == (MARCH,)
    assert sibling_codes(MARCH) == (  # without a catalogue nothing changes
        "0625/21/F/M/23",
        MARCH,
        "0625/23/F/M/23",
    )
    assert sibling_codes("0625/12/F/M/23", MARCH_PUBLISHED)[0] == "0625/11/F/M/23"  # another paper


def test_three_variant_sessions_are_unchanged_by_a_catalogue() -> None:
    full = {"0625/2/M/J/25": {1, 2, 3}, "0625/2/F/M/23": {2}}
    assert sibling_codes(A, full) == sibling_codes(A) == (C, A, B)
    assert sibling_codes(A, {}) == sibling_codes(A)


def test_a_two_variant_session_closes_on_those_two() -> None:
    assert sibling_codes(A, {"0625/2/M/J/25": [2, 3]}) == (A, B)


@pytest.mark.parametrize(
    "listed",
    [
        set(),  # empty
        {1, 3},  # leaves out the paper itself (variant 2)
        {2, 4},  # a variant that does not exist
        {"2"},  # not an integer
        {True},  # a bool is not a variant
        None,
    ],
)
def test_a_listing_that_cannot_be_trusted_falls_back_to_three_variants(listed) -> None:
    assert sibling_codes(MARCH, {"0625/2/F/M/23": listed}) == sibling_codes(MARCH)


def test_a_session_missing_from_the_catalogue_stays_not_closed(tmp_path) -> None:
    name = blank_pdf_name(MARCH)
    assert name is not None
    (tmp_path / name).write_bytes(make_pdf(MARCH, variant=2, pages=3))
    for catalogue in (None, {}, {"0625/2/F/M/24": {2}}):
        loaded = load_sibling_set(MARCH, tmp_path, published=catalogue)
        assert not loaded.closed and not loaded.lone


def test_a_one_variant_march_set_closes_as_a_lone_set(tmp_path) -> None:
    name = blank_pdf_name(MARCH)
    assert name is not None
    (tmp_path / name).write_bytes(make_pdf(MARCH, variant=2, pages=3))
    loaded = load_sibling_set(MARCH, tmp_path, published=MARCH_PUBLISHED)
    assert loaded.closed and loaded.lone and loaded.papers == (MARCH,)
    assert not loaded.layout_decides  # nothing to tell it apart from
    assert loaded.expected == {MARCH}


def test_a_lone_set_whose_file_is_missing_is_refused_not_closed(tmp_path) -> None:
    with pytest.raises(SiblingSetError):  # an empty folder: no paper at all
        load_sibling_set(MARCH, tmp_path, published=MARCH_PUBLISHED)


def test_three_variant_sets_stay_closed_and_decide_by_layout(tmp_path) -> None:
    for code, variant in ((A, 1), (B, 2), (C, 3)):
        name = blank_pdf_name(code)
        assert name is not None
        (tmp_path / name).write_bytes(make_pdf(code, variant=variant, pages=3))
    loaded = load_sibling_set(A, tmp_path, published={"0625/2/M/J/25": {1, 2, 3}})
    assert loaded.closed and not loaded.lone and loaded.layout_decides


def test_lone_needs_exactly_one_named_paper(sibling_set) -> None:
    only = {A: make_pdf(A, variant=1)}
    with pytest.raises(SiblingSetError, match="exactly one"):
        SiblingSet.from_pdfs(only, lone=True)  # no expected given
    with pytest.raises(SiblingSetError, match="exactly one"):
        SiblingSet.from_pdfs(only, expected=[A, B], lone=True)  # a partial set is not lone
    lone = SiblingSet.from_pdfs(only, expected=[A], lone=True)
    assert lone.closed
    unmarked = SiblingSet.from_pdfs(only, expected=[A])
    assert not unmarked.closed  # a single paper is still never closed unless it is marked lone
    assert lone.manifest_hash != unmarked.manifest_hash  # the lone marker is hashed


def test_a_lone_flag_cannot_close_a_set_that_is_missing_its_expected_paper() -> None:
    partial = SiblingSet.from_pdfs({A: make_pdf(A, variant=1)}, expected=[A], lone=True)
    assert partial.closed
    other = SiblingSet.from_pdfs({B: make_pdf(B, variant=2)}, expected=[B], lone=True)
    assert other.closed and other.papers == (B,)
    wrong = SiblingSet(
        partial.pages_by_paper, partial.code_templates, frozenset({B}), "x", lone=True
    )
    assert not wrong.closed  # expected paper absent


def test_a_full_set_is_not_lone_and_layout_decides(sibling_set) -> None:
    assert sibling_set.closed and not sibling_set.lone and sibling_set.layout_decides
