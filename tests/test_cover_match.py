"""Pure cover-name matcher: normalising, scoring, decisions and batch rules."""

from __future__ import annotations

import uuid

from lemely.core.cover_match import (
    CONFIDENT,
    MatchOutcome,
    RosterCandidate,
    assign_batch,
    decide,
    name_score,
    normalise_tokens,
)


def _roster(*names: str | None) -> list[RosterCandidate]:
    return [RosterCandidate(uuid.uuid4(), n) for n in names]


def test_normalise_strips_accents_apostrophes_and_hyphens() -> None:
    assert normalise_tokens("  José O'Brien-Smith ") == ("jose", "obrien", "smith")


def test_normalise_folds_arabic_forms() -> None:
    assert normalise_tokens("أحمد  إبراهيم") == ("احمد", "ابراهيم")


def test_normalise_drops_leading_honorific() -> None:
    assert normalise_tokens("Dr. Amira Hassan") == ("amira", "hassan")


def test_score_identical() -> None:
    assert name_score("Amira Hassan", "Amira Hassan") == 1.0


def test_score_ignores_order() -> None:
    assert name_score("HASSAN, Amira", "Amira Hassan") == 1.0


def test_score_joined_catches_hyphenated_surname() -> None:
    assert name_score("Ahmed El-Sayed", "Ahmed Elsayed") == 1.0


def test_score_single_token_is_penalised_for_coverage() -> None:
    score = name_score("Amira", "Amira Hassan")
    assert score == 0.8409
    assert score < CONFIDENT


def test_score_initial_is_capped() -> None:
    assert name_score("A. Hassan", "Amira Hassan") == 0.89


def test_decide_auto_on_clear_winner() -> None:
    roster = _roster("Amira Hassan", "Omar Said")
    out = decide("Amira Hasan", roster)
    assert out.state == "auto"
    assert out.student_id == roster[0].student_id
    assert out.best >= 0.95


def test_decide_initial_is_weak_with_ordered_candidates() -> None:
    roster = _roster("Ahmed Hassan", "Amira Hassan")
    out = decide("A. Hassan", roster)
    assert out.state == "weak"
    assert out.student_id is None
    assert out.candidates == (
        (roster[0].student_id, 0.89),
        (roster[1].student_id, 0.89),
    )


def test_decide_no_name_and_no_roster() -> None:
    roster = _roster("Amira Hassan")
    assert decide(None, roster).state == "no_name"
    assert decide("  .. ", roster).state == "no_name"
    assert decide("x", []).state == "no_roster"


def test_decide_no_match() -> None:
    out = decide("Zainab Khalil", _roster("Omar Said"))
    assert out.state == "no_match"
    assert out.candidates == ()
    assert out.student_id is None


def test_decide_duplicate_names_never_auto() -> None:
    roster = _roster("Omar Said", "Omar Said")
    out = decide("Omar Said", roster)
    assert out.state == "weak"
    assert out.margin == 0.0
    assert {sid for sid, _ in out.candidates} == {r.student_id for r in roster}


def test_decide_skips_students_without_display_name() -> None:
    roster = _roster(None, "Amira Hassan")
    out = decide("Amira Hassan", roster)
    assert out.state == "auto"
    assert all(sid != roster[0].student_id for sid, _ in out.candidates)


def test_assign_batch_demotes_duplicate_autos() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    other = uuid.uuid4()

    def auto(sid: uuid.UUID) -> MatchOutcome:
        return MatchOutcome("auto", sid, ((sid, 1.0),), 1.0, 1.0)

    third = auto(other)
    result = assign_batch([auto(a), auto(a), third])
    assert [r.state for r in result] == ["weak", "weak", "auto"]
    assert result[0].student_id is None
    assert result[0].candidates[0][0] == a
    assert result[1].candidates[0][0] == a
    assert result[2] == third
    assert b not in {sid for r in result for sid, _ in r.candidates}


def test_a_stored_weak_read_claims_its_student_only_when_it_would_have_been_auto() -> None:
    """The claim is ``decide``'s auto rule applied to a stored candidate list, best first."""
    from lemely.core.cover_match import claimed_student

    omar, amira = uuid.uuid4(), uuid.uuid4()
    assert claimed_student("weak", ((omar, 0.95), (amira, 0.7))) == omar
    assert claimed_student("weak", ((omar, CONFIDENT),)) == omar  # exactly CONFIDENT, no second
    assert claimed_student("weak", ((omar, 0.95), (amira, 0.85))) == omar  # exactly MARGIN
    assert claimed_student("weak", ((omar, 0.95), (amira, 0.86))) is None  # a close second
    assert claimed_student("weak", ((omar, 0.95), (amira, 0.95))) is None  # a tie
    assert claimed_student("weak", ((omar, 0.89), (amira, 0.5))) is None  # not confident
    assert claimed_student("weak", ()) is None
    for state in ("auto", "confirmed", "no_match", "read_failed", None):
        assert claimed_student(state, ((omar, 0.95),)) is None  # only a weak read is a claim


def test_normalise_treats_arabic_comma_as_separator() -> None:
    assert normalise_tokens("حسن، أحمد") == ("حسن", "احمد")
    assert normalise_tokens("حسن،أحمد") == ("حسن", "احمد")
    assert normalise_tokens("حسن؛أحمد") == ("حسن", "احمد")


def test_repeated_read_token_does_not_match_one_roster_token_twice() -> None:
    assert name_score("Ahmed Ahmed", "Ahmed Hassan") < CONFIDENT
    assert name_score("Mohamed Mohamed", "Mohamed Ali") < CONFIDENT
    assert decide("Ahmed Ahmed", _roster("Ahmed Hassan")).state != "auto"
    assert decide("Mohamed Mohamed", _roster("Mohamed Ali")).state != "auto"


def test_partial_long_name_still_auto_links() -> None:
    roster = _roster("Mohamed Ali Hassan", "Omar Said")
    out = decide("Mohamed Ali", roster)
    assert out.state == "auto"
    assert out.student_id == roster[0].student_id


def test_names_over_the_token_limit_never_auto_link() -> None:
    base = "a1 b2 c3 d4 e5 f6 g7 h8 "
    read, other = base + "ninth", base + "tenth"
    assert name_score(read, other) <= 0.89
    out = decide(read, _roster(other))
    assert out.state == "weak"
