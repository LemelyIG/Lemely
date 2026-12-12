"""The window after which a quiet student marking run may be claimed again (issue #296).

A live run confirms its claim at every paid model call and at each processing step, so
the window only has to cover the longest stretch in which a healthy run says nothing. If
it were shorter, a run in the middle of one slow provider request would be claimed over
and the paper paid for twice. This pins the window to the real timeouts it depends on:
raise one of them and this fails until the window is raised with it.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anthropic
import yaml

from lemely.db.quiz_marking_repo import CLAIM_EXPIRES_AFTER
from lemely.io.gemini import (
    PAUSE_TAIL_RESERVE_SECONDS,
    RETRY_WAIT_CAP_SECONDS,
    WEB_RUN_BUDGET_SECONDS,
    _pause_room_seconds,
    paid_call_guard,
    run_budget,
)
from lemely.io.providers.anthropic_adapter import AnthropicAdapter
from lemely.io.retry_pause import PAUSE_CHECK_SECONDS
from lemely.runtime.config import GeminiSettings, GradingSettings, SandboxSettings, TasksSettings
from lemely.web.routers import student

#: The window must be at least this many times the longest healthy silence.
_MARGIN = 2.0

_DEPLOY = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "deploy.yml"


def _cloud_run_timeout(service: str) -> float:
    """The ``--timeout`` the deploy gives the Cloud Run service named ``service`` (seconds)."""
    steps: list[dict[str, Any]] = yaml.safe_load(_DEPLOY.read_text())["jobs"]["deploy-backend"][
        "steps"
    ]
    matches = [s for s in steps if service in str(s.get("with", {}).get("service", ""))]
    assert len(matches) == 1, f"expected one deploy step for {service}, found {len(matches)}"
    flags = matches[0]["with"]["flags"].split()
    (timeout,) = [f.removeprefix("--timeout=") for f in flags if f.startswith("--timeout=")]
    return float(timeout)


def _one_provider_request() -> float:
    """Seconds one marking request can run: the SDK client's own connect and read timeouts.

    Marking passes no per-request timeout (only flashcards do), so the client's default
    applies, and the adapter builds its client with that default.
    """
    timeout = AnthropicAdapter.from_api_key("test-key").raw.timeout
    assert isinstance(timeout, anthropic.Timeout)
    assert timeout == anthropic.DEFAULT_TIMEOUT
    assert timeout.connect is not None and timeout.read is not None
    return float(timeout.connect + timeout.read)


def _longest_backoff() -> float:
    """The longest stretch of one call's waiting before the guard runs again.

    The retry policy sleeps wait_exponential(multiplier=backoff_seconds, min=1, max=60), never more
    than RETRY_WAIT_CAP_SECONDS, plus up to backoff_seconds of jitter. A provider's Retry-After is
    not in it: it is waited out together by every thread (``SharedPause``), however long, in
    slices of PAUSE_CHECK_SECONDS with the claim check before each, so it adds no silence.
    """
    gemini = GeminiSettings()
    exponential = min(
        RETRY_WAIT_CAP_SECONDS, max(1.0, gemini.backoff_seconds * 2 ** (gemini.max_retries - 1))
    )
    return max(exponential, PAUSE_CHECK_SECONDS) + gemini.backoff_seconds


def _longest_unguarded_work() -> float:
    """The longest non-model stretch of a run: the extraction worker's own timeout."""
    return SandboxSettings().extraction_timeout_seconds


def test_the_window_is_well_beyond_the_longest_stretch_a_live_run_stays_silent() -> None:
    # A request that has used its whole timeout and failed, the backoff before its retry,
    # and the worker stretch that can follow before the next paid call checks again.
    silence = _one_provider_request() + _longest_backoff() + _longest_unguarded_work()

    assert timedelta(seconds=silence * _MARGIN) <= student.MARKING_RUN_STALE_AFTER, (
        f"a live run can be silent for {silence:.0f} s; the window is "
        f"{student.MARKING_RUN_STALE_AFTER.total_seconds():.0f} s and must be at least "
        f"{_MARGIN:g} times that"
    )


def test_the_window_is_not_so_long_that_a_lost_run_waits_an_hour() -> None:
    """A run that died (a deploy, an OOM) is offered again after the window: keep it short."""
    assert timedelta(minutes=45) >= student.MARKING_RUN_STALE_AFTER


def test_a_pause_is_waited_in_slices_no_longer_than_the_longest_backoff() -> None:
    """The claim check is the heartbeat: a slice may not be longer than a backoff already allowed.

    ``tests/test_retry_pause.py`` proves a 300 s pause confirms the claim between slices; this
    pins the slice so a longer one cannot make a pause the longest silence of a run.
    """
    assert PAUSE_CHECK_SECONDS <= RETRY_WAIT_CAP_SECONDS


