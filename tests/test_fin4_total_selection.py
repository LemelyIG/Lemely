"""fin4's total check on a paper whose candidate may leave questions out.

5070 Paper 2 until 2022 prints a scheme of four 10-mark Section B questions although the
candidate answers three, so the leaves add up to 85 on a paper "out of 75". The check
counts the best three of the four, as marking does; every other shape and paper is still
compared on its plain leaf total.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from lemely.io.fin4_scheme_parser import SchemeFallbackFailed
from lemely.io.scheme_parse_post import VerificationOutcome, scheme_total
from tests.test_fin4_parser import (
    _METADATA,
    _cached_files,
    _FakeClient,
    _leaf,
    _parser,
    _pdf,
    _Reply,
)

if TYPE_CHECKING:
    from pathlib import Path

SECTION_A = (8, 8, 8, 7, 7, 7)


def _reply(section_b: tuple[int, ...] = (10, 10, 10, 10), *, code: str = "5070") -> _Reply:
    marks = (*SECTION_A, *section_b)
    metadata: dict[str, Any] = _METADATA | {"subject_code": code, "paper_number": 2}
    questions = [_leaf(str(i + 1), m) for i, m in enumerate(marks)]
    return _Reply(json.dumps({"metadata": metadata, "questions": questions}))


def test_the_old_5070_paper_two_scheme_is_accepted_on_its_best_three_of_four(
    tmp_path: Path,
) -> None:
    client = _FakeClient([_reply()])

    scheme = _parser(tmp_path, client, maximum=75)(_pdf(tmp_path))

    assert scheme_total(scheme) == 85  # the scheme prints all four Section B questions
    assert client.phases == ["full"]  # no redo, no verifier: the total already matched
    assert len(_cached_files(tmp_path)) == 1


def test_a_section_b_question_that_breaks_the_rubric_still_fails_closed(tmp_path: Path) -> None:
    client = _FakeClient([_reply((10, 10, 10, 8)), _Reply('{"corrections":[]}')])

    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=75)(_pdf(tmp_path))

    assert info.value.reason == "total_mismatch"
    assert _cached_files(tmp_path) == []
    report = info.value.report
    assert report is not None
    assert report.outcome is VerificationOutcome.MISMATCH
    assert (report.printed_total, report.computed_total) == (75, 83)  # no rubric: plain total


def test_the_same_leaves_on_another_paper_are_still_a_mismatch(tmp_path: Path) -> None:
    client = _FakeClient([_reply(code="0580"), _Reply('{"corrections":[]}')])

    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=75)(_pdf(tmp_path))

    assert info.value.reason == "total_mismatch"
    assert info.value.report is not None
    assert info.value.report.computed_total == 85
