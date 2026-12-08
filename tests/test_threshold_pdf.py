"""Parser tests against two real CAIE grade-threshold PDFs.

The two fixtures are the two layout eras. 2024 prints the option header as
"Option mark after A* A B C D E F G" with a maximum-mark column; 2019 prints
"Option A* A B C D E F G" without one. A parser that handles only the current
layout returns zero options for every older session and does so silently.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from lemely.io.threshold_pdf import parse_threshold_pdf

FIXTURES = Path(__file__).parent / "fixtures"


def _reenable_logger() -> None:
    """The full suite's ``migrated_sessionmaker`` fixture (used elsewhere,
    e.g. ``tests/test_threshold_repo.py``) runs ``alembic upgrade head``, and
    Alembic's ``env.py`` calls ``logging.config.fileConfig``, which (per its
    default ``disable_existing_loggers=True``) disables every
    already-instantiated logger not named in ``alembic.ini`` — including this
    module's, created at import time. That disables it for the rest of the
    process, so a later, unrelated test in this file loses its warning
    silently rather than failing loudly. Undo it before capturing; production
    never runs migrations in-process this way, so this is a test-only
    wrinkle. Mirrors ``tests/test_threshold_repo.py``'s ``_reenable_logger``."""
    logging.getLogger("lemely.io.threshold_pdf").disabled = False


@pytest.fixture(scope="module")
def s24() -> tuple[list, list]:
    return parse_threshold_pdf((FIXTURES / "0625_s24_gt.pdf").read_bytes())


@pytest.fixture(scope="module")
def s19() -> tuple[list, list]:
    return parse_threshold_pdf((FIXTURES / "0625_s19_gt.pdf").read_bytes())


@pytest.fixture(scope="module")
def s11() -> tuple[list, list]:
    """0580 s11: 2011-era layout. Grade cells use the literal string "N/A"
    (not a dash) for "not applicable at this tier", and the component-table
    header wraps onto its own lines rather than sharing one line with the
    grade letters. A parser that raises on "N/A" or only recognises the
    single-line header aborts the whole ingest run on this document."""
    return parse_threshold_pdf((FIXTURES / "0580_s11_gt.pdf").read_bytes())


def test_components_parse_with_their_raw_marks(s24: tuple[list, list]) -> None:
    components, _ = s24
    assert len(components) == 18
    p21 = next(c for c in components if (c.paper_number, c.paper_variant) == (2, 1))
    assert p21.max_mark == 40
    assert p21.thresholds == {"A": 24, "B": 21, "C": 18, "D": 16, "E": 15, "F": 14, "G": 13}


def test_a_core_component_omits_the_grades_marked_with_an_en_dash(s24: tuple[list, list]) -> None:
    """CAIE prints an en dash where a grade is not available at that tier. That
    is an absence, and must not become a threshold."""
    components, _ = s24
    p11 = next(c for c in components if (c.paper_number, c.paper_variant) == (1, 1))
    assert "A" not in p11.thresholds
    assert "B" not in p11.thresholds
    assert p11.thresholds["C"] == 27


def test_no_component_anywhere_carries_a_star(
    s24: tuple[list, list], s19: tuple[list, list]
) -> None:
    """The documents state it outright: "Grade A* does not exist at the level of
    an individual component." This is why an awarded single-paper grade tops out
    at A, and why A* lives only in the option table."""
    for components, _ in (s24, s19):
        assert all("A*" not in c.thresholds for c in components)


def test_options_carry_a_star_and_their_component_combination(s24: tuple[list, list]) -> None:
    _, options = s24
    bx = next(o for o in options if o.option_code == "BX")
    assert bx.component_numbers == [21, 41, 51]
    assert bx.max_mark_after_weighting == 200
    assert bx.thresholds["A*"] == 144
    assert bx.thresholds["G"] == 44


def test_the_older_layout_parses_without_a_maximum_mark_column(s19: tuple[list, list]) -> None:
    _, options = s19
    assert len(options) == 12
    bx = next(o for o in options if o.option_code == "BX")
    assert bx.max_mark_after_weighting is None
    assert bx.component_numbers == [21, 41, 51]
    assert bx.thresholds["A*"] == 130