#: One run per path, with the budget its entry point gives it and the limits that apply to it.
#: A pause may hold a call only inside the tightest of them; each test below checks one.


def _worker_budget() -> float:
    """What the worker's route gives a run: the task's dispatch deadline."""
    return float(TasksSettings().dispatch_deadline_seconds)


def _room_at(elapsed: float, budget: float | None = None) -> float:
    """``_pause_room_seconds()`` ``elapsed`` seconds into a guarded run.

    ``budget`` is the clock its entry point sets (the worker's route does); without one the run
    is a web run, and :func:`paid_call_guard` starts the web's.
    """
    now = 1_000.0
    with patch("lemely.io.gemini.time.monotonic", lambda: now), contextlib.ExitStack() as stack:
        if budget is not None:
            stack.enter_context(run_budget(budget))
        stack.enter_context(paid_call_guard(lambda: None))
        now += elapsed
        return _pause_room_seconds()


def test_the_web_budget_fits_the_public_services_request_and_the_students_claim() -> None:
    """A student's run, or inline quiz marking, ends with the request that carries it.

    ``--timeout=300`` is the tightest limit on this path: the student's claim window is 30
    minutes, the quiz's 45. The budget is what a guarded run gets when nothing says otherwise.
    """
    assert _cloud_run_timeout("lemely-backend-") >= WEB_RUN_BUDGET_SECONDS
    assert timedelta(seconds=WEB_RUN_BUDGET_SECONDS) <= student.MARKING_RUN_STALE_AFTER
    assert timedelta(seconds=WEB_RUN_BUDGET_SECONDS) <= CLAIM_EXPIRES_AFTER


def test_the_worker_budget_fits_the_dispatch_deadline_the_worker_timeout_and_the_quiz_claim() -> (
    None
):
    """A task on the worker may last its dispatch deadline; past the worker's timeout it is killed.

    The whole paper is lost then, not one leaf. The claim a run holds must outlast it, so a run
    never ends with its claim lapsed under it.
    """
    budget = _worker_budget()
    assert budget <= _cloud_run_timeout("lemely-worker-")
    assert timedelta(seconds=budget) <= CLAIM_EXPIRES_AFTER
    assert budget > WEB_RUN_BUDGET_SECONDS  # the one path with room for a long wait


def test_a_wait_on_the_worker_leaves_a_whole_request_inside_the_budget_at_any_moment() -> None:
    """Worst case: a pause at the end of what is allowed, then one request at its whole timeout."""
    budget = _worker_budget()
    assert _one_provider_request() <= PAUSE_TAIL_RESERVE_SECONDS
    for elapsed in range(0, int(budget), 25):
        room = _room_at(float(elapsed), budget)
        if room > RETRY_WAIT_CAP_SECONDS:
            assert elapsed + room + _one_provider_request() <= budget, f"at {elapsed} s"
            assert elapsed + room + PAUSE_TAIL_RESERVE_SECONDS <= budget, f"at {elapsed} s"
    assert _room_at(0.0, budget) == budget - PAUSE_TAIL_RESERVE_SECONDS


def test_a_web_run_waits_no_longer_than_the_old_cap_because_no_longer_wait_fits() -> None:
    """One request can take 605 s and the request that carries a web run ends at 300 s.

    So a pause longer than the cap cannot be shown to leave a request room to finish; the web
    path gets the floor, which is what every call waited before the shared pause. The floor is a
    backoff the silence sum already counts, so the claim window needs no more.
    """
    assert WEB_RUN_BUDGET_SECONDS < PAUSE_TAIL_RESERVE_SECONDS
    for elapsed in (0.0, 100.0, 299.0, 600.0):
        assert _room_at(elapsed) == RETRY_WAIT_CAP_SECONDS


def test_a_run_with_no_clock_waits_no_longer_than_the_old_cap_and_its_row_stays_alive() -> None:
    """A teacher's run, or the CLI: nothing confirms a claim during a wait, so none may be long.

    The teacher row is reclaimable once its ``updated_at`` is 900 s old and nothing writes it
    while a call waits. The floor is the 60 s the silence sum already holds, so that window
    covers the worst healthy silence (with the margin it always had: nothing here adds to it).
    """
    assert _pause_room_seconds() == RETRY_WAIT_CAP_SECONDS
    silence = _one_provider_request() + _longest_backoff() + _longest_unguarded_work()
    assert silence <= GradingSettings().stale_run_after_seconds


def test_no_run_waits_longer_than_a_slice_between_two_checks_of_its_claim() -> None:
    """The worst silence a guarded run keeps is the same 847 s wherever it runs.

    A wait of any length is cut into slices with the claim check before each, so it adds a slice
    and no more; the quiz claim must cover that silence with the same margin the student's has.
    """
    silence = _one_provider_request() + _longest_backoff() + _longest_unguarded_work()
    assert timedelta(seconds=silence * _MARGIN) <= CLAIM_EXPIRES_AFTER
