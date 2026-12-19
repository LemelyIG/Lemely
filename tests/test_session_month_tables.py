"""Every session-month lookup table covers every month the database enum allows.

PR #458 added ``january`` to ``SessionMonth`` and ``"January"`` to ``SessionMonthLabel``. The
review found two label tables (``class_exams`` and ``subject_paths``) still holding four
months: one stored January record then made ``ExamIdentity.key`` raise ``KeyError`` and took
the teacher's class-exam list down with it.

Three guards, so the next month added fails loudly instead of in production:

* a source scan finds every dict in ``lemely/`` that maps session months, and refuses one
  that is neither listed as complete nor exempt with a reason;
* each complete table is checked against the whole enum and the whole label list;
* the class-exam key round-trips for every label and for Pearson codes, not only Cambridge's.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import get_args

import pytest

from lemely.core import coverage_window
from lemely.core.class_exams import ExamIdentity, parse_exam_key
from lemely.core.exam_codes import SessionMonthLabel
from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import SESSION_MONTH_LABELS, SessionMonth
from lemely.web.subject_paths import paper_code_label, session_label

ROOT = Path(__file__).resolve().parents[1]
LABELS: tuple[str, ...] = get_args(SessionMonthLabel)

#: Tables that must hold every session month: ``"<path>::<NAME>" -> module.attr``.
COMPLETE: frozenset[str] = frozenset(
    {
        "lemely/core/class_exams.py::_SESSION_SLUG",
        "lemely/core/class_exams.py::_SESSION_SHORT",
        "lemely/db/models/enums.py::SESSION_MONTH_LABELS",
        "lemely/db/practice_hub_repo.py::_MONTH_RANK",
        "lemely/io/grade_boundaries.py::_SESSION_CODE",
        "lemely/io/grade_boundaries.py::_SESSION_CODE_BY_MONTH",
        "lemely/io/grade_boundaries.py::_MONTH_BY_LABEL",
        "lemely/web/routers/paper_result.py::_SHORT_MONTH",
        "lemely/web/subject_paths.py::_SESSION_SHORT",
    }
)

#: Tables that are Cambridge-only or admin-owned by design, each with the reason.
_ADMIN = "admin console: january lands with #460"
_PEARSON = "Pearson's own series words (january, june, november): no Feb/Mar or specimen"
_PEARSON_TIMETABLE = "Pearson's summer and November timetables only: it publishes no January one"
EXEMPT: dict[str, str] = {
    "lemely/core/coverage_window.py::MONTH_OF_LABEL": "display labels; a specimen is no series",
    "lemely/core/coverage_window.py::NOT_PUBLIC_FROM": "a board's first restricted series",
    "lemely/core/coverage_window.py::NO_THRESHOLDS": "series whose boundaries were never published",
    "lemely/core/coverage_window.py::PUBLISHED_AFTER": "stored-month names; checked below",
    "lemely/core/coverage_window.py::_ORDER": "stored-month names; checked below",
    "lemely/core/coverage_window.py::_SESSION_LETTER": "stored-month names; checked below",
    "lemely/core/waitlist.py::_SESSION_LABEL": "waitlist sittings: May/June and Oct/Nov only",
    "lemely/db/pearson_paper.py::SESSION_BY_LETTER": "Pearson stem letters: no Feb/Mar or specimen",
    "lemely/io/grade_boundaries.py::_MONTH_NUMBER": "a specimen has no place in the year",
    "lemely/db/scheme_corpus_repo.py::_CAIE_LETTER_BY_MONTH": "Cambridge stem letters",
    "lemely/io/ciegt.py::_SESSIONS": "CIEGT (Cambridge) session codes",
    "lemely/io/det/pearson.py::_SERIES_BY_WORD": "Pearson cover words to PearsonSeries",
    "lemely/io/det/pearson.py::_SAT_INSTEAD": "Pearson's cancelled May/June 2020 series",
    "lemely/io/det/pearson.py::_STORED_MONTH": "PearsonSeries to month: Pearson has no Feb/Mar",
    "lemely/io/det/pearson_files.py::_EXAM_MONTHS": "Pearson file-date months, per PearsonSeries",
    "lemely/io/metadata.py::_SESSION_MONTHS": "Cambridge stem letters",
    "lemely/io/timetable_pdf.py::_SESSION_OF": "Cambridge timetable month names",
    "lemely/reference_admin/anomalies/rules.py::_RANK": _ADMIN,
    "lemely/reference_admin/coverage.py::LETTERS": _ADMIN,
    "lemely/reference_admin/coverage.py::_TIMETABLED": _ADMIN,
    "lemely/reference_admin/sources/timetable.py::_WINDOWS": _ADMIN,
    "lemely/reference_admin/sources/pearson_thresholds.py::SERIES_WORDS": _PEARSON,
    "lemely/reference_admin/sources/pearson_timetable.py::_SERIES_BY_WORD": _PEARSON_TIMETABLE,
    "lemely/reference_admin/sources/pearson_timetable.py::_WINDOWS": _PEARSON_TIMETABLE,
    "lemely/web/routers/admin_reference.py::_MONTHS": _ADMIN,
}

_MONTH_NAMES = {"May/June", "may_june"}
_MONTH_ATTRS = {"may_june", "MAY_JUNE"}


def _maps_session_months(node: ast.Dict) -> bool:
    for part in (*node.keys, *node.values):
        if part is None:
            continue
        for inner in ast.walk(part):
            if isinstance(inner, ast.Constant) and inner.value in _MONTH_NAMES:
                return True
            if isinstance(inner, ast.Attribute) and inner.attr in _MONTH_ATTRS:
                return True
    return False


def _found_tables() -> dict[str, int]:
    found: dict[str, int] = {}
    for path in sorted((ROOT / "lemely").rglob("*.py")):
        if "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Assign):
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target, value = node.target, node.value
            else:
                continue
            if isinstance(value, ast.Dict) and _maps_session_months(value):
                found[f"{path.relative_to(ROOT).as_posix()}::{ast.unparse(target)}"] = node.lineno
    return found


def _table(spec: str) -> dict[object, object]:
    path, name = spec.split("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    table: dict[object, object] = getattr(module, name)
    return table


def test_every_session_month_table_is_known() -> None:
    found = _found_tables()
    unknown = sorted(set(found) - COMPLETE - set(EXEMPT))
    assert not unknown, (
        "A dict maps session months but is neither a COMPLETE table nor an EXEMPT one with a "
        f"reason (add january to it, or list it above): {unknown}"
    )
    stale = sorted((COMPLETE | set(EXEMPT)) - set(found))
    assert not stale, f"Listed here but no longer in lemely/: {stale}"


@pytest.mark.parametrize("spec", sorted(COMPLETE))
def test_a_complete_table_holds_every_month_the_database_allows(spec: str) -> None:
    keys = set(_table(spec))
    expected: set[object] = (
        set(SessionMonth) if keys and isinstance(next(iter(keys)), SessionMonth) else set(LABELS)
    )
    assert expected - keys == set(), f"{spec} is missing {sorted(map(str, expected - keys))}"


def test_the_label_list_and_the_enum_agree() -> None:
    assert set(SESSION_MONTH_LABELS) == set(SessionMonth)
    assert set(SESSION_MONTH_LABELS.values()) == set(LABELS)


# --- the coverage window: every real series, January included ----------------------------


def test_the_coverage_window_places_every_real_series() -> None:
    """A month the window cannot place is never judged: a January 2018 paper would slip past
    the "too old" refusal and be marked. Specimen is no series and is left out on purpose."""
    series = {month.value for month in SessionMonth} - {SessionMonth.specimen.value}
    assert set(coverage_window.PUBLISHED_AFTER) == series
    assert set(coverage_window._ORDER) == series
    assert set(coverage_window._SESSION_LETTER) == series
    assert set(coverage_window.MONTH_OF_LABEL.values()) == series
    assert set(coverage_window.MONTH_OF_LABEL) == {
        SESSION_MONTH_LABELS[month] for month in SessionMonth if month is not SessionMonth.specimen
    }


def test_a_january_paper_is_judged_against_the_window() -> None:
    today = coverage_window.date(2026, 12, 1)
    too_old = coverage_window.refusal("4MA1", "edexcel", "January", 2015, today=today)
    assert too_old == coverage_window.too_old_message(coverage_window.first_year("4MA1"))
    assert coverage_window.refusal("4MA1", "edexcel", "January", 2016, today=today) is None
    assert coverage_window.refusal("4MA1", "edexcel", "January", 2023, today=today) is None
    own = coverage_window.refusal("4MA1", "edexcel", "January", 2015, today=today, own_scheme=True)
    assert own is None


# --- the class-exam key, for every month and for Pearson codes --------------------------


@pytest.mark.parametrize("code", ["0580", "4MA1", "4WM"])
@pytest.mark.parametrize("month", LABELS)
@pytest.mark.parametrize("year", [2023, None])
def test_the_class_exam_key_round_trips(code: str, month: str, year: int | None) -> None:
    identity = ExamIdentity(code, 4, 2, month, year)  # type: ignore[arg-type]
    assert parse_exam_key(identity.key) == identity
    assert identity.session_label  # no KeyError, never empty


@pytest.mark.parametrize(
    "key", ["4MA1-1h-jan-2023", "4XMA1-11-mj-2023", "4M-11-mj-2023", "0580-42-mj"]
)
def test_a_malformed_exam_key_is_none(key: str) -> None:
    assert parse_exam_key(key) is None


@pytest.mark.parametrize("code", ["0580", "4MA1", "4WM"])
@pytest.mark.parametrize("month", LABELS)
def test_a_student_path_label_never_raises(code: str, month: str) -> None:
    metadata = ExamMetadata(
        subject_code=code,
        paper_number=1,
        paper_variant=1,
        session_month=month,  # type: ignore[arg-type]
        session_year=2023,
    )
    assert session_label(metadata).endswith("2023")
    assert paper_code_label(metadata).startswith(f"{code}/11")
