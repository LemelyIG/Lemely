"""The window after which a quiet student marking run may be claimed again (issue #296).

A live run confirms its claim at every paid model call and at each processing step, so
the window only has to cover the longest stretch in which a healthy run says nothing. If
it were shorter, a run in the middle of one slow provider request would be claimed over
and the paper paid for twice. This pins the window to the real timeouts it depends on:
raise one of them and this fails until the window is raised with it.
"""

from __future__ import annotations

from datetime import timedelta

import anthropic

from lemely.io.gemini import PAUSE_TAIL_RESERVE_SECONDS, RETRY_WAIT_CAP_SECONDS, RUN_BUDGET_SECONDS
from lemely.io.providers.anthropic_adapter import AnthropicAdapter
from lemely.io.retry_pause import PAUSE_CHECK_SECONDS
from lemely.runtime.config import GeminiSettings, SandboxSettings, TasksSettings
from lemely.web.routers import student

#: The window must be at least this many times the longest healthy silence.
_MARGIN = 2.0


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


def test_a_pause_never_holds_a_call_past_the_worker_timeout() -> None:
    """A pause ends at the latest ``PAUSE_TAIL_RESERVE_SECONDS`` before the run's budget does.

    The budget is the Cloud Tasks dispatch deadline (the worker's ``--timeout``, 1800 s): past
    it the task is killed and the whole paper is lost, not one leaf. What is reserved has to hold
    a request that uses its whole client timeout, which is what the call does after a pause.
    """
    assert TasksSettings().dispatch_deadline_seconds >= RUN_BUDGET_SECONDS
    assert _one_provider_request() <= PAUSE_TAIL_RESERVE_SECONDS
    assert PAUSE_TAIL_RESERVE_SECONDS < RUN_BUDGET_SECONDS  # a fresh run can still wait some
