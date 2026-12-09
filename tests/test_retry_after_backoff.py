"""429 and overload backoff under parallel marking (flow step S1).

Six leaves in flight can all meet one rate limit at once. The Anthropic SDK's own retries are
off (``max_retries=0``), so ``GeminiClient``'s retry policy is the only backoff: it must wait at
least as long as the provider asks (``Retry-After``) and spread its retries so the workers do
not come back in lockstep. No model call is made: the SDK client is a fake.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AIMarkResponse, ExtractedAnswer, ExtractedAnswers
from lemely.io.correction_ai import correct_paper
from lemely.io.gemini import (
    GeminiClient,
    _call_deadline,
    _reset_process_counters,
    record_calls,
    run_budget,
    set_call_context,
)
from lemely.io.llm.errors import TransientCallError
from lemely.io.providers import ProviderTransientError
from lemely.io.providers.anthropic_adapter import AnthropicAdapter
from lemely.runtime.config import Settings
from tests.gemini_fakes import FakeClock, make_settings

_HAIKU = "claude-haiku-5-5"
_TODAY = date(2026, 10, 19)
#: The clock a Cloud Tasks worker gives its run (the dispatch deadline), the one path that may
#: wait out a hint beyond the old 60 s cap; see ``tests/test_marking_run_window.py``.
_WORKER_BUDGET = 1_800.0
_VALID_MARK = {
    "awarded_marks": 1,
    "confidence": 0.9,
    "matched_point_ids": ["p1"],
    "feedback": "Correct.",
    "point_verdicts": [],
    "addresses_question": "yes",
}


def _status_error(status: int, headers: dict[str, str] | None = None) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers=headers or {})
    classes: dict[int, type[anthropic.APIStatusError]] = {
        429: anthropic.RateLimitError,
        500: anthropic.InternalServerError,
        529: anthropic.OverloadedError,
    }
    return classes[status](f"status {status}", response=response, body=None)


def _message(payload: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=1_000,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
            output_tokens=100,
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
        return _message(_VALID_MARK)

    def stream(self, **_kwargs: Any) -> object:  # pragma: no cover - never streams here
        raise AssertionError("a marking call must not stream")

    def count_tokens(self, **_kwargs: Any) -> object:  # pragma: no cover
        return SimpleNamespace(input_tokens=1_000)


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


@pytest.fixture
def sleeps() -> Any:
    """Every ``time.sleep`` the retry policy asks for, on a fake clock: nothing actually sleeps.

    A sleep moves the fake ``time.monotonic``, so a pause the policy sets is over once it has
    been slept through, as it would be in real time.
    """
    clock = FakeClock()
    with (
        record_calls(),
        patch("lemely.io.gemini._today", lambda: _TODAY),
        patch("lemely.io.gemini.time.monotonic", clock.monotonic),
        patch("lemely.io.gemini.time.sleep", side_effect=clock.sleep) as slept,
    ):
        _reset_process_counters()
        set_call_context(case_key=None)
        yield slept


def _asked_for(slept: MagicMock) -> list[float]:
    return [call.args[0] for call in slept.call_args_list]


def _tenacity_base(attempt: int, multiplier: float) -> float:
    """tenacity's ``wait_exponential(multiplier, min=1, max=60)`` after ``attempt`` failures."""
    return min(60.0, max(1.0, multiplier * 2 ** (attempt - 1)))


