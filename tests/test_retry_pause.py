"""One shared pause for a provider's long ``Retry-After`` (owner decision 97, PR #437 follow-up).

Parallel marking sends several calls at once, so one 429 reaches all of them together. A hint
the policy cannot wait out used to fail the refused call and, within seconds, every call that
followed it. Now every thread of one client waits out the provider's hint together: the hint
sets one "not before" time per model, and each thread waits for it before its next attempt,
whether it was refused or not.

How long a pause may hold a call is the time left in the run's own clock (``run_budget``): the
Cloud Tasks worker gives its run the dispatch deadline, and a web run gets the request's 300 s,
too short to hold a request after a long wait. Where there is no clock, or too little of one, a
call waits a hint up to the old 60 s cap and no more. ``fake_time`` runs as a worker run does;
``bare_time`` has no clock at all.

Time is fake throughout. ``FakeClock`` replaces ``time.monotonic`` and ``time.sleep``: a sleep
moves the clock and takes no real time. A thread that "arrives mid-pause" is a call started
from inside the first call's sleep, so the order of events does not depend on thread timing.
No model call is made: the SDK client is a fake.
"""

from __future__ import annotations

import contextvars
import json
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import date
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AIMarkResponse, ExtractedAnswer, ExtractedAnswers
from lemely.io import correction_ai
from lemely.io import gemini as gemini_module
from lemely.io.correction_ai import correct_paper
from lemely.io.gemini import (
    GeminiClient,
    _reset_process_counters,
    paid_call_guard,
    record_calls,
    run_budget,
    set_call_context,
    stop_waits_on,
)
from lemely.io.llm.errors import TransientCallError
from lemely.io.marking_fanout import run_groups
from lemely.io.retry_pause import SharedPause
from lemely.runtime.config import Settings
from lemely.runtime.errors import CostCeilingError, PauseInterruptedError, RunStopError
from tests.gemini_fakes import FakeClock, make_settings

_HAIKU = "claude-haiku-5-5"
_SONNET = "claude-sonnet-5-5"
#: What the Cloud Tasks worker gives a run (its ``--timeout``, the dispatch deadline). Only a run
#: on that path may wait out a hint beyond the old 60 s cap; ``tests/test_marking_run_window.py``
#: pins the number to the setting and the deploy flag.
_WORKER_BUDGET = 1_800.0
#: Seconds a call may wait for a hint with no run clock behind it: the old per-wait cap.
_OLD_CAP = 60.0
_TODAY = date(2026, 10, 19)
_VALID_MARK = {
    "awarded_marks": 1,
    "confidence": 0.9,
    "matched_point_ids": ["p1"],
    "feedback": "Correct.",
    "point_verdicts": [],
    "addresses_question": "yes",
}
#: What a patched projection promises per request, so ceilings read as counts.
_PROJECTED_USD = 1.0
_PROJECTED_TOKENS = 1_000


@pytest.fixture
def bare_time() -> Iterator[FakeClock]:
    """A fake clock and no run clock: a call made here belongs to no run with a budget."""
    clock = FakeClock()
    with (
        record_calls(),
        patch("lemely.io.gemini._today", lambda: _TODAY),
        patch("lemely.io.gemini.time.monotonic", clock.monotonic),
        patch("lemely.io.gemini.time.sleep", clock.sleep),
    ):
        _reset_process_counters()
        set_call_context(case_key=None)
        yield clock


@pytest.fixture
def fake_time(bare_time: FakeClock) -> Iterator[FakeClock]:
    """The same clock, inside the run clock a worker run has: the 1800 s dispatch deadline."""
    with run_budget(_WORKER_BUDGET):
        yield bare_time


@pytest.fixture
def tmp() -> Iterator[str]:
    with tempfile.TemporaryDirectory() as d:
        yield d


