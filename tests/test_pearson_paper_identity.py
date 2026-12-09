"""Pearson Edexcel paper identity beside Cambridge's (launch lane L9a).

A Pearson paper fits the Cambridge-shaped ``papers`` row by convention: tier F/H and the
regional R papers ride in ``paper_variant`` (documented in ``lemely.db.pearson_paper``),
and the January series is the one new ``SessionMonth``. Scheme identity must accept a
Pearson file stem next to a Cambridge one without moving any Cambridge identity.

Pure unit tests: no database. The migration is covered in
``test_migration_0081_pearson_january.py``.
"""

from __future__ import annotations

import itertools

import pytest

from lemely.core.loose_schemas import MarkSchemeMetadata
from lemely.core.loose_schemas import SessionMonth as SchemeSessionMonth
from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.pearson_paper import (
    PearsonPaperCode,
    columns_to_paper_code,
    format_unit_label,
    is_pearson_subject,
    paper_code_to_columns,
    parse_paper_label,
    parse_unit_label,
)
from lemely.db.question_bank_repo import PaperIdentity
from lemely.db.scheme_corpus_repo import (
    _console_key,
    _identity_from,
    identity_from_stem,
    stem_from_identity,
)

# --- the January session month --------------------------------------------------------


def test_january_is_a_session_month_with_a_stable_database_value() -> None:
    assert SessionMonth("january") is SessionMonth.january
    assert SessionMonth.january.value == "january"


# --- the tier / R encoding in paper_variant --------------------------------------------

_ENCODING = [
    # label, paper_number, paper_variant
    ("1F", 1, 1),
    ("1H", 1, 2),
    ("1FR", 1, 3),
    ("1HR", 1, 4),
    ("2F", 2, 1),
    ("2H", 2, 2),
    ("2FR", 2, 3),
    ("2HR", 2, 4),
]


@pytest.mark.parametrize(("label", "paper_number", "paper_variant"), _ENCODING)
def test_each_pearson_paper_has_one_pair_of_columns_and_round_trips(
    label: str, paper_number: int, paper_variant: int
) -> None:
    code = parse_paper_label(label)
    assert paper_code_to_columns(code) == (paper_number, paper_variant)
    assert columns_to_paper_code(paper_number, paper_variant) == code
    assert code.label == label


def test_the_encoding_is_total_and_injective_over_every_paper() -> None:
    """Eight papers, eight distinct column pairs: no two papers share a row."""
    pairs = {
        paper_code_to_columns(PearsonPaperCode(paper, tier, regional))
        for paper, tier, regional in itertools.product((1, 2), ("F", "H"), (False, True))
    }
    assert len(pairs) == 8


@pytest.mark.parametrize(
    ("paper_number", "paper_variant"),
    [(0, 1), (3, 1), (1, 0), (1, 5), (-1, 1), (1, -2)],
)
def test_columns_outside_the_convention_are_refused_not_guessed(
    paper_number: int, paper_variant: int
) -> None:
    with pytest.raises(ValueError, match="Pearson"):
        columns_to_paper_code(paper_number, paper_variant)


@pytest.mark.parametrize("label", ["", "1", "1X", "3F", "1FRR", "1RF", "F1", "12", "1f "])
def test_a_label_outside_the_convention_is_refused(label: str) -> None:
    with pytest.raises(ValueError, match="Pearson"):
        parse_paper_label(label)


def test_lowercase_labels_are_read_and_written_in_one_case() -> None:
    assert parse_paper_label("2hr").label == "2HR"


def test_only_the_edexcel_mathematics_codes_are_pearson() -> None:
    assert is_pearson_subject("4MA1")
    assert is_pearson_subject("4WM")
    assert not is_pearson_subject("4XMA1")  # not a code Pearson prints on any paper
    for cambridge in ("0580", "0610", "0625", "5070", "9709"):
        assert not is_pearson_subject(cambridge)


# --- stems: Pearson next to Cambridge ---------------------------------------------------


def test_a_january_pearson_stem_round_trips_through_identity() -> None:
    identity = identity_from_stem("4MA1_j19_ms_1H")
    assert identity is not None
    assert identity == PaperIdentity(
        board=ExamBoard.edexcel,
        subject_code="4MA1",
        session_month=SessionMonth.january,
        session_year=2019,
        paper_number=1,
        paper_variant=2,
    )
    assert stem_from_identity(identity) == "4MA1_j19_ms_1H"


