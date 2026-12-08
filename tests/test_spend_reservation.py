"""Parallel marking reserves each call's projected cost against the run's ceilings (flow step S1).

``GeminiClient._check_cost_ceiling`` only sees spend already recorded, so six calls in flight
would all pass it and all be paid. Each request now reserves its projected cost first; once
recorded spend plus the promises of the requests in flight plus this one would cross a ceiling,
no new request starts and the run stops, while the requests already in flight finish.

The SDK client is a fake that holds each call until the test lets it go: no model call, no spend.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from pydantic import SecretStr

from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AIMarkResponse, ExtractedAnswer, ExtractedAnswers
from lemely.io.correction_ai import correct_paper
from lemely.io.cost_ledger import CostLedger
from lemely.io.gemini import GeminiClient, _reset_process_counters, price_call, record_calls
from lemely.io.llm.request import LLMRequest
from lemely.runtime.config import Settings
from lemely.runtime.errors import CostCeilingError
from tests.gemini_fakes import make_settings

_HAIKU = "claude-haiku-5-5"
_TODAY = date(2026, 10, 19)
_VALID_MARK = {
    "awarded_marks": 1,
    "confidence": 0.9,
    "matched_point_ids": ["p1"],
    "feedback": "Correct.",
    "point_verdicts": [],
    "addresses_question": "yes",
}
#: What a patched projection promises per request: a whole dollar, so ceilings read as counts.
_PROJECTED_USD = 1.0
_PROJECTED_TOKENS = 1_000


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


class _HeldMessages:
    """``messages`` whose calls wait for ``release``; ``sent`` counts calls that reached it."""

    def __init__(self, *, hold: bool = True) -> None:
        self.hold = hold
        self.release = threading.Event()
        self._lock = threading.Lock()
        self.sent = 0

    def create(self, **_kwargs: Any) -> object:
        with self._lock:
            self.sent += 1
        if self.hold and not self.release.wait(15):
            raise AssertionError("a held call was never released")
        return _message()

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
                    "correction_model": _HAIKU,
                    "escalation_model": None,
                    "correction_shared_prefix": False,
                    "backoff_seconds": 0.01,
                    **gemini_updates,
                }
            ),
            "anthropic_api_key": SecretStr("test-key"),
        }
    )


def _client(tmp: str, messages: _HeldMessages, **gemini_updates: object) -> GeminiClient:
    fake = SimpleNamespace(messages=messages, files=MagicMock())
    return GeminiClient(
        _settings(tmp, **gemini_updates),
        _genai_client=MagicMock(),
        _anthropic_client=fake,
        ledger=CostLedger(Path(tmp) / "spend.json"),
    )


def _scheme(leaves: int) -> MarkScheme:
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


def _mark_paper(client: GeminiClient, leaves: int) -> None:
    correct_paper(
        mark_scheme=_scheme(leaves),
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


@pytest.fixture(autouse=True)
def _isolated() -> Any:
    with record_calls(), patch("lemely.io.gemini._today", lambda: _TODAY):
        _reset_process_counters()
        yield


@pytest.fixture
def tmp() -> Any:
    with tempfile.TemporaryDirectory() as d:
        yield d


def _pause(seconds: float) -> None:
    """Wait without ``time.sleep``, which other tests in the process patch."""
    threading.Event().wait(seconds)


def _promise(usd: float = _PROJECTED_USD, tokens: int = _PROJECTED_TOKENS) -> Any:
    return patch.object(GeminiClient, "_project_spend", return_value=(usd, tokens))


def _release_when(
    messages: _HeldMessages, sent: int, *, then_wait: float = 0.3
) -> threading.Thread:
    """Let the held calls go once ``sent`` of them are in flight and no further one has followed."""

    def run() -> None:
        deadline = time.monotonic() + 15
        while messages.sent < sent and time.monotonic() < deadline:
            _pause(0.01)
        _pause(then_wait)  # a call the ceiling should have refused would arrive in this time
        messages.release.set()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


class TestSixLeavesAndACeilingForThree:
    def test_only_three_calls_are_sent_the_rest_stop_and_the_three_finish(self, tmp: str) -> None:
        messages = _HeldMessages()
        client = _client(tmp, messages, marking_concurrency=6, total_usd_ceiling=3.5)
        releaser = _release_when(messages, 3)

        with _promise(), pytest.raises(CostCeilingError):
            _mark_paper(client, 6)
        releaser.join(20)

        assert messages.sent == 3
        # The three that were in flight finished and were recorded; nothing is still promised.
        ledger = CostLedger(Path(tmp) / "spend.json")
        assert 0 < ledger.total() < 0.01
        assert client._inflight_usd == 0
        assert client._inflight_tokens == 0

    def test_the_token_ceiling_holds_the_same_way(self, tmp: str) -> None:
        messages = _HeldMessages()
        client = _client(tmp, messages, marking_concurrency=6, per_run_token_ceiling=3_500)
        releaser = _release_when(messages, 3)

        with _promise(), pytest.raises(CostCeilingError):
            _mark_paper(client, 6)
        releaser.join(20)

        assert messages.sent == 3
        assert client._inflight_tokens == 0

    def test_with_room_for_every_call_all_six_are_sent(self, tmp: str) -> None:
        messages = _HeldMessages(hold=False)
        client = _client(tmp, messages, marking_concurrency=6, total_usd_ceiling=6.5)

        with _promise():
            _mark_paper(client, 6)

        assert messages.sent == 6
        assert client._inflight_usd == 0


class TestReservationRules:
    def test_a_call_whose_own_projection_crosses_the_ceiling_is_not_sent(self, tmp: str) -> None:
        messages = _HeldMessages(hold=False)
        client = _client(tmp, messages, marking_concurrency=1, total_usd_ceiling=0.5)

        with _promise(), pytest.raises(CostCeilingError):
            _mark_paper(client, 2)

        assert messages.sent == 0

    def test_recorded_spend_counts_with_what_is_in_flight(self, tmp: str) -> None:
        messages = _HeldMessages(hold=False)
        client = _client(tmp, messages, marking_concurrency=1, total_usd_ceiling=1.5)
        CostLedger(Path(tmp) / "spend.json").add(
            0.7, thresholds=[]
        )  # earlier runs already spent 0.7

        with _promise(), pytest.raises(CostCeilingError):
            _mark_paper(client, 2)

        assert messages.sent == 0  # 0.7 recorded + 1.0 promised > 1.5

    def test_the_reservation_is_released_when_the_call_fails(self, tmp: str) -> None:
        class Failing(_HeldMessages):
            def create(self, **_kwargs: Any) -> object:
                raise ValueError("not a provider error")

        client = _client(tmp, Failing(hold=False), marking_concurrency=1, total_usd_ceiling=10.0)

        with _promise(), pytest.raises(ValueError, match="not a provider error"):
            client.generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_schema=AIMarkResponse,
                prompt_version="v1",
                model=_HAIKU,
                task_tag="correction",
            )

        assert client._inflight_usd == 0
        assert client._inflight_tokens == 0

    def test_no_ceiling_configured_means_nothing_is_reserved(self, tmp: str) -> None:
        messages = _HeldMessages(hold=False)
        client = _client(
            tmp, messages, marking_concurrency=2, total_usd_ceiling=None, per_run_token_ceiling=None
        )

        with patch.object(GeminiClient, "_project_spend", side_effect=AssertionError("projected")):
            _mark_paper(client, 3)

        assert messages.sent == 3


class TestProjection:
    def _request(self, **kwargs: Any) -> LLMRequest:
        base: dict[str, Any] = {
            "model": _HAIKU,
            "task_tag": "correction",
            "system": "s" * 3_000,
            "prompt": "p" * 3_000,
            "response_schema": AIMarkResponse,
            "max_output_tokens": 16_000,
        }
        return LLMRequest(**{**base, **kwargs})

    def test_it_is_the_dearest_billing_of_what_the_request_sends(self, tmp: str) -> None:
        client = _client(tmp, _HeldMessages(hold=False))
        usd, tokens = client._project_spend(_HAIKU, self._request())

        in_tokens = tokens - 16_000
        assert in_tokens == 6_000 // 3 + 1
        expected = price_call(
            _HAIKU,
            client._settings,
            input_tokens=in_tokens,
            cached_tokens=0,
            output_tokens=16_000,
            on=_TODAY,
            cache_write_1h_tokens=in_tokens,
        )
        assert usd == pytest.approx(expected)
        assert usd > 0

    def test_a_larger_output_cap_projects_more(self, tmp: str) -> None:
        client = _client(tmp, _HeldMessages(hold=False))
        small, _ = client._project_spend(_HAIKU, self._request(max_output_tokens=1_000))
        large, _ = client._project_spend(_HAIKU, self._request(max_output_tokens=16_000))
        assert large > small

    def test_each_page_adds_to_the_input_estimate(self, tmp: str) -> None:
        client = _client(tmp, _HeldMessages(hold=False))
        _, none = client._project_spend(_HAIKU, self._request())
        _, two = client._project_spend(_HAIKU, self._request(images=cast("Any", (b"a", b"b"))))
        assert two - none == 2 * 2_000