def _settings(tmp: str, **gemini_updates: object) -> Settings:
    s = make_settings(tmp)
    return s.model_copy(
        update={
            "gemini": s.gemini.model_copy(
                update={
                    "backoff_seconds": 0.01,
                    "correction_model": _HAIKU,
                    "escalation_model": None,
                    "correction_shared_prefix": False,
                    **gemini_updates,
                }
            ),
            "anthropic_api_key": SecretStr("test-key"),
        }
    )


def _client(tmp: str, messages: Any = None, **gemini_updates: object) -> GeminiClient:
    fake = SimpleNamespace(messages=messages or MagicMock(), files=MagicMock())
    return GeminiClient(
        _settings(tmp, **gemini_updates),
        _genai_client=MagicMock(),
        _anthropic_client=fake,
        ledger=None,
    )


def _policy(client: GeminiClient, model: str = _HAIKU) -> Any:
    return client._retry_policy(MagicMock(), task_tag="correction", model=model)


def _refused_once(hint: float | None, sent: list[tuple[str, float]], name: str = "a") -> Any:
    """A call whose first attempt meets a 429 with ``hint``; the next one answers."""
    state = {"n": 0}

    def call() -> str:
        state["n"] += 1
        sent.append((name, time.monotonic()))
        if state["n"] == 1:
            raise TransientCallError("429", retry_after=hint)
        return "ok"

    return call


def _status_error(status: int, headers: dict[str, str] | None = None) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers=headers or {})
    return anthropic.RateLimitError(f"status {status}", response=response, body=None)


def _message() -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(_VALID_MARK))],
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=100,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
            output_tokens=50,
            output_tokens_details=SimpleNamespace(thinking_tokens=0),
            cache_creation=None,
        ),
    )


class _Messages:
    """Thread-safe fake ``messages``: the Nth call (1-based) may raise, the rest answer."""

    def __init__(self, raises: dict[int, BaseException] | None = None) -> None:
        self.raises = raises or {}
        self._lock = threading.Lock()
        self.calls = 0

    def create(self, **_kwargs: Any) -> object:
        with self._lock:
            self.calls += 1
            number = self.calls
        if number in self.raises:
            raise self.raises[number]
        return _message()

    def stream(self, **_kwargs: Any) -> object:  # pragma: no cover - never streams here
        raise AssertionError("a marking call must not stream")

    def count_tokens(self, **_kwargs: Any) -> object:  # pragma: no cover
        return SimpleNamespace(input_tokens=1_000)