def test_an_unparseable_document_yields_empty_lists_rather_than_raising() -> None:
    """Pre-2014 documents carry a watermark that bleeds into the text layer. The
    ingest stores those sessions unverified rather than failing the whole run."""
    assert parse_threshold_pdf(b"%PDF-1.4 not really a pdf") == ([], [])


def test_option_row_parser_does_not_match_a_component_line() -> None:
    """A component line starts with the word "Component", not a 1-3 letter
    option code, so the option-row parser must not match it even though both
    rows are dense sequences of numbers."""
    from lemely.io.threshold_pdf import _parse_option_row

    grades = ["A*", "A", "B", "C", "D", "E", "F", "G"]
    line = "Component 11 40 – – 27 24 22 19 17"  # noqa: RUF001
    assert _parse_option_row(line, grades, has_max_mark_column=False) is None
    assert _parse_option_row(line, grades, has_max_mark_column=True) is None


# The four option-row shapes: old/new layout era crossed with single/multi
# component. Each is a synthetic line, not a new PDF fixture -- the fixtures
# happen to contain no single-component option, which is exactly why the
# earlier regex-based parser's ambiguity went unnoticed.
_GRADES_8 = ["A*", "A", "B", "C", "D", "E", "F", "G"]


def test_old_era_single_component_option_row() -> None:
    """No max-mark column, one component: nothing disambiguates the leading
    number from a max mark except knowing, from the header, that this table
    has no max-mark column at all."""
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "AX 40 130 106 84 62 50 38 26 14", _GRADES_8, has_max_mark_column=False
    )
    assert option is not None
    assert option.option_code == "AX"
    assert option.component_numbers == [40]
    assert option.max_mark_after_weighting is None
    assert option.thresholds == {
        "A*": 130,
        "A": 106,
        "B": 84,
        "C": 62,
        "D": 50,
        "E": 38,
        "F": 26,
        "G": 14,
    }


def test_old_era_multi_component_option_row() -> None:
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "BX 21, 41, 51 130 106 84 62 50 38 26 14", _GRADES_8, has_max_mark_column=False
    )
    assert option is not None
    assert option.option_code == "BX"
    assert option.component_numbers == [21, 41, 51]
    assert option.max_mark_after_weighting is None
    assert option.thresholds["A*"] == 130
    assert option.thresholds["G"] == 14


def test_new_era_single_component_option_row() -> None:
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "AX 200 40 144 119 94 70 63 56 50 44", _GRADES_8, has_max_mark_column=True
    )
    assert option is not None
    assert option.option_code == "AX"
    assert option.component_numbers == [40]
    assert option.max_mark_after_weighting == 200
    assert option.thresholds["A*"] == 144
    assert option.thresholds["G"] == 44


def test_new_era_multi_component_option_row() -> None:
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "BX 200 21, 41, 51 144 119 94 70 63 56 50 44", _GRADES_8, has_max_mark_column=True
    )
    assert option is not None
    assert option.option_code == "BX"
    assert option.component_numbers == [21, 41, 51]
    assert option.max_mark_after_weighting == 200
    assert option.thresholds["A*"] == 144
    assert option.thresholds["G"] == 44


@pytest.mark.parametrize(
    "component_field",
    ["21, 41, 51", "21,41,51", "21,41, 51"],
    ids=["spaced", "unspaced", "mixed-spacing"],
)
def test_component_list_comma_spacing_is_immaterial(component_field: str) -> None:
    """CAIE is not consistent about the space after a comma in the component
    list. `component_numbers` must come out identical regardless."""
    from lemely.io.threshold_pdf import _parse_option_row

    line = f"BX {component_field} 130 106 84 62 50 38 26 14"
    option = _parse_option_row(line, _GRADES_8, has_max_mark_column=False)
    assert option is not None
    assert option.component_numbers == [21, 41, 51]
    assert option.max_mark_after_weighting is None
    assert option.thresholds["A*"] == 130