@pytest.mark.parametrize(
    "stem",
    [
        "4MA1_j19_ms_1F",
        "4MA1_j23_ms_2H",
        "4MA1_s19_ms_1FR",
        "4MA1_s25_ms_2HR",
        "4MA1_w20_ms_2F",
        "4MA1_w25_ms_1H",
        "4WM_s25_ms_1F",
        "4WM_w25_ms_2H",
        "4MA1_j19_qp_1H",
        "4WM_s25_qp_2FR",
    ],
)
def test_every_pearson_stem_round_trips(stem: str) -> None:
    identity = identity_from_stem(stem)
    assert identity is not None
    assert identity.board is ExamBoard.edexcel
    kind = stem.split("_")[2]
    assert stem_from_identity(identity, kind=kind) == stem


def test_a_pearson_stem_is_read_case_insensitively_and_written_canonically() -> None:
    identity = identity_from_stem("4ma1_J19_MS_1hr")
    assert identity is not None
    assert stem_from_identity(identity) == "4MA1_j19_ms_1HR"


def test_the_same_paper_in_january_and_june_are_different_identities() -> None:
    january = identity_from_stem("4MA1_j19_ms_1H")
    june = identity_from_stem("4MA1_s19_ms_1H")
    assert january is not None
    assert june is not None
    assert january != june


def test_the_reference_console_key_carries_the_pearson_identity() -> None:
    identity = identity_from_stem("4MA1_j21_ms_2FR")
    assert identity is not None
    assert _console_key(identity) == {
        "board": "edexcel",
        "subjectCode": "4MA1",
        "sessionMonth": "january",
        "sessionYear": 2021,
        "paperNumber": 2,
        "paperVariant": 3,
    }


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("0580_s23_ms_12", ("0580", SessionMonth.may_june, 2023, 1, 2)),
        ("0580_s23_qp_12", ("0580", SessionMonth.may_june, 2023, 1, 2)),
        ("0625_w22_qp_41", ("0625", SessionMonth.oct_nov, 2022, 4, 1)),
        ("0610_m24_ms_22", ("0610", SessionMonth.feb_mar, 2024, 2, 2)),
        ("5070_s19_ms_22", ("5070", SessionMonth.may_june, 2019, 2, 2)),
        ("9709_w19_ms_13", ("9709", SessionMonth.oct_nov, 2019, 1, 3)),
        ("0606_S21_MS_11", ("0606", SessionMonth.may_june, 2021, 1, 1)),
    ],
)
def test_cambridge_stems_keep_their_identity(
    stem: str, expected: tuple[str, SessionMonth, int, int, int]
) -> None:
    """Pinned sample: Cambridge identity must not move when Pearson support lands."""
    subject, month, year, paper, variant = expected
    assert identity_from_stem(stem) == PaperIdentity(
        board=ExamBoard.caie,
        subject_code=subject,
        session_month=month,
        session_year=year,
        paper_number=paper,
        paper_variant=variant,
    )


@pytest.mark.parametrize(
    "stem",
    ["0580_s23_ms_12", "0625_w22_ms_41", "0610_m24_ms_22", "9709_w19_ms_13"],
)
def test_cambridge_stems_round_trip_unchanged(stem: str) -> None:
    identity = identity_from_stem(stem)
    assert identity is not None
    assert stem_from_identity(identity) == stem


def test_cambridge_question_paper_stem_round_trips_with_its_kind() -> None:
    identity = identity_from_stem("0625_w22_qp_41")
    assert identity is not None
    assert stem_from_identity(identity, kind="qp") == "0625_w22_qp_41"


@pytest.mark.parametrize(
    "stem",
    [
        "",
        "not-a-stem",
        # Cambridge has no January series, and the Cambridge letters never read as Pearson.
        "0580_j19_ms_12",
        # Pearson sat no February/March series.
        "4MA1_m19_ms_1H",
        # A Cambridge-shaped paper tail on a Pearson code, and the reverse.
        "4MA1_s19_ms_12",
        "0580_s23_ms_1H",
        # Pearson has papers 1 and 2 only, tiers F and H only, and one R at most.
        "4MA1_j19_ms_3H",
        "4MA1_j19_ms_1X",
        "4MA1_j19_ms_1HRR",
        "4MA1_j19_ms_H1",
        # Unknown kind, unknown Pearson code, wrong digits.
        "4MA1_j19_xx_1H",
        "4MA2_j19_ms_1H",
        "4MA1_j2019_ms_1H",
        "4MA1_j19_ms_1H.pdf",
    ],
)
def test_a_stem_outside_both_conventions_is_none_never_a_guess(stem: str) -> None:
    assert identity_from_stem(stem) is None


