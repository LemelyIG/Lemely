"""The server-side "pages are missing" rule (design v17 §0, owner decision C).

Pages are missing when there are fewer photos than the paper's printed non-blank pages (the cover
counts). An unknown count, or an unknown paper, is never flagged: unflagged means the ordinary path,
which is the fail-closed outcome for a paid action.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

from lemely.core.missing_pages import page_check as page_check_module
from lemely.core.missing_pages.formats import ConfirmedPaper
from lemely.core.missing_pages.page_check import PageCheck, page_check
from lemely.io.question_paper_pages import QuestionPaperPages, paper_pages

# 20 printed pages, 2 of them blank: a complete set of photos is 18 (the cover counts).
EXPECTED = QuestionPaperPages(total_pages=20, blank_pages=2)


def test_exactly_the_printed_non_blank_pages_is_not_flagged() -> None:
    assert page_check(18, EXPECTED) == PageCheck(flagged=False, have=18, expected_min=18)


def test_one_photo_short_is_flagged() -> None:
    assert page_check(17, EXPECTED) == PageCheck(flagged=True, have=17, expected_min=18)


def test_more_photos_than_pages_is_not_flagged() -> None:
    assert page_check(25, EXPECTED).flagged is False


def test_blank_pages_may_be_left_out_and_the_paper_is_still_complete() -> None:
    assert page_check(18, EXPECTED).flagged is False  # the 2 blank pages were not photographed
    assert page_check(20, EXPECTED).flagged is False  # or they were


def test_the_cover_counts() -> None:
    # A paper of 4 printed pages with no blank ones needs 4 photos; 3 means one is missing.
    four = QuestionPaperPages(total_pages=4, blank_pages=0)
    assert page_check(3, four).flagged is True
    assert page_check(4, four).flagged is False


def test_an_unknown_paper_is_not_flagged() -> None:
    assert page_check(1, None) == PageCheck(flagged=False, have=1, expected_min=None)


def test_an_unknown_photo_count_is_not_flagged() -> None:
    assert page_check(None, EXPECTED) == PageCheck(flagged=False, have=None, expected_min=18)


def test_both_unknown_is_not_flagged() -> None:
    assert page_check(None, None) == PageCheck(flagged=False, have=None, expected_min=None)


@pytest.mark.parametrize("have", [0, -1, True, False])
def test_a_count_that_is_not_a_real_count_is_unknown_not_flagged(have: object) -> None:
    # A failed PDF count that comes back 0 must not offer a paid run.
    assert page_check(have, EXPECTED).flagged is False  # type: ignore[arg-type]
    assert page_check(have, EXPECTED).have is None  # type: ignore[arg-type]


@dataclass(frozen=True)
class _Printed:
    total_pages: int
    blank_pages: int


@pytest.mark.parametrize(
    "printed",
    [_Printed(0, 0), _Printed(-3, 0), _Printed(10, -1), _Printed(5, 5), _Printed(5, 9)],
)
def test_nonsense_page_facts_are_unknown_not_flagged(printed: _Printed) -> None:
    result = page_check(1, printed)
    assert result.flagged is False
    assert result.expected_min is None


def test_any_object_with_the_two_counts_will_do() -> None:
    assert page_check(5, _Printed(10, 1)).flagged is True


def test_the_result_is_frozen() -> None:
    with pytest.raises(AttributeError):
        page_check(1, EXPECTED).flagged = True  # type: ignore[misc]


# --- the real page table, through the confirmed paper -------------------------------------------


def _facts(paper: ConfirmedPaper) -> QuestionPaperPages | None:
    return paper_pages(
        paper.syllabus, paper.component, paper.variant, paper.session_label, paper.year
    )


def test_the_shipped_page_table_is_reachable_from_a_confirmed_paper() -> None:
    paper = ConfirmedPaper("caie", "0580", 1, 2, "m", 2019)  # a row of the shipped data file
    facts = _facts(paper)
    assert facts is not None
    printed = facts.total_pages - facts.blank_pages
    assert page_check(printed - 1, facts).flagged is True
    assert page_check(printed, facts).flagged is False


def test_a_confirmed_paper_outside_the_shipped_table_is_not_flagged() -> None:
    # 0606 and 9709 are launch papers, but the page table has none of their papers yet.
    paper = ConfirmedPaper("caie", "0606", 1, 1, "s", 2025)
    facts = _facts(paper)
    assert facts is None
    assert page_check(1, facts).flagged is False


# --- the module stays pure ----------------------------------------------------------------------


def test_the_rule_imports_nothing_from_io_db_or_web() -> None:
    tree = ast.parse(Path(page_check_module.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    } | {a.name for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
    assert not [
        name
        for name in imported
        if name.startswith(("lemely.io", "lemely.db", "lemely.web", "sqlalchemy"))
    ]