def test_a_too_short_option_row_is_dropped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A row that matches the leading option-code pattern but does not carry
    enough tokens for the active header must not disappear silently."""
    from lemely.io.threshold_pdf import _parse_option_row

    _reenable_logger()
    with caplog.at_level("WARNING", logger="lemely.io.threshold_pdf"):
        option = _parse_option_row("AX 40 130 106 84", _GRADES_8, has_max_mark_column=False)
    assert option is None
    assert any("skipping" in record.message for record in caplog.records)


def test_the_2011_era_document_parses_without_raising(s11: tuple[list, list]) -> None:
    """The bug this guards against: 2011-era documents use "N/A" instead of a
    dash, and previously `int("N/A")` propagated a ValueError out of the
    parser and aborted the whole ingest run -- 0625 was never even reached."""
    components, options = s11
    assert len(components) == 12
    assert len(options) == 6

    p11 = next(c for c in components if (c.paper_number, c.paper_variant) == (1, 1))
    assert p11.max_mark == 56
    assert p11.thresholds == {"C": 33, "E": 21, "F": 14}

    ax = next(o for o in options if o.option_code == "AX")
    assert ax.component_numbers == [11, 31]
    assert ax.max_mark_after_weighting is None


def test_n_slash_a_cell_is_omitted_not_stored_as_zero_or_string(
    s11: tuple[list, list],
) -> None:
    """ "N/A" means "not available at this tier", exactly like a dash. It must
    be absent from the thresholds dict, not coerced to 0 and not left as the
    literal string."""
    components, _ = s11
    p11 = next(c for c in components if (c.paper_number, c.paper_variant) == (1, 1))
    assert "A" not in p11.thresholds
    assert "B" not in p11.thresholds
    assert 0 not in p11.thresholds.values()
    assert all(isinstance(v, int) for v in p11.thresholds.values())


@pytest.mark.parametrize("marker", ["N/A", "n/a", "N/a"])
def test_grade_value_recognises_n_slash_a_case_insensitively(marker: str) -> None:
    from lemely.io.threshold_pdf import _grade_value

    assert _grade_value(marker, "irrelevant line") is None


def test_an_unrecognised_grade_cell_is_omitted_and_logged_rather_than_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A convention this parser has never seen (here, junk "??") must not
    raise. It is treated as not-applicable, exactly like a dash or "N/A",
    and the drop is logged so it stays visible rather than silent."""
    from lemely.io.threshold_pdf import _grade_value

    _reenable_logger()
    with caplog.at_level("WARNING", logger="lemely.io.threshold_pdf"):
        value = _grade_value("??", "Component 11 40 ?? 21 18 16 15 14 13")
    assert value is None
    assert any("unrecognised grade cell" in record.message for record in caplog.records)


@pytest.mark.parametrize(
    ("row", "max_mark_column"),
    [
        ("QZ 40 130 106 84", False),  # too short for the header
        ("QZ 21, x1 106 84 62 50 38 26 14 12", False),  # no valid component list
        ("QZ m9 21 106 84 62 50 38 26 14 12", True),  # non-numeric maximum mark
        ("QZ 21 ?? 84 62 50 38 26 14 12", False),  # unrecognised grade cell
    ],
)
def test_a_warning_never_quotes_the_document(
    caplog: pytest.LogCaptureFixture, row: str, max_mark_column: bool
) -> None:
    """A run log may be read by anyone with console access: a skipped row is
    described by its length, never by its text."""
    from lemely.io.threshold_pdf import _parse_option_row

    _reenable_logger()
    with caplog.at_level("WARNING", logger="lemely.io.threshold_pdf"):
        _parse_option_row(row, _GRADES_8, has_max_mark_column=max_mark_column)
    messages = [record.getMessage() for record in caplog.records]
    assert messages
    assert not any("QZ" in m or "??" in m for m in messages)


