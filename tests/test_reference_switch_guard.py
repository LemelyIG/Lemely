"""A subject cannot be switched on while its window has red cells (launch lane L3)."""

# ruff: noqa: F401, F811
from __future__ import annotations

from datetime import date
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import coverage as coverage_module
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change, Issue
from tests.reference_admin_db import admin, engine, sm
from tests.test_reference_coverage import (
    LATE,
    _component,
    _draft,
    _exec,
    _paper,
    _syllabus,
    _threshold,
)

CATALOGUE = REGISTRY["catalogue"]


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coverage_module, "today_utc", lambda: LATE)


def _subject(*, active: bool) -> dict[str, Any]:
    return {
        "kind": "subject",
        "code": "0606",
        "name": "Add Maths",
        "board": "caie",
        "active": active,
        "qualificationLevel": None,
        "syllabusVersion": None,
        "sourceUrl": None,
    }


def _switch(*, active: bool = True) -> Change:
    row = _subject(active=active)
    return Change(dataset="catalogue", key=CATALOGUE.key(row), op="upsert", payload=row)


def _errors(
    sm: sessionmaker[Session], *, staging: bool, context: list[Change] | None = None
) -> list[Issue]:
    with sm() as s:
        issues = CATALOGUE.validate(s, [_switch()], staging=staging, context=context or [])
    return [i for i in issues if i.level == "error"]


def _load_every_session(
    sm: sessionmaker[Session],
    *,
    skip: tuple[str, int] | None = None,
    no_thresholds: tuple[str, int] | None = None,
) -> None:
    """One syllabus paper, and every window session of it fully loaded (but ``skip``).

    ``no_thresholds`` is a session whose grade boundaries are left out, as Cambridge's June 2020.
    """
    _syllabus(sm, 1)
    for year in range(2019, 2027):
        for month in ("may_june", "oct_nov"):
            if (month, year) == skip or (month, year) == ("oct_nov", 2026):
                continue
            _paper(sm, 1, 1, month=month, year=year)
            if (month, year) != no_thresholds:
                _threshold(sm, 1, 1, month=month, year=year)
    _exec(
        sm,
        "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance) "
        "SELECT id, 80, '{}', NULL FROM papers",
    )
    _exec(
        sm,
        "INSERT INTO corpus_files (sha256, kind, paper_id, filename, content_type, bytes, origin) "
        "SELECT md5(id::text) || md5(id::text), 'question_paper', id, 'q.pdf', "
        "'application/pdf', 1, 'x' FROM papers",
    )


def _switched_off(sm: sessionmaker[Session]) -> None:
    _exec(sm, "UPDATE subjects SET active = false")


@pytest.mark.parametrize("staging", [True, False])
def test_switching_on_with_red_cells_is_refused_and_says_which(
    sm: sessionmaker[Session], staging: bool
) -> None:
    _syllabus(sm, 1)  # the window expects paper 1 in every series; nothing is loaded
    _switched_off(sm)
    [issue] = _errors(sm, staging=staging)
    assert issue.field == "active"
    assert issue.row == 0
    assert "0606 can't be switched on yet" in issue.message
    for named in ("Grade boundaries", "Mark schemes", "Question papers", "s19", "w19"):
        assert named in issue.message


@pytest.mark.parametrize("staging", [True, False])
def test_switching_on_with_no_catalogue_papers_is_refused(
    sm: sessionmaker[Session], staging: bool
) -> None:
    # No syllabus paper and no paper row: the window has no expected cell, so none can be red.
    _switched_off(sm)
    [issue] = _errors(sm, staging=staging)
    assert issue.field == "active"
    assert issue.row == 0
    assert issue.message == "Load this subject's catalogue first."


def test_a_subject_already_on_with_no_catalogue_papers_is_not_blocked(
    sm: sessionmaker[Session],
) -> None:
    assert _errors(sm, staging=True) == []
    assert _errors(sm, staging=False) == []


def test_switching_on_a_fully_loaded_window_is_allowed(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm)
    _switched_off(sm)
    assert _errors(sm, staging=True) == []
    assert _errors(sm, staging=False) == []


def test_one_red_cell_anywhere_in_the_window_refuses(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm, skip=("may_june", 2020))
    _switched_off(sm)
    [issue] = _errors(sm, staging=True)
    assert "s20" in issue.message
    assert "s21" not in issue.message