class TestEveryThreadWaitsTheHintOutTogether:
    def test_a_call_that_arrives_mid_pause_waits_too_and_nobody_retries_early(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        """Call ``a`` is refused for 300 s; call ``b`` was never refused and starts mid-pause."""
        client = _client(tmp)
        sent: list[tuple[str, float]] = []

        def never_refused() -> str:
            sent.append(("b", time.monotonic()))
            return "ok"

        def b_arrives_mid_pause(_seconds: float) -> None:
            assert _policy(client)(never_refused) == "ok"

        fake_time.on_sleep = b_arrives_mid_pause
        assert _policy(client)(_refused_once(300.0, sent)) == "ok"

        refused_at = sent[0][1]
        not_before = refused_at + 300.0
        assert {name for name, _ in sent} == {"a", "b"}
        for name, at in sent[1:]:
            assert at >= not_before, (
                f"{name} sent {not_before - at:.1f} s before the provider's time"
            )

    def test_the_refused_call_itself_never_returns_before_the_time_named(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        sent: list[tuple[str, float]] = []
        assert _policy(_client(tmp))(_refused_once(90.0, sent)) == "ok"
        (_, first), (_, second) = sent
        assert second - first >= 90.0

    def test_a_hint_that_is_waited_out_is_not_a_failure_of_any_call(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        sent: list[tuple[str, float]] = []
        policy = _policy(_client(tmp))
        assert policy(_refused_once(240.0, sent)) == "ok"
        assert len(sent) == 2  # the refusal and the one retry that answered


class TestTheHoldIsScopedToOneModelOnOneClient:
    def test_another_model_on_the_same_client_is_not_held(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        """A 429 on Haiku says nothing about Sonnet's own limit."""
        client = _client(tmp)
        sent: list[tuple[str, float]] = []

        def sonnet_call() -> str:
            sent.append(("sonnet", time.monotonic()))
            return "ok"

        def sonnet_arrives_mid_pause(_seconds: float) -> None:
            assert _policy(client, _SONNET)(sonnet_call) == "ok"

        fake_time.on_sleep = sonnet_arrives_mid_pause
        _policy(client)(_refused_once(300.0, sent))

        refused_at = sent[0][1]
        (sonnet_sent,) = [at for name, at in sent if name == "sonnet"]
        assert sonnet_sent < refused_at + 300.0

    def test_another_client_is_not_held(self, fake_time: FakeClock, tmp: str) -> None:
        """Two clients share nothing: the hold lives on the client that was refused."""
        refused, other = _client(tmp), _client(tmp)
        sent: list[tuple[str, float]] = []

        def other_call() -> str:
            sent.append(("other", time.monotonic()))
            return "ok"

        def other_arrives_mid_pause(_seconds: float) -> None:
            assert _policy(other)(other_call) == "ok"

        fake_time.on_sleep = other_arrives_mid_pause
        _policy(refused)(_refused_once(300.0, sent))

        (other_sent,) = [at for name, at in sent if name == "other"]
        assert other_sent < sent[0][1] + 300.0


class TestTheSharedTime:
    def test_a_later_end_wins_and_an_earlier_one_never_shortens_it(
        self, fake_time: FakeClock
    ) -> None:
        pause = SharedPause()
        assert pause.not_before("m") == 0.0  # never held
        assert pause.hold("m", 100.0) == 1_100.0
        assert pause.hold("m", 10.0) == 1_100.0  # a shorter hint changes nothing
        assert pause.hold("m", 200.0) == 1_200.0
        assert pause.not_before("m") == 1_200.0
        assert pause.not_before("other") == 0.0  # one key never holds another

    def test_threads_holding_at_once_leave_the_latest_end(self, fake_time: FakeClock) -> None:
        pause = SharedPause()
        start = threading.Barrier(8)

        def hold(seconds: float) -> None:
            start.wait(10)
            pause.hold("m", seconds)

        threads = [threading.Thread(target=hold, args=(10.0 * n,)) for n in range(1, 9)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        assert pause.not_before("m") == 1_000.0 + 80.0


class TestTheStopFlagInterruptsAPause:
    def test_a_set_flag_ends_the_wait_and_the_call_is_not_sent(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        stop = threading.Event()
        sent: list[tuple[str, float]] = []

        def arm_the_flag(_seconds: float) -> None:
            # The first sleep is the backoff; the flag is set in the first slice of the pause.
            fake_time.on_sleep = lambda _s: stop.set()

        fake_time.on_sleep = arm_the_flag
        with pytest.raises(PauseInterruptedError), stop_waits_on(stop):
            _policy(_client(tmp))(_refused_once(600.0, sent))

        assert len(sent) == 1  # the retry was never sent
        assert sum(fake_time.slept) < 30.0  # it left the pause, it did not sit it out

    def test_an_interrupted_wait_is_a_stop_of_the_run_not_a_failed_call(self) -> None:
        assert issubclass(PauseInterruptedError, RunStopError)

    def test_a_failed_group_ends_a_paused_group_and_its_own_failure_is_reported(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        client = _client(tmp)
        client._pause.hold(_HAIKU, 600.0)  # a limit another call met is in force
        paused = threading.Event()
        sent: list[tuple[str, float]] = []

        def work(group: str, stop: threading.Event) -> None:
            if group == "failing":
                assert paused.wait(10)
                raise ValueError("the real failure")
            # What `correct_paper` does around a group's calls.
            with stop_waits_on(stop):

                def in_first_slice(_seconds: float) -> None:
                    paused.set()
                    assert stop.wait(10)  # held in the pause until the other group fails

                fake_time.on_sleep = in_first_slice
                _policy(client)(_refused_once(None, sent, "waiting"))

        # Not PauseInterruptedError (a RunStopError, which the report would otherwise prefer).
        with pytest.raises(ValueError, match="the real failure"):
            run_groups(["failing", "waiting"], work, concurrency=2)
        assert sent == []  # the waiting call was never sent

    def test_marking_wires_the_flag_so_a_failed_group_stops_the_paused_one(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        messages = _Messages()
        client = _client(tmp, messages, marking_concurrency=2)
        client._pause.hold(_HAIKU, 600.0)
        paused = threading.Event()
        seen: dict[str, object] = {}

        def mark(_self: Any, question: Any, *_args: Any, **_kwargs: Any) -> AIMarkResponse:
            if question.id == "1":
                assert paused.wait(10)
                raise RunStopError("claim lost")

            def in_first_slice(_seconds: float) -> None:
                paused.set()
                stop = gemini_module._pause_stop.get()
                seen["flag"] = stop  # the group's flag, if marking handed it to this thread
                if stop is not None:
                    stop.wait(10)

            fake_time.on_sleep = in_first_slice
            try:
                _policy(client)(lambda: messages.create())
            except BaseException as exc:
                seen["error"] = exc
                raise
            raise AssertionError("the call went on after the run had failed")

        leaves = 2
        with (
            patch.object(correction_ai.AICorrector, "mark_question", new=mark),
            pytest.raises(RunStopError, match="claim lost"),
        ):
            correct_paper(
                mark_scheme=TestParallelMarkingAfterALongHint()._scheme(leaves),
                extracted_answers=ExtractedAnswers(
                    paper_id="t",
                    source_scan="s.png",
                    answers=[
                        ExtractedAnswer(question_id=str(n), answer=f"a{n}", confidence=0.9)
                        for n in range(1, leaves + 1)
                    ],
                ),
                gemini_client=client,
                expects_pages=False,
            )
        assert seen["flag"] is not None
        assert isinstance(seen["error"], PauseInterruptedError)
        assert messages.calls == 0


class TestTheBoundIsTheTimeLeftInTheRun:
    def test_a_hint_past_the_whole_run_fails_the_call_with_no_wait(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        attempts = {"n": 0}

        def call() -> str:
            attempts["n"] += 1
            raise TransientCallError("429", retry_after=3_600.0)

        with pytest.raises(TransientCallError) as caught:
            _policy(_client(tmp))(call)

        assert caught.value.retry_after == 3_600.0
        assert attempts["n"] == 1
        assert fake_time.slept == []

    def test_a_long_hint_inside_the_run_is_waited_out_in_full(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        sent: list[tuple[str, float]] = []
        assert _policy(_client(tmp))(_refused_once(900.0, sent)) == "ok"
        assert sent[1][1] - sent[0][1] >= 900.0

    def test_a_hint_past_what_is_left_of_a_started_run_fails_only_that_call(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        """1000 s of the run are gone: 200 s no longer fits, 100 s still does."""
        client = _client(tmp)
        with paid_call_guard(lambda: None):
            fake_time.now += 1_000.0
            attempts = {"n": 0}

            def too_long() -> str:
                attempts["n"] += 1
                raise TransientCallError("429", retry_after=200.0)

            with pytest.raises(TransientCallError):
                _policy(client)(too_long)
            assert attempts["n"] == 1
            assert fake_time.slept == []

            sent: list[tuple[str, float]] = []
            assert _policy(client)(_refused_once(100.0, sent)) == "ok"
            assert sent[1][1] - sent[0][1] >= 100.0

    def test_a_call_that_meets_a_hold_longer_than_its_own_run_leaves_fails_at_once(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        """The hold was set by a run with time to spare; this run has less than the hold."""
        client = _client(tmp)
        sent: list[tuple[str, float]] = []
        verdict: dict[str, BaseException] = {}
        attempts = {"late": 0}

        def late_call() -> str:
            attempts["late"] += 1
            return "never sent"

        # An old run, begun 900 s ago: 1800 - 650 - 900 = 250 s of room, less than the 300 s hold.
        old_run = run_budget(_WORKER_BUDGET)
        old_ctx = contextvars.copy_context()
        old_ctx.run(old_run.__enter__)
        bare_time.now += 900.0

        def old_run_arrives(_seconds: float) -> None:
            def attempt() -> None:
                try:
                    _policy(client)(late_call)
                except TransientCallError as exc:
                    verdict["late"] = exc

            old_ctx.run(attempt)

        bare_time.on_sleep = old_run_arrives
        # The refused call is in a new run, with its whole budget: it waits the hold out.
        with run_budget(_WORKER_BUDGET):
            assert _policy(client)(_refused_once(300.0, sent)) == "ok"
        old_ctx.run(old_run.__exit__, None, None, None)

        assert isinstance(verdict["late"], TransientCallError)
        assert attempts["late"] == 0  # failed before it was sent


class TestTheBoundIsFixedOncePerRun:
    """The clock starts when a run does and no call restarts it, guarded or not."""

    def test_two_long_hints_that_together_pass_the_budget_fail_the_second_cleanly(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        """No guard, no claim: the clock is the run's alone, so the hints cannot stack."""
        client = _client(tmp)
        first: list[tuple[str, float]] = []
        second_sent = {"n": 0}

        def second() -> str:
            second_sent["n"] += 1
            raise TransientCallError("429", retry_after=800.0)

        with run_budget(_WORKER_BUDGET):
            # 400 s of the 1800 s go; the room that is left is 1800 - 650 - 400 = 750 s.
            assert _policy(client)(_refused_once(400.0, first)) == "ok"
            assert first[1][1] - first[0][1] >= 400.0
            slept_before = list(bare_time.slept)

            held_before = client._pause.not_before(_HAIKU)
            with pytest.raises(TransientCallError) as caught:
                _policy(client)(second)

            assert caught.value.retry_after == 800.0
            assert second_sent["n"] == 1  # refused once, and not sent again
            assert bare_time.slept == slept_before  # failed at once, waited for nothing
            # A hint nobody could wait out is not a hold: it stops other calls for nothing.
            assert client._pause.not_before(_HAIKU) == held_before

            # Only that call failed: one that fits in what is left is still waited out.
            after: list[tuple[str, float]] = []
            assert _policy(client)(_refused_once(300.0, after)) == "ok"
            assert after[1][1] - after[0][1] >= 300.0

    def test_a_clock_started_inside_a_run_does_not_move_its_end(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        """The outermost block fixes the end; a block inside it, big or small, changes nothing."""
        client = _client(tmp)
        with run_budget(_WORKER_BUDGET):
            bare_time.now += 700.0  # 1800 - 650 - 700 = 450 s of room
            with run_budget(10 * _WORKER_BUDGET), paid_call_guard(lambda: None):
                with pytest.raises(TransientCallError):
                    _policy(client)(_refused_once(500.0, []))
                sent: list[tuple[str, float]] = []
                assert _policy(client)(_refused_once(400.0, sent)) == "ok"
                assert sent[1][1] - sent[0][1] >= 400.0
        with run_budget(100.0), run_budget(_WORKER_BUDGET), pytest.raises(TransientCallError):
            _policy(client)(_refused_once(400.0, []))  # the 100 s block is the run's end

    def test_a_clock_ends_with_its_run(self, bare_time: FakeClock, tmp: str) -> None:
        """A pooled thread runs one job after another; the next must not inherit the last clock."""
        for guard in (run_budget(_WORKER_BUDGET), paid_call_guard(lambda: None)):
            with guard:
                assert gemini_module._run_deadline.get() is not None
            assert gemini_module._run_deadline.get() is None
        with pytest.raises(TransientCallError):
            _policy(_client(tmp))(_refused_once(400.0, []))


class TestWithoutALongRunBehindIt:
    """Where the run cannot be shown to outlast a long wait, the old per-wait cap is the rule."""

    def test_a_call_outside_any_run_waits_a_hint_up_to_the_old_cap(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        sent: list[tuple[str, float]] = []
        assert _policy(_client(tmp))(_refused_once(_OLD_CAP, sent)) == "ok"
        assert sent[1][1] - sent[0][1] >= _OLD_CAP

    def test_a_call_outside_any_run_fails_on_a_longer_hint_and_waits_for_nothing(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        attempts = {"n": 0}

        def call() -> str:
            attempts["n"] += 1
            raise TransientCallError("429", retry_after=_OLD_CAP + 1.0)

        with pytest.raises(TransientCallError) as caught:
            _policy(_client(tmp))(call)

        assert caught.value.retry_after == _OLD_CAP + 1.0
        assert attempts["n"] == 1
        assert bare_time.slept == []

    def test_two_such_hints_in_a_row_cannot_stack_into_a_long_wait(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        """Each call used to get a fresh 1150 s: three 400 s hints held one run for 1200 s."""
        client = _client(tmp)
        for _ in range(3):
            with pytest.raises(TransientCallError):
                _policy(client)(_refused_once(400.0, []))
        assert sum(bare_time.slept) == 0.0

    def test_a_run_on_the_web_keeps_to_the_old_cap_too(
        self, bare_time: FakeClock, tmp: str
    ) -> None:
        """A guarded run with no budget of its own is a web run: its request ends at 300 s.

        One request can use 605 s, so a wait longer than the cap cannot be shown to fit there.
        The student's and the in-process quiz run are of this kind.
        """
        client = _client(tmp)
        with paid_call_guard(lambda: None):
            sent: list[tuple[str, float]] = []
            assert _policy(client)(_refused_once(_OLD_CAP, sent)) == "ok"
            assert sent[1][1] - sent[0][1] >= _OLD_CAP

            attempts = {"n": 0}

            def call() -> str:
                attempts["n"] += 1
                raise TransientCallError("429", retry_after=120.0)

            with pytest.raises(TransientCallError):
                _policy(client)(call)
            assert attempts["n"] == 1


class TestAPausedThreadStaysUnderTheRunsControl:
    def test_a_superseded_run_stops_waiting_at_its_next_check(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        checks = {"n": 0}

        def check() -> None:
            checks["n"] += 1
            if checks["n"] >= 4:
                raise RunStopError("the claim was taken over")

        sent: list[tuple[str, float]] = []
        # The guard re-raises the stop on exit, so `raises` has to be the outer block.
        with pytest.raises(RunStopError), paid_call_guard(check):
            _policy(_client(tmp))(_refused_once(600.0, sent))

        assert len(sent) == 1  # never sent again
        assert sum(fake_time.slept) < 60.0  # it left the pause, it did not sit it out

    def test_a_waiting_run_keeps_confirming_its_claim(self, fake_time: FakeClock, tmp: str) -> None:
        """The claim check is the run's heartbeat: a 300 s pause must not go silent."""
        stamps: list[float] = []
        sent: list[tuple[str, float]] = []

        def check() -> None:
            stamps.append(time.monotonic())

        with paid_call_guard(check):
            _policy(_client(tmp))(_refused_once(300.0, sent))

        silent = max(b - a for a, b in pairwise(stamps))
        assert silent <= 15.0
        assert len(stamps) >= 25


class TestSpendReservationsStillWork:
    @staticmethod
    def _promise() -> Any:
        return patch.object(
            GeminiClient, "_project_spend", return_value=(_PROJECTED_USD, _PROJECTED_TOKENS)
        )

    def _generate(self, client: GeminiClient) -> Any:
        return client.generate_structured(
            system_prompt="s",
            user_prompt="u",
            response_schema=AIMarkResponse,
            prompt_version="v1",
            model=_HAIKU,
            task_tag="correction",
        )

    def test_a_paused_call_promises_nothing_while_it_waits(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        messages = _Messages({1: _status_error(429, {"retry-after": "300"})})
        client = _client(tmp, messages, per_run_token_ceiling=10_000_000)
        promised_while_paused: list[tuple[float, int]] = []

        original = fake_time.sleep

        def watching_sleep(seconds: float) -> None:
            promised_while_paused.append((client._inflight_usd, client._inflight_tokens))
            original(seconds)

        with self._promise(), patch("lemely.io.gemini.time.sleep", watching_sleep):
            self._generate(client)

        assert promised_while_paused
        assert set(promised_while_paused) == {(0.0, 0)}
        assert messages.calls == 2
        assert (client._inflight_usd, client._inflight_tokens) == (0.0, 0)

    def test_the_ceiling_still_stops_a_call_that_wakes_up_past_it(
        self, fake_time: FakeClock, tmp: str
    ) -> None:
        """Another call spends during the pause; the refused one then finds the ceiling reached."""
        messages = _Messages({1: _status_error(429, {"retry-after": "300"})})
        client = _client(tmp, messages, per_run_token_ceiling=1_100)

        def another_call_spends(_seconds: float) -> None:
            self._generate(client)  # waits out the same hold, then is answered and recorded

        fake_time.on_sleep = another_call_spends
        with self._promise(), pytest.raises(CostCeilingError):
            self._generate(client)

        assert messages.calls == 2  # the refusal, and the other call; the retry was never sent


class TestParallelMarkingAfterALongHint:
    def _scheme(self, leaves: int) -> MarkScheme:
        return MarkScheme.model_validate(
            {
                "metadata": {
                    "subject": "Physics",
                    "subject_code": "0625",
                    "paper_number": 3,
                    "paper_variant": 2,
                    "session_month": "Oct/Nov",
                    "session_year": 2021,
                    "paper_type": "theory_extended",
                    "maximum_mark": leaves,
                    "scheme_format": "point_based",
                },
                "questions": [
                    {
                        "id": str(n),
                        "marks": 1,
                        "type": "calculation",
                        "answer_points": [{"id": "p1", "point": f"value {n}", "marks": 1}],
                    }
                    for n in range(1, leaves + 1)
                ],
            }
        )

    def _mark(self, client: GeminiClient, leaves: int) -> Any:
        return correct_paper(
            mark_scheme=self._scheme(leaves),
            extracted_answers=ExtractedAnswers(
                paper_id="t",
                source_scan="s.png",
                answers=[
                    ExtractedAnswer(question_id=str(n), answer=f"a{n}", confidence=0.9)
                    for n in range(1, leaves + 1)
                ],
            ),
            gemini_client=client,
            expects_pages=False,
        )

    def test_a_two_minute_hint_flags_no_leaf(self, tmp: str) -> None:
        leaves = 6
        messages = _Messages({2: _status_error(429, {"retry-after": "120"})})
        slept: list[float] = []
        with (
            record_calls(),
            patch("lemely.io.gemini._today", lambda: _TODAY),
            patch("lemely.io.gemini.time.sleep", slept.append),
        ):
            _reset_process_counters()
            set_call_context(case_key=None)
            client = _client(tmp, messages, marking_concurrency=4)
            with run_budget(_WORKER_BUDGET):  # a paper marked on the worker
                result = self._mark(client, leaves)

        assert [q.question_id for q in result.questions] == [str(n) for n in range(1, leaves + 1)]
        assert all(q.review_reason is None for q in result.questions)
        assert all(q.awarded_marks == 1 for q in result.questions)
        assert messages.calls == leaves + 1  # the refused call was sent again, once
        assert sum(slept) >= 120.0  # the provider's time was waited out, not skipped