def test_option_row_with_a_junk_grade_cell_does_not_raise() -> None:
    """The exact call path that used to crash on "N/A": a full option row
    parsed end to end, with one cell replaced by junk instead of a
    recognised not-applicable marker."""
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "BX 21, 41, 51 ?? 106 84 62 50 38 26 14", _GRADES_8, has_max_mark_column=False
    )
    assert option is not None
    assert "A*" not in option.thresholds
    assert option.thresholds["A"] == 106
    # A dropped-because-unreadable cell must be distinguishable from a
    # dropped-because-not-applicable one. Option thresholds are what the
    # target-grade ladder is built from, so a silent drop removes a grade a
    # student could have picked.
    assert option.parse_incomplete is True


def test_a_not_applicable_option_cell_is_not_flagged_as_incomplete() -> None:
    """An en-dash is a real absence ("not applicable at this tier"), not a
    parse failure, and must leave `parse_incomplete` False -- otherwise every
    Core option row would be flagged and the signal would mean nothing."""
    from lemely.io.threshold_pdf import _parse_option_row

    option = _parse_option_row(
        "BX 21, 41, 51 \u2013 106 84 62 50 38 26 14", _GRADES_8, has_max_mark_column=False
    )
    assert option is not None
    assert "A*" not in option.thresholds
    assert option.parse_incomplete is False


# --- 2026 layout: the syllabus table is headed "Combination of weighted components" ---
#
# From June 2026 Cambridge prints no option code. The header wraps over several
# lines ("Maximum" / "Combination of" / "weighted A* A B ..." / "components" /
# "mark") and each row is the component list, then the maximum mark, then the
# grades. A parser that knows only the "Option ..." headers reads every 2026
# document as having no syllabus-level thresholds and says nothing.

_GRADES_6 = ["A*", "A", "B", "C", "D", "E"]


@pytest.fixture(scope="module")
def s26_maths() -> tuple[list, list]:
    """0580 June 2026: eight grades, two-component combinations and a lone "50"."""
    return parse_threshold_pdf((FIXTURES / "0580_s26_gt.pdf").read_bytes())


@pytest.fixture(scope="module")
def s26_biology() -> tuple[list, list]:
    """0610 June 2026: three-component combinations, 17 rows."""
    return parse_threshold_pdf((FIXTURES / "0610_s26_gt.pdf").read_bytes())


def test_the_weighted_components_header_yields_the_syllabus_thresholds(
    s26_maths: tuple[list, list],
) -> None:
    components, options = s26_maths
    assert len(components) == 13
    assert len(options) == 7
    by_components = {tuple(o.component_numbers): o for o in options}
    assert set(by_components) == {
        (11, 31),
        (12, 32),
        (13, 33),
        (21, 41),
        (22, 42),
        (23, 43),
        (50,),
    }
    extended = by_components[(21, 41)]
    assert extended.max_mark_after_weighting == 200
    assert extended.thresholds == {
        "A*": 162,
        "A": 138,
        "B": 114,
        "C": 90,
        "D": 73,
        "E": 56,
    }
    core = by_components[(11, 31)]
    assert core.max_mark_after_weighting == 160
    assert core.thresholds == {"C": 82, "D": 68, "E": 55, "F": 42, "G": 29}
    assert all(not o.parse_incomplete for o in options)


def test_a_lone_component_option_keeps_its_own_maximum_mark(
    s26_maths: tuple[list, list],
) -> None:
    """ "50 90 82 75 ..." is the component, then the maximum: it is not a
    one-mark-wide shift of the grade columns."""
    _, options = s26_maths
    practical = next(o for o in options if o.component_numbers == [50])
    assert practical.max_mark_after_weighting == 90
    assert practical.thresholds["A*"] == 82
    assert practical.thresholds["G"] == 27


def test_three_component_weighted_rows_parse(s26_biology: tuple[list, list]) -> None:
    _, options = s26_biology
    assert len(options) == 17
    row = next(o for o in options if o.component_numbers == [27, 41, 61])
    assert row.max_mark_after_weighting == 200
    assert row.thresholds == {
        "A*": 166,
        "A": 138,
        "B": 110,
        "C": 83,
        "D": 73,
        "E": 64,
        "F": 55,
        "G": 46,
    }