@pytest.mark.parametrize("staging", [True, False])
def test_june_2020_grade_boundaries_are_never_required(
    sm: sessionmaker[Session], staging: bool
) -> None:
    # Cambridge published none: the switch-on must not wait for rows nobody can load.
    _load_every_session(sm, no_thresholds=("may_june", 2020))
    _switched_off(sm)
    assert _errors(sm, staging=staging) == []


def test_june_2020_exemption_does_not_hide_another_red_cell(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm, no_thresholds=("may_june", 2020))
    _exec(
        sm,
        "DELETE FROM component_thresholds WHERE session_year = 2024 AND session_month = 'may_june'",
    )
    _switched_off(sm)
    [issue] = _errors(sm, staging=False)
    assert "Grade boundaries: s24" in issue.message
    assert "s20" not in issue.message


def test_june_2020_exemption_is_for_grade_boundaries_only(sm: sessionmaker[Session]) -> None:
    # The mark schemes and papers of s20 are published, so they are still expected.
    _load_every_session(sm, skip=("may_june", 2020), no_thresholds=("may_june", 2020))
    _switched_off(sm)
    [issue] = _errors(sm, staging=False)
    assert "Grade boundaries" not in issue.message
    assert "Mark schemes: s20" in issue.message
    assert "Question papers: s20" in issue.message


def test_a_session_still_to_come_is_not_red(sm: sessionmaker[Session]) -> None:
    # w26 is not published until 1 Feb 2027: the loaded window above leaves it empty.
    _load_every_session(sm)
    _switched_off(sm)
    assert _errors(sm, staging=True) == []


def test_rows_drafted_for_the_gap_count_as_ready(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm)
    _exec(
        sm,
        "DELETE FROM component_thresholds WHERE session_year = 2024 AND session_month = 'may_june'",
    )
    _switched_off(sm)
    assert _errors(sm, staging=True)  # red: nothing drafted
    _draft(sm, "grade_boundaries", _component(1, 1))
    assert _errors(sm, staging=True) == []


def test_a_publish_does_not_count_drafts_it_does_not_carry(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm)
    _exec(
        sm,
        "DELETE FROM component_thresholds WHERE session_year = 2024 AND session_month = 'may_june'",
    )
    _switched_off(sm)
    _draft(sm, "grade_boundaries", _component(1, 1))
    # A draft save counts the pending draft as a hint...
    assert _errors(sm, staging=True) == []
    # ...but publishing only the switch-on would put the subject live without that row.
    [issue] = _errors(sm, staging=False)
    assert "Grade boundaries: s24" in issue.message
    carried = Change(
        dataset="grade_boundaries",
        key=REGISTRY["grade_boundaries"].key(_component(1, 1)),
        op="upsert",
        payload=_component(1, 1),
    )
    assert _errors(sm, staging=False, context=[carried]) == []


def test_changes_in_the_same_publish_count_as_ready(sm: sessionmaker[Session]) -> None:
    _load_every_session(sm)
    _exec(
        sm,
        "DELETE FROM component_thresholds WHERE session_year = 2024 AND session_month = 'may_june'",
    )
    _switched_off(sm)
    carried = Change(
        dataset="grade_boundaries",
        key=REGISTRY["grade_boundaries"].key(_component(1, 1)),
        op="upsert",
        payload=_component(1, 1),
    )
    assert _errors(sm, staging=False)
    assert _errors(sm, staging=False, context=[carried]) == []


def test_a_rollback_puts_back_a_live_subject_whatever_its_window_lacks(
    sm: sessionmaker[Session],
) -> None:
    # An admin switched a live subject off by mistake; a cell has since gone red. Putting it
    # back must still work, while a normal switch-on of the same subject is refused.
    _syllabus(sm, 1)  # red everywhere
    _switched_off(sm)
    with sm() as s:
        restored = CATALOGUE.validate(s, [_switch()], restoring=True)
        normal = CATALOGUE.validate(s, [_switch()])
    assert [i for i in restored if i.level == "error"] == []
    assert [i for i in normal if i.level == "error" and i.field == "active"]


def test_a_subject_already_on_is_not_blocked_by_other_edits(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)  # red everywhere, and the subject is already on
    assert _errors(sm, staging=True) == []
    assert _errors(sm, staging=False) == []


def test_switching_off_is_never_blocked(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)
    with sm() as s:
        issues = CATALOGUE.validate(s, [_switch(active=False)], staging=True)
    assert [i for i in issues if i.level == "error"] == []
