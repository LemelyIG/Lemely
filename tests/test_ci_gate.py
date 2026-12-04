"""The skip-locally, fail-in-CI rule for the privilege-barrier tests (``tests/ci_gate.py``)."""

from __future__ import annotations

import pytest

from tests.ci_gate import require_or_fail_in_ci, running_in_ci


def test_a_met_precondition_returns_in_ci_and_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in (None, "true"):
        if value is None:
            monkeypatch.delenv("CI", raising=False)
        else:
            monkeypatch.setenv("CI", value)
        require_or_fail_in_ci(True, "present")


def test_a_missing_precondition_skips_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="anon is missing"):
        require_or_fail_in_ci(False, "anon is missing")


def test_a_missing_precondition_fails_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="anon is missing"):
        require_or_fail_in_ci(False, "anon is missing")


@pytest.mark.parametrize(("value", "expected"), [("true", True), ("false", True), ("", True)])
def test_ci_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: bool
) -> None:
    monkeypatch.setenv("CI", value)
    assert running_in_ci() is expected