def test_the_weighted_option_codes_are_distinct_within_a_document(
    s26_biology: tuple[list, list],
) -> None:
    """The store keys an option by its code. This layout prints none, so the
    code is the combination itself, and two combinations must never share one."""
    _, options = s26_biology
    codes = [o.option_code for o in options]
    assert len(set(codes)) == len(codes) == 17
    assert next(o for o in options if o.component_numbers == [11, 31, 51]).option_code == "11+31+51"


def test_weighted_row_with_one_component() -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    option = _parse_weighted_row("50 90 78 69 60 51 42 33", _GRADES_6)
    assert option is not None
    assert option.option_code == "50"
    assert option.component_numbers == [50]
    assert option.max_mark_after_weighting == 90
    assert option.thresholds == {"A*": 78, "A": 69, "B": 60, "C": 51, "D": 42, "E": 33}


@pytest.mark.parametrize("component_field", ["11, 21, 31", "11,21,31", "11,21, 31"])
def test_weighted_row_comma_spacing_is_immaterial(component_field: str) -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    option = _parse_weighted_row(f"{component_field} 200 160 129 98 67 56 46", _GRADES_6)
    assert option is not None
    assert option.component_numbers == [11, 21, 31]
    assert option.max_mark_after_weighting == 200
    assert option.thresholds["A*"] == 160


@pytest.mark.parametrize(
    "line",
    [
        "Component 11 40 25 20 16 14 12",  # a component line
        "Note for regions that receive percentage uniform marks (PUMs):",
        "© Cambridge University Press & Assessment 2026",
        "2",  # a page number
        "",
    ],
)
def test_weighted_row_parser_ignores_everything_that_is_not_a_row(line: str) -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    assert _parse_weighted_row(line, _GRADES_6) is None


def test_a_weighted_row_with_a_dash_is_a_real_absence() -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    option = _parse_weighted_row("11, 31 160 \u2013 \u2013 \u2013 82 68 55 42 29", _GRADES_8)
    assert option is not None
    assert option.thresholds == {"C": 82, "D": 68, "E": 55, "F": 42, "G": 29}
    assert option.parse_incomplete is False


def test_a_weighted_row_with_a_junk_cell_is_flagged_not_raised() -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    option = _parse_weighted_row("21, 41 200 ?? 138 114 90 73 56 \u2013 \u2013", _GRADES_8)
    assert option is not None
    assert "A*" not in option.thresholds
    assert option.parse_incomplete is True


@pytest.mark.parametrize(
    "line",
    [
        "11, 31 160 82 68",  # too short for the header
        "11, x1 160 \u2013 \u2013 \u2013 82 68 55 42 29",  # no valid component list
        "11, 31 m9 \u2013 \u2013 \u2013 82 68 55 42 29",  # non-numeric maximum mark
    ],
)
def test_a_malformed_weighted_row_is_dropped_with_a_warning_that_never_quotes_it(
    caplog: pytest.LogCaptureFixture, line: str
) -> None:
    from lemely.io.threshold_pdf import _parse_weighted_row

    _reenable_logger()
    with caplog.at_level("WARNING", logger="lemely.io.threshold_pdf"):
        assert _parse_weighted_row(line, _GRADES_8) is None
    messages = [record.getMessage() for record in caplog.records]
    assert messages
    assert not any("x1" in m or "m9" in m for m in messages)


def test_a_weighted_header_without_a_star_is_not_a_header() -> None:
    """Only the syllabus-level table carries A*: a "weighted" line without it is
    some other text, and the rows after it must not be read as options."""
    from lemely.io.threshold_pdf import _WEIGHTED_HEADER

    assert _WEIGHTED_HEADER.match("weighted A* A B C D E F G")
    assert _WEIGHTED_HEADER.match("weighted A B C D E") is None
    assert _WEIGHTED_HEADER.match("weighted components") is None
