"""One rule for a precondition the privilege-barrier tests need: skip locally, fail in CI.

Grants are the only barrier on the missing-pages tables (this project enables no RLS), so a CI run
that silently skips the tests proving them would stay green with the barrier gone. ``CI`` is set
by GitHub Actions; ``.github/workflows/ci.yml`` creates the roles these tests need before pytest.
"""

from __future__ import annotations

import os

import pytest


def running_in_ci() -> bool:
    return "CI" in os.environ


def require_or_fail_in_ci(ok: bool, reason: str) -> None:
    """Return when ``ok``; otherwise skip locally and fail when ``CI`` is set."""
    if ok:
        return
    if running_in_ci():
        pytest.fail(f"{reason} (CI must provide it; this test is not allowed to skip in CI)")
    pytest.skip(reason)
