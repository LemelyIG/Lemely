"""Claim admission before any read (v17 §1.3, §2, §2.1, §3.1; build plan B3).

The decision is pure: it consumes what the local readers saw on each image and says
whether the feature may go on. With no readers wired every flagged record gets the
clearer-photos request; ordinary marking is never touched here (N1).
"""

from __future__ import annotations

import dataclasses

from lemely.core.missing_pages.admission import (
    AdmissionKind,
    decide_admission,
    pin_ordinal,
)
from lemely.core.missing_pages.evidence import (
    ImageEvidence,
    OrdinalVote,
    PaperVote,
)

A = "0625/22/M/J/25"
B = "0625/23/M/J/25"

ABSTAIN_PAPER = PaperVote("abstains")
ABSTAIN_ORDINAL = OrdinalVote("abstains")


def _paper(paper: str) -> PaperVote:
    return PaperVote("names", paper)


def _ordinal(n: int) -> OrdinalVote:
    return OrdinalVote("reads", n)


def _page(image_id: str, **changes: object) -> ImageEvidence:
    """A question page that nothing identifies: every reader abstains."""
    base = ImageEvidence(
        image_id=image_id,
        sheet="not_sheet",
        cover=False,
        code=ABSTAIN_PAPER,
        layout=ABSTAIN_PAPER,
        position=ABSTAIN_ORDINAL,
        printed=ABSTAIN_ORDINAL,
        observed=ABSTAIN_ORDINAL,
    )
    return dataclasses.replace(base, **changes)


def _identified(image_id: str, paper: str = A, **changes: object) -> ImageEvidence:
    """A page whose layout distinguishes it and whose code agrees (the MCQ proof)."""
    return _page(image_id, layout=_paper(paper), code=_paper(paper), **changes)


def _cover() -> ImageEvidence:
    return _page("cover", cover=True)


def _decide(evidence, *, fmt="mcq", claimed=A, flagged=True):
    return decide_admission(flagged=flagged, evidence=evidence, format=fmt, claimed_paper=claimed)


# --- no readers: every flagged record gets the clearer-photos request ---------------


def test_without_readers_every_flagged_record_gets_the_clearer_photos_request() -> None:
    for fmt in ("theory", "mcq", None):
        result = _decide(None, fmt=fmt)
        assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
        assert result.paper is None
        assert result.reasons == (("*", "no_readers"),)


def test_an_unflagged_record_needs_no_feature() -> None:
    assert _decide(None, flagged=False).kind is AdmissionKind.NOTHING_MISSING
    assert _decide([_identified("1")], flagged=False).kind is AdmissionKind.NOTHING_MISSING


def test_no_images_are_never_vacuously_identified() -> None:
    for evidence in ([], [_cover()]):
        result = _decide(evidence)
        assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
        assert result.reasons == (("*", "no_question_pages"),)


def test_duplicate_image_ids_fail_closed() -> None:
    result = _decide([_identified("1"), _identified("1")])
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert result.reasons == (("*", "duplicate_image"),)


# --- identification ---------------------------------------------------------------


def test_mcq_pages_with_distinguishing_layout_and_agreeing_code_are_identified() -> None:
    result = _decide([_cover(), _identified("1"), _identified("2")])
    assert result.kind is AdmissionKind.IDENTIFIED
    assert result.paper == A
    assert result.reasons == ()


def test_abstaining_is_not_identifying() -> None:
    result = _decide([_identified("1"), _page("2")])
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert result.reasons == (("2", "no_identity"),)


def test_observed_question_label_never_identifies() -> None:
    # Q agrees with the page number and L, and N agrees too: still no paper identity.
    page = _page("1", position=_ordinal(3), printed=_ordinal(3), observed=_ordinal(3))
    result = _decide([page, _identified("2")], fmt="theory")
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert result.reasons == (("1", "no_identity"),)


def test_mcq_code_alone_is_not_identity_but_theory_code_is() -> None:
    code_only = _page("1", code=_paper(A))
    mcq = _decide([code_only], fmt="mcq")
    assert mcq.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert mcq.reasons == (("1", "no_identity"),)
    theory = _decide([code_only], fmt="theory")
    assert theory.kind is AdmissionKind.IDENTIFIED
    assert theory.code_only == ("1",)  # the recorded residual of v17 §3.1 m5


def test_an_unknown_format_is_held_to_the_mcq_rule() -> None:
    result = _decide([_page("1", code=_paper(A))], fmt=None)
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_mcq_layout_without_a_readable_code_is_enough() -> None:
    # "any readable P agrees": an abstaining P (cropped footer) does not dissent.
    result = _decide([_page("1", layout=_paper(A))])
    assert result.kind is AdmissionKind.IDENTIFIED


def test_agreed_wrong_code_on_a_sibling_with_weak_layout_is_not_identified() -> None:
    # The planted case: the code, page number and layout position all say paper A, but
    # nothing independent separates the siblings, so layout abstains.
    page = _page(
        "1", code=_paper(A), position=_ordinal(5), printed=_ordinal(5), observed=_ordinal(5)
    )
    result = _decide([page], fmt="mcq")
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    # ... and in theory the same page is the recorded residual, counted on its own.
    assert _decide([page], fmt="theory").code_only == ("1",)