class TestRetryAfterIsCarried:
    def test_provider_error_carries_the_hint(self) -> None:
        assert ProviderTransientError("x", retry_after=7.0).retry_after == 7.0
        assert ProviderTransientError("x").retry_after is None

    def test_client_error_carries_the_hint(self) -> None:
        assert TransientCallError("x", retry_after=7.0).retry_after == 7.0
        assert TransientCallError("x").retry_after is None

    @pytest.mark.parametrize(
        ("headers", "expected"),
        [
            ({"retry-after": "12"}, 12.0),
            ({"retry-after": "2.5"}, 2.5),
            ({"retry-after-ms": "1500"}, 1.5),
            ({"retry-after-ms": "1500", "retry-after": "9"}, 1.5),
            ({"retry-after": "soon"}, None),
            ({"retry-after": "-3"}, None),
            ({"retry-after": "0"}, None),
            ({}, None),
        ],
    )
    def test_adapter_reads_the_header_off_a_429(
        self, headers: dict[str, str], expected: float | None
    ) -> None:
        fake = SimpleNamespace(
            messages=_Messages({1: _status_error(429, headers)}), files=MagicMock()
        )
        with pytest.raises(ProviderTransientError) as caught:
            AnthropicAdapter(cast("Any", fake)).generate(
                model=_HAIKU,
                system_prompt="sys",
                user_prompt="user",
                response_schema=AIMarkResponse,
                thinking="low",
                cache_prefix=None,
            )
        assert caught.value.retry_after == expected

    def test_a_529_without_a_header_has_no_hint(self) -> None:
        fake = SimpleNamespace(messages=_Messages({1: _status_error(529)}), files=MagicMock())
        with pytest.raises(ProviderTransientError) as caught:
            AnthropicAdapter(cast("Any", fake)).generate(
                model=_HAIKU,
                system_prompt="sys",
                user_prompt="user",
                response_schema=AIMarkResponse,
                thinking="low",
                cache_prefix=None,
            )
        assert caught.value.retry_after is None


def _http_date(seconds_from_now: float) -> str:
    """An HTTP-date (RFC 9110 IMF-fixdate) ``seconds_from_now`` ahead, to the whole second."""
    return format_datetime(datetime.now(UTC) + timedelta(seconds=seconds_from_now), usegmt=True)


class TestHttpDateRetryAfter:
    """``Retry-After`` may be seconds or an HTTP-date; a date is a wait from now until then."""

    def _hint(self, headers: dict[str, str]) -> float | None:
        fake = SimpleNamespace(
            messages=_Messages({1: _status_error(429, headers)}), files=MagicMock()
        )
        with pytest.raises(ProviderTransientError) as caught:
            AnthropicAdapter(cast("Any", fake)).generate(
                model=_HAIKU,
                system_prompt="sys",
                user_prompt="user",
                response_schema=AIMarkResponse,
                thinking="low",
                cache_prefix=None,
            )
        return caught.value.retry_after

    def test_a_date_ahead_is_the_seconds_until_it(self) -> None:
        hint = self._hint({"retry-after": _http_date(90)})
        assert hint is not None
        assert 88.0 <= hint <= 90.0

    def test_a_date_in_the_past_is_no_hint(self) -> None:
        assert self._hint({"retry-after": _http_date(-30)}) is None

    def test_a_date_that_is_not_one_is_no_hint(self) -> None:
        assert self._hint({"retry-after": "Someday, 99 Zzz 2026 25:61:61 GMT"}) is None

    def test_the_milliseconds_header_still_wins_over_a_date(self) -> None:
        assert self._hint({"retry-after-ms": "1500", "retry-after": _http_date(90)}) == 1.5

    def test_a_call_refused_with_a_date_waits_until_it(self, sleeps: MagicMock) -> None:
        messages = _Messages({1: _status_error(429, {"retry-after": _http_date(90)})})
        fake = SimpleNamespace(messages=messages, files=MagicMock())
        with tempfile.TemporaryDirectory() as tmp, run_budget(_WORKER_BUDGET):
            client = GeminiClient(
                _settings(tmp),
                _genai_client=MagicMock(),
                _anthropic_client=fake,
                ledger=None,
            )
            client.generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_schema=AIMarkResponse,
                prompt_version="v1",
                model=_HAIKU,
                task_tag="correction",
            )
        assert messages.calls == 2
        assert 88.0 <= sum(_asked_for(sleeps)) <= 90.5