def test_an_identity_with_no_stem_in_its_convention_gives_none() -> None:
    # Cambridge sat no January.
    assert (
        stem_from_identity(
            PaperIdentity(ExamBoard.caie, "0580", SessionMonth.january, 2019, 1, 2),
        )
        is None
    )
    # Specimens carry no year and no session letter.
    assert (
        stem_from_identity(
            PaperIdentity(ExamBoard.caie, "0580", SessionMonth.specimen, None, 1, 2),
        )
        is None
    )
    # A Pearson row whose variant is outside the F/H/R convention.
    assert (
        stem_from_identity(
            PaperIdentity(ExamBoard.edexcel, "4MA1", SessionMonth.january, 2019, 1, 9),
        )
        is None
    )


# --- 4WM modular units and the scheme-identity board ---------------------------------------


def test_the_modular_units_are_pearson_and_round_trip_as_stems() -> None:
    assert is_pearson_subject("4WM")
    identity = identity_from_stem("4WM_s25_ms_2H")
    assert identity == PaperIdentity(
        board=ExamBoard.edexcel,
        subject_code="4WM",
        session_month=SessionMonth.may_june,
        session_year=2025,
        paper_number=2,
        paper_variant=2,
    )
    assert stem_from_identity(identity) == "4WM_s25_ms_2H"


@pytest.mark.parametrize(
    ("label", "paper", "tier", "regional", "compact"),
    [
        ("4WM1F", 1, "F", False, "4WM1F"),
        ("4WM2F", 2, "F", False, "4WM2F"),
        ("4WM1H", 1, "H", False, "4WM1H"),
        ("4wm2h", 2, "H", False, "4WM2H"),
        # The printed paper reference: /01 is the component, /01R the regional paper.
        ("4WM1H/01", 1, "H", False, "4WM1H"),
        ("4WM2F/01R", 2, "F", True, "4WM2FR"),
        ("4WM1HR", 1, "H", True, "4WM1HR"),
    ],
)
def test_a_printed_modular_unit_code_is_a_paper_code(
    label: str, paper: int, tier: str, regional: bool, compact: str
) -> None:
    code = parse_unit_label(label)
    assert (code.paper, code.tier, code.regional) == (paper, tier, regional)
    assert format_unit_label(code) == compact


def test_a_regional_modular_unit_is_its_own_row() -> None:
    plain = parse_unit_label("4WM1H/01")
    regional = parse_unit_label("4WM1H/01R")
    assert paper_code_to_columns(plain) == (1, 2)
    assert paper_code_to_columns(regional) == (1, 4)


@pytest.mark.parametrize(
    "label",
    ["", "4WM3F", "4WM1X", "4WM1", "4MA11F", "1F", "4WM1FR ", "4WM1H/02", "4WM1H/01RR", "4XMAF"],
)
def test_a_unit_code_outside_the_convention_is_refused(label: str) -> None:
    with pytest.raises(ValueError, match="Pearson"):
        parse_unit_label(label)


def _scheme_metadata(subject_code: str) -> MarkSchemeMetadata:
    # `model_construct` skips validation: the loose schema's own subject_code widening is
    # another lane's change, and this test is about which board the identity carries.
    return MarkSchemeMetadata.model_construct(
        subject_code=subject_code,
        paper_number=1,
        paper_variant=2,
        session_month=SchemeSessionMonth.MAY_JUNE,
        session_year=2023,
    )


def test_a_pearson_scheme_identity_is_edexcel_and_a_cambridge_one_stays_caie() -> None:
    pearson = _identity_from(_scheme_metadata("4MA1"))
    assert pearson is not None
    assert pearson.board is ExamBoard.edexcel
    cambridge = _identity_from(_scheme_metadata("0580"))
    assert cambridge == PaperIdentity(
        board=ExamBoard.caie,
        subject_code="0580",
        session_month=SessionMonth.may_june,
        session_year=2023,
        paper_number=1,
        paper_variant=2,
    )


def test_a_january_scheme_label_maps_to_the_january_month() -> None:
    meta = MarkSchemeMetadata.model_construct(
        subject_code="4MA1",
        paper_number=1,
        paper_variant=1,
        session_month="January",
        session_year=2019,
    )
    identity = _identity_from(meta)
    assert identity is not None
    assert identity.session_month is SessionMonth.january