def test_a_cropped_footer_sibling_with_weak_layout_is_not_identified() -> None:
    page = _page("1", printed=_ordinal(5))  # code unreadable, layout weak
    assert _decide([page], fmt="mcq").kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert _decide([page], fmt="theory").kind is AdmissionKind.CLEARER_PHOTOS_NEEDED


def test_only_a_first_image_cover_without_ordinal_is_exempt() -> None:
    later = dataclasses.replace(_cover(), image_id="late")
    result = _decide([_identified("1"), later])
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert result.reasons == (("late", "no_identity"),)
    with_ordinal = _page("cover", cover=True, printed=_ordinal(1))
    assert _decide([with_ordinal, _identified("1")]).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    with_question_label = _page("cover", cover=True, observed=_ordinal(1))
    assert (
        _decide([with_question_label, _identified("1")]).kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    )


def test_a_cover_with_a_conflicting_code_is_not_exempt() -> None:
    cover = _page("cover", cover=True, code=_paper(B))
    assert _decide([cover, _identified("1")]).kind is AdmissionKind.HOLD_CONTRADICTION


def test_the_claimed_paper_is_optional_but_the_images_must_agree_on_one() -> None:
    result = _decide([_identified("1", A), _identified("2", A)], claimed=None)
    assert result.kind is AdmissionKind.IDENTIFIED
    assert result.paper == A
    split = _decide([_identified("1", A), _identified("2", B)], claimed=None)
    assert split.kind is AdmissionKind.HOLD_CONTRADICTION


# --- contradiction ------------------------------------------------------------------


def test_a_readable_conflicting_code_holds() -> None:
    result = _decide([_identified("1"), _page("2", code=_paper(B))])
    assert result.kind is AdmissionKind.HOLD_CONTRADICTION
    assert result.reasons == (("2", "conflicting_paper"),)


def test_a_distinguishing_layout_of_a_sibling_holds_even_if_the_code_agrees() -> None:
    page = _page("1", code=_paper(A), layout=_paper(B))
    result = _decide([page], fmt="theory")
    assert result.kind is AdmissionKind.HOLD_CONTRADICTION


def test_a_contradiction_outranks_a_request_for_clearer_photos() -> None:
    result = _decide([_page("1"), _page("2", code=_paper(B))])
    assert result.kind is AdmissionKind.HOLD_CONTRADICTION


# --- answer sheets ------------------------------------------------------------------


def test_a_recognised_sheet_gets_its_own_refusal() -> None:
    result = _decide([_identified("1"), _page("2", sheet="sheet")])
    assert result.kind is AdmissionKind.ANSWER_SHEET_UNSUPPORTED
    assert result.reasons == (("2", "answer_sheet"),)


def test_a_sheet_is_never_a_question_page_even_when_it_looks_identified() -> None:
    result = _decide([_identified("1", sheet="sheet")])
    assert result.kind is AdmissionKind.ANSWER_SHEET_UNSUPPORTED
    assert result.paper is None


def test_a_sheets_own_readings_cannot_cause_a_contradiction() -> None:
    sheet = _page("2", sheet="sheet", code=_paper(B))
    result = _decide([_identified("1"), sheet])
    assert result.kind is AdmissionKind.ANSWER_SHEET_UNSUPPORTED


def test_an_unsure_sheet_is_not_identified_and_gets_clearer_photos() -> None:
    result = _decide([_identified("1", sheet="unsure")])
    assert result.kind is AdmissionKind.CLEARER_PHOTOS_NEEDED
    assert result.reasons == (("1", "sheet_unsure"),)


# --- page proof (§3.1) ---------------------------------------------------------------


def test_two_agreeing_families_pin_the_ordinal() -> None:
    assert pin_ordinal(_page("1", position=_ordinal(4), printed=_ordinal(4))) == 4
    assert pin_ordinal(_page("1", printed=_ordinal(4), observed=_ordinal(4))) == 4
    assert pin_ordinal(_page("1", position=_ordinal(4), observed=_ordinal(4))) == 4


def test_one_family_is_not_a_pin_and_a_missing_family_is_not_a_vote() -> None:
    assert pin_ordinal(_page("1", position=_ordinal(4))) is None
    assert pin_ordinal(_page("1")) is None


def test_a_dissenting_q_defeats_l_and_n() -> None:
    assert (
        pin_ordinal(_page("1", position=_ordinal(4), printed=_ordinal(4), observed=_ordinal(5)))
        is None
    )


def test_any_dissenting_family_unpins() -> None:
    assert (
        pin_ordinal(_page("1", position=_ordinal(4), printed=_ordinal(4), observed=_ordinal(4)))
        == 4
    )
    assert (
        pin_ordinal(_page("1", position=_ordinal(4), printed=_ordinal(5), observed=_ordinal(4)))
        is None
    )


def test_the_decision_is_deterministic() -> None:
    evidence = [_cover(), _identified("1"), _page("2")]
    assert [_decide(evidence) for _ in range(3)] == [_decide(evidence)] * 3