class TestRetryPolicyWaits:
    def _policy(self, tmp: str, **updates: object) -> Any:
        client = GeminiClient(
            _settings(tmp, **updates),
            _genai_client=MagicMock(),
            _anthropic_client=MagicMock(),
            ledger=None,
        )
        return client._retry_policy(MagicMock(), task_tag="correction", model=_HAIKU)

    def _fails_then_succeeds(self, failures: int, hint: float | None) -> Any:
        state = {"n": 0}

        def call() -> str:
            state["n"] += 1
            if state["n"] <= failures:
                raise TransientCallError("429", retry_after=hint)
            return "ok"

        return call

    def test_waits_at_least_what_the_provider_asked(self, sleeps: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp)
            assert policy(self._fails_then_succeeds(1, 20.0)) == "ok"
        # The backoff, then what is left of the hint: 20 s from the refusal, not 20 s after it.
        assert 20.0 <= sum(_asked_for(sleeps)) <= 20.0 + 0.02

    def test_a_hint_below_the_exponential_wait_does_not_shorten_it(self, sleeps: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp)
            policy(self._fails_then_succeeds(1, 0.2))
        (slept,) = _asked_for(sleeps)
        assert 1.0 <= slept <= 1.0 + 0.01

    def test_a_hint_beyond_the_old_sixty_second_cap_is_waited_out_on_the_worker(
        self, sleeps: MagicMock
    ) -> None:
        """120 s asked in a run with room for it: every thread waits it out, one retry follows."""
        with tempfile.TemporaryDirectory() as tmp, run_budget(_WORKER_BUDGET):
            policy = self._policy(tmp)
            assert policy(self._fails_then_succeeds(1, 120.0)) == "ok"
        assert 120.0 <= sum(_asked_for(sleeps)) <= 120.0 + 0.02

    def test_a_hint_beyond_the_old_cap_fails_the_call_where_no_run_has_room_for_it(
        self, sleeps: MagicMock
    ) -> None:
        """The same 120 s with no run clock (or a web run's 300 s): the call fails, no wait."""
        attempts = {"n": 0}

        def call() -> str:
            attempts["n"] += 1
            raise TransientCallError("429", retry_after=120.0)

        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp)
            with pytest.raises(TransientCallError):
                policy(call)
        assert attempts["n"] == 1
        assert _asked_for(sleeps) == []

    def test_a_hint_beyond_what_the_run_has_left_is_attempted_exactly_once(
        self, sleeps: MagicMock
    ) -> None:
        """An hour asked, the run has half an hour: no wait can end in time, so no retry."""
        attempts = {"n": 0}

        def call() -> str:
            attempts["n"] += 1
            raise TransientCallError("429", retry_after=3_600.0)

        with tempfile.TemporaryDirectory() as tmp, run_budget(_WORKER_BUDGET):
            policy = self._policy(tmp)
            with pytest.raises(TransientCallError):
                policy(call)
        assert attempts["n"] == 1
        assert _asked_for(sleeps) == []

    def test_a_hint_of_sixty_seconds_is_waited_out_in_full(self, sleeps: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp)
            assert policy(self._fails_then_succeeds(1, 60.0)) == "ok"
        assert 60.0 <= sum(_asked_for(sleeps)) <= 60.0 + 0.02

    def test_a_hint_longer_than_the_time_left_ends_the_call(self, sleeps: MagicMock) -> None:
        """30 s asked with 5 s of the call's deadline left: the existing deadline stop, no sleep."""
        token = _call_deadline.set(time.monotonic() + 5.0)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                policy = self._policy(tmp)
                with pytest.raises(TimeoutError):
                    policy(self._fails_then_succeeds(1, 30.0))
        finally:
            _call_deadline.reset(token)
        assert _asked_for(sleeps) == []

    def test_a_transient_failure_without_a_hint_keeps_the_shared_behaviour(
        self, sleeps: MagicMock
    ) -> None:
        """Every other caller of the policy (Gemini, uploads) sends no hint: unchanged retries."""
        attempts = {"n": 0}

        def call() -> str:
            attempts["n"] += 1
            raise TransientCallError("503")

        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp, max_retries=3)
            with pytest.raises(TransientCallError):
                policy(call)
        assert attempts["n"] == 4  # the first try and max_retries retries
        waits = _asked_for(sleeps)
        assert len(waits) == 3
        for attempt, wait in enumerate(waits, start=1):
            base = _tenacity_base(attempt, 0.01)
            assert base <= wait <= base + 0.01

    def test_retries_are_spread_so_workers_do_not_return_in_lockstep(
        self, sleeps: MagicMock
    ) -> None:
        backoff = 0.5
        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp, backoff_seconds=backoff, max_retries=12)
            policy(self._fails_then_succeeds(12, None))
        waits = _asked_for(sleeps)
        assert len(waits) == 12
        extras = []
        for attempt, wait in enumerate(waits, start=1):
            base = _tenacity_base(attempt, backoff)
            assert base <= wait <= base + backoff, (attempt, wait)
            extras.append(round(wait - base, 6))
        assert len(set(extras)) >= 6

    def test_no_hint_and_no_failure_means_no_wait(self, sleeps: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy = self._policy(tmp)
            assert policy(self._fails_then_succeeds(0, None)) == "ok"
        assert _asked_for(sleeps) == []


class TestParallelMarkingSurvivesARateLimit:
    """Four leaves marked at once; two calls are refused with 429 and honoured their Retry-After."""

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

    def test_every_leaf_is_marked_after_the_backoff(self, sleeps: MagicMock) -> None:
        leaves = 6
        messages = _Messages(
            {
                2: _status_error(429, {"retry-after": "5"}),
                3: _status_error(529),
            }
        )
        fake = SimpleNamespace(messages=messages, files=MagicMock())
        with tempfile.TemporaryDirectory() as tmp:
            client = GeminiClient(
                _settings(tmp, marking_concurrency=4),
                _genai_client=MagicMock(),
                _anthropic_client=fake,
                ledger=None,
            )
            result = correct_paper(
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

        assert [q.question_id for q in result.questions] == [str(n) for n in range(1, leaves + 1)]
        assert all(q.review_reason is None for q in result.questions)
        assert all(q.awarded_marks == 1 for q in result.questions)
        assert messages.calls == leaves + 2  # two refused calls were sent again
        waits = _asked_for(sleeps)
        assert max(waits) >= 1.0  # the 529's exponential floor
        # The 429's Retry-After was waited out by its own call and by every call that started
        # inside it, so the sleeps add up to at least the hint and the 529's backoff.
        assert sum(waits) >= 5.0 + 1.0


class TestAHintBeyondTheRunFlagsOnlyThatLeaf:
    """A hint no wait can fit in (here a day) ends that call; the others are not held for it."""

    def test_the_refused_leaf_is_flagged_and_not_sent_again(self, sleeps: MagicMock) -> None:
        leaves = 5
        messages = _Messages({2: _status_error(429, {"retry-after": "86400"})})
        fake = SimpleNamespace(messages=messages, files=MagicMock())
        helper = TestParallelMarkingSurvivesARateLimit()
        with tempfile.TemporaryDirectory() as tmp:
            client = GeminiClient(
                _settings(tmp, marking_concurrency=3),
                _genai_client=MagicMock(),
                _anthropic_client=fake,
                ledger=None,
            )
            result = correct_paper(
                mark_scheme=helper._scheme(leaves),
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

        flagged = [q for q in result.questions if q.review_reason]
        assert len(flagged) == 1
        assert flagged[0].review_reason is not None
        assert flagged[0].review_reason.startswith("AI marking failed")
        assert flagged[0].awarded_marks == 0
        assert sum(q.awarded_marks for q in result.questions) == leaves - 1
        assert messages.calls == leaves  # the refused call was not sent a second time
        assert _asked_for(sleeps) == []
