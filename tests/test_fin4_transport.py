"""Plan Task 3: one metered fin4 scheme call through the Claude route.

Every test drives a fake SDK client: no network call, no model call, no spend.
"""

from __future__ import annotations

import base64
import io
import math
import tempfile
import time
import unittest
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
import pytest
from PIL import Image
from pydantic import BaseModel, SecretStr, ValidationError

from lemely.io.cost_ledger import CostLedger
from lemely.io.gemini import (
    GeminiClient,
    _reset_process_counters,
    paid_call_guard,
    price_call,
    process_call_records,
    process_token_totals,
    record_calls,
    set_call_context,
)
from lemely.io.llm.errors import SchemeDeadlineExceeded
from lemely.io.llm.provider import ProviderReply
from lemely.io.llm.request import MarkSchemeRequest
from lemely.io.providers import ProviderError, ProviderTransientError
from lemely.runtime.config import GeminiSettings, Settings, llm_key_configured
from lemely.runtime.errors import (
    CostCeilingError,
    ExternalServiceError,
    PaidCallGuardError,
    RunStopError,
)
from tests.gemini_fakes import make_settings

_TODAY = date(2026, 12, 8)
_HAIKU = "claude-haiku-5-5"
_GATEWAY = "http://127.0.0.1:3425"


class _Schema(BaseModel):
    value: str


@dataclass(frozen=True)
class _Page:
    number: int
    text: str
    png: bytes | None


def _png(width: int = 902, height: int = 1275) -> bytes:
    buf = io.BytesIO()
    Image.new("L", (width, height), color=200).save(buf, "PNG")
    return buf.getvalue()


def _message(
    text: str = "{}",
    *,
    input_tokens: int = 40_000,
    output_tokens: int = 6_000,
    thinking_tokens: int = 500,
    stop_reason: str = "end_turn",
) -> SimpleNamespace:
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=input_tokens,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
            output_tokens=output_tokens,
            output_tokens_details=SimpleNamespace(thinking_tokens=thinking_tokens),
            cache_creation=None,
        ),
    )


class _FakeMessages:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.streamed: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> object:
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def stream(self, **kwargs: Any) -> object:  # a streamed request would be a bug here
        self.streamed.append(kwargs)
        raise AssertionError("a 16,000-token scheme call is never streamed")


class _FakeAnthropic:
    def __init__(self, *outcomes: object) -> None:
        self.messages = _FakeMessages(list(outcomes))
        self.files = MagicMock()


def _status_error(status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    classes: dict[int, type[anthropic.APIStatusError]] = {
        400: anthropic.BadRequestError,
        529: anthropic.OverloadedError,
    }
    return classes[status](f"status {status}", response=response, body=None)


def _settings(
    tmp: str,
    *,
    environment: str | None = "production",
    base_url: str | None = None,
    key: str | None = "test-key",
    **gemini_updates: object,
) -> Settings:
    s = make_settings(tmp)
    return s.model_copy(
        update={
            "environment": environment,
            "anthropic_api_key": SecretStr(key) if key else None,
            "anthropic_base_url": base_url,
            # make_settings pins the retired Gemini scheme parse; the scheme call is Claude-only.
            "gemini": s.gemini.model_copy(update={"mark_scheme_model": _HAIKU, **gemini_updates}),
        }
    )


def _request(
    *,
    pages: int = 2,
    with_images: bool = True,
    phase: str = "full",
    system: str = "SYSTEM TEXT",
    user: str = "USER TEXT",
) -> MarkSchemeRequest:
    png = _png()
    return MarkSchemeRequest(
        system=system,
        user=user,
        pages=tuple(
            _Page(number=i, text=f"page {i} text", png=png if with_images else None)
            for i in range(1, pages + 1)
        ),
        with_images=with_images,
        phase=phase,
    )


class _TransportCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.enterContext(record_calls())
        _reset_process_counters()
        set_call_context(case_key=None)
        patcher = patch("lemely.io.gemini._today", lambda: _TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def client(
        self,
        *outcomes: object,
        environment: str | None = "production",
        base_url: str | None = None,
        key: str | None = "test-key",
        ledger: CostLedger | None = None,
        **gemini_updates: object,
    ) -> tuple[GeminiClient, _FakeAnthropic]:
        fake = _FakeAnthropic(*outcomes)
        settings = _settings(
            self.tmp, environment=environment, base_url=base_url, key=key, **gemini_updates
        )
        return GeminiClient(settings, _anthropic_client=fake, ledger=ledger), fake

    @staticmethod
    def deadline(seconds: float = 120.0) -> float:
        return time.monotonic() + seconds


class RequestShapeTests(_TransportCase):
    def test_content_is_text_then_image_for_every_page_then_the_user_text(self) -> None:
        client, fake = self.client(_message())
        request = _request(pages=3)
        client.complete_mark_scheme(request, deadline=self.deadline())
        (call,) = fake.messages.calls
        (message,) = call["messages"]
        assert message["role"] == "user"
        content = message["content"]
        assert [b["type"] for b in content] == ["text", "image"] * 3 + ["text"]
        for i in range(3):
            assert (
                content[2 * i]["text"]
                == f"[PDF page {i + 1} of 3: extracted text]\npage {i + 1} text"
            )
            source = content[2 * i + 1]["source"]
            assert source["type"] == "base64"
            assert source["media_type"] == "image/png"
            assert base64.b64decode(source["data"]) == _png()
        assert content[-1] == {"type": "text", "text": "USER TEXT"}

    def test_a_text_only_view_sends_no_image(self) -> None:
        client, fake = self.client(_message())
        client.complete_mark_scheme(_request(pages=2, with_images=False), deadline=self.deadline())
        content = fake.messages.calls[0]["messages"][0]["content"]
        assert [b["type"] for b in content] == ["text", "text", "text"]

    def test_the_system_is_one_cached_text_block_exactly_as_given(self) -> None:
        client, fake = self.client(_message())
        client.complete_mark_scheme(_request(system="THE SYSTEM"), deadline=self.deadline())
        assert fake.messages.calls[0]["system"] == [
            {
                "type": "text",
                "text": "THE SYSTEM",
                "cache_control": {"type": "ephemeral", "ttl": "5m"},
            }
        ]

    def test_adaptive_thinking_low_effort_16000_tokens_and_nothing_else(self) -> None:
        client, fake = self.client(_message())
        client.complete_mark_scheme(_request(), deadline=self.deadline())
        (call,) = fake.messages.calls
        assert call["thinking"] == {"type": "adaptive"}
        assert call["output_config"] == {"effort": "low"}
        assert call["max_tokens"] == 16_000
        assert "tools" not in call
        assert "tool_choice" not in call
        assert set(call) == {
            "model",
            "max_tokens",
            "system",
            "messages",
            "thinking",
            "output_config",
            "timeout",
        }
        blocks = [b["type"] for b in call["messages"][0]["content"]]
        assert "document" not in blocks
        assert fake.messages.streamed == []

    def test_a_page_that_is_not_a_png_is_refused_before_any_send(self) -> None:
        client, fake = self.client(_message())
        bad = MarkSchemeRequest(
            system="s",
            user="u",
            pages=(_Page(number=1, text="t", png=b"%PDF-not-an-image"),),
            with_images=True,
            phase="full",
        )
        with pytest.raises(ProviderError):
            client.complete_mark_scheme(bad, deadline=self.deadline())
        assert fake.messages.calls == []

    def test_more_pages_than_the_api_takes_is_refused_before_any_send(self) -> None:
        client, fake = self.client(_message())
        with pytest.raises(ProviderError):
            client.complete_mark_scheme(_request(pages=101), deadline=self.deadline())
        assert fake.messages.calls == []

    def test_a_request_body_over_the_api_limit_is_refused_before_any_send(self) -> None:
        # Four images of ~9.8 MB base64: each under the per-image limit, 39 MB together.
        big = b"\x89PNG\r\n\x1a\n" + b"\x00" * 7_300_000
        client, fake = self.client(_message())
        request = MarkSchemeRequest(
            system="s",
            user="u",
            pages=tuple(_Page(number=i, text="t", png=big) for i in range(1, 5)),
            with_images=True,
            phase="full",
        )
        with pytest.raises(ProviderError, match="bytes"):
            client.complete_mark_scheme(request, deadline=self.deadline())
        assert fake.messages.calls == []


class WireRouteTests(_TransportCase):
    def test_deployed_sends_the_bare_model(self) -> None:
        for environment in ("staging", "production"):
            client, fake = self.client(_message(), environment=environment)
            client.complete_mark_scheme(_request(), deadline=self.deadline())
            assert fake.messages.calls[0]["model"] == _HAIKU, environment

    def test_local_sends_the_gateway_route(self) -> None:
        client, fake = self.client(_message(), environment=None, base_url=_GATEWAY)
        client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls[0]["model"] == "claude/claude-haiku-5-5"

    def test_local_builds_its_client_on_the_gateway_base_url(self) -> None:
        settings = _settings(self.tmp, environment=None, base_url=_GATEWAY, key="gateway-key")
        fake = _FakeAnthropic(_message())
        with patch("anthropic.Anthropic", return_value=fake) as ctor:
            GeminiClient(settings, ledger=None).complete_mark_scheme(
                _request(), deadline=self.deadline()
            )
        assert ctor.call_args.kwargs == {
            "api_key": "gateway-key",
            "max_retries": 0,
            "base_url": _GATEWAY,
        }

    def test_deployed_client_without_a_base_url_is_built_as_before(self) -> None:
        settings = _settings(self.tmp, environment="production", key="live-key")
        fake = _FakeAnthropic(_message())
        with patch("anthropic.Anthropic", return_value=fake) as ctor:
            GeminiClient(settings, ledger=None).complete_mark_scheme(
                _request(), deadline=self.deadline()
            )
        assert ctor.call_args.kwargs == {"api_key": "live-key", "max_retries": 0}

    def test_local_without_a_gateway_fails_before_any_send(self) -> None:
        client, fake = self.client(_message(), environment=None, base_url=None)
        with pytest.raises(ExternalServiceError, match="ANTHROPIC_BASE_URL"):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls == []
        assert process_call_records() == []

    def test_local_without_a_key_fails_before_any_send(self) -> None:
        client, fake = self.client(_message(), environment=None, base_url=_GATEWAY, key=None)
        with pytest.raises(ExternalServiceError, match="ANTHROPIC_API_KEY"):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls == []

    def test_a_non_claude_scheme_model_fails_before_any_send(self) -> None:
        client, fake = self.client(_message())
        # A settings copy that skipped validation (model_copy does): the call still refuses.
        client._settings = client._settings.model_copy(
            update={
                "gemini": client._settings.gemini.model_copy(
                    update={"mark_scheme_model": "gemini-2.5-flash"}
                )
            }
        )
        with pytest.raises(ExternalServiceError, match="mark_scheme_model"):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls == []

    def test_other_tags_do_not_take_the_gateway_route(self) -> None:
        # The gateway wire rule is the scheme method's alone: the ordinary structured path
        # still sends the bare model id, whatever the environment and base URL.
        client, fake = self.client(_message('{"value": "a"}'), environment=None, base_url=_GATEWAY)
        result = client.generate_structured(
            system_prompt="sys",
            user_prompt="user",
            response_schema=_Schema,
            prompt_version="1",
            model=_HAIKU,
            task_tag="correction",
        )
        assert result.value == "a"
        assert fake.messages.calls[0]["model"] == _HAIKU


class MeteringTests(_TransportCase):
    def test_a_reply_the_parser_will_reject_is_still_recorded(self) -> None:
        client, _ = self.client(
            _message(
                "not json at all", input_tokens=30_000, output_tokens=4_000, thinking_tokens=300
            )
        )
        reply = client.complete_mark_scheme(_request(phase="retry"), deadline=self.deadline())
        assert isinstance(reply, ProviderReply)
        assert reply.text == "not json at all"
        (record,) = process_call_records()
        assert record.task_tag == "mark_scheme"
        assert record.model == _HAIKU
        assert record.input_tokens == 30_000
        assert record.output_tokens == 4_000
        assert record.thinking_tokens == 300
        assert record.phase == "retry"
        expected = price_call(
            _HAIKU,
            client._settings,
            input_tokens=30_000,
            cached_tokens=0,
            output_tokens=4_000,
            on=_TODAY,
        )
        assert record.usd_now == pytest.approx(expected)
        assert sum(process_token_totals()) == 34_000

    def test_every_generation_is_a_record_with_its_phase(self) -> None:
        client, _ = self.client(_message(), _message(), _message())
        for phase in ("full", "resend", "verify"):
            client.complete_mark_scheme(_request(phase=phase), deadline=self.deadline())
        assert [r.phase for r in process_call_records()] == ["full", "resend", "verify"]

    def test_the_ledger_is_fed_for_every_call(self) -> None:
        ledger = CostLedger(Path(self.tmp) / "ledger.json")
        client, _ = self.client(_message(), ledger=ledger)
        client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert ledger.total() > 0

    def test_a_refusal_is_returned_typed_and_billed(self) -> None:
        client, _ = self.client(_message("I cannot help", stop_reason="refusal"))
        reply = client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert reply.stop_reason == "refusal"
        assert reply.text == "I cannot help"
        assert len(process_call_records()) == 1

    def test_a_token_cap_stop_is_returned_typed_and_billed(self) -> None:
        client, _ = self.client(_message('{"questions": [', stop_reason="max_tokens"))
        reply = client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert reply.stop_reason == "max_tokens"
        assert reply.text == '{"questions": ['
        assert len(process_call_records()) == 1

    def test_the_reply_carries_usage_and_latency(self) -> None:
        client, _ = self.client(_message(input_tokens=1234, output_tokens=99, thinking_tokens=9))
        reply = client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert reply.usage is not None
        assert reply.usage.input_tokens == 1234
        assert reply.usage.output_tokens == 99
        assert reply.latency_ms >= 0

    def test_a_provider_error_raises_is_not_retried_and_records_no_spend(self) -> None:
        client, fake = self.client(_status_error(400), _message())
        with pytest.raises(ProviderError):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert len(fake.messages.calls) == 1
        assert process_call_records() == []

    def test_a_transient_error_raises_and_is_not_retried(self) -> None:
        client, fake = self.client(_status_error(529), _message())
        with pytest.raises(ProviderTransientError):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert len(fake.messages.calls) == 1

    def test_a_timeout_is_final_and_not_a_transient_retry(self) -> None:
        timeout = anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x"))
        client, fake = self.client(timeout, _message())
        with pytest.raises(ProviderError) as info:
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert not isinstance(info.value, ProviderTransientError)
        assert len(fake.messages.calls) == 1

    def test_there_is_no_reply_cache_behind_the_method(self) -> None:
        client, fake = self.client(_message(), _message())
        for _ in range(2):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert len(fake.messages.calls) == 2


class DeadlineAndGuardTests(_TransportCase):
    def test_each_attempt_is_timed_by_what_remains(self) -> None:
        client, fake = self.client(_message(), _message())
        client.complete_mark_scheme(_request(), deadline=time.monotonic() + 100.0)
        client.complete_mark_scheme(_request(), deadline=time.monotonic() + 5.0)
        first, second = (c["timeout"] for c in fake.messages.calls)
        assert 99.0 < first <= 100.0
        assert 4.0 < second <= 5.0

    def test_an_expired_deadline_sends_nothing(self) -> None:
        client, fake = self.client(_message())
        with pytest.raises(SchemeDeadlineExceeded):
            client.complete_mark_scheme(_request(), deadline=time.monotonic() - 1.0)
        assert fake.messages.calls == []
        assert process_call_records() == []

    def test_a_guard_rejection_sends_nothing(self) -> None:
        client, fake = self.client(_message())

        def check() -> None:
            raise PaidCallGuardError("the claim was taken over")

        with pytest.raises(RunStopError), paid_call_guard(check):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls == []
        assert process_call_records() == []

    def test_the_guard_runs_before_every_call(self) -> None:
        client, _ = self.client(_message(), _message())
        runs: list[int] = []
        with paid_call_guard(lambda: runs.append(1)):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert len(runs) == 2

    def test_a_cost_ceiling_sends_nothing(self) -> None:
        ledger = CostLedger(Path(self.tmp) / "ledger.json")
        ledger.add(5.0, thresholds=[])
        client, fake = self.client(_message(), ledger=ledger, total_usd_ceiling=1.0)
        with pytest.raises(CostCeilingError):
            client.complete_mark_scheme(_request(), deadline=self.deadline())
        assert fake.messages.calls == []

    def test_a_deadline_that_lapses_during_the_guard_sends_nothing(self) -> None:
        client, fake = self.client(_message())
        deadline = time.monotonic() + 0.05

        def check() -> None:
            time.sleep(0.1)

        with paid_call_guard(check), pytest.raises(SchemeDeadlineExceeded):
            client.complete_mark_scheme(_request(), deadline=deadline)
        assert fake.messages.calls == []


class AdmissionBoundTests(_TransportCase):
    def _bound(self, client: GeminiClient, request: MarkSchemeRequest) -> float:
        return client.mark_scheme_call_bound_usd(request)

    def test_a_small_request_bound_is_input_at_the_1h_write_rate_plus_the_output_cap(self) -> None:
        client, _ = self.client()
        request = _request(pages=1, system="S" * 100, user="U" * 50)
        header = "[PDF page 1 of 1: extracted text]\npage 1 text"
        tokens = (
            (100 + 16) + (len(header) + 16) + (math.ceil(902 * 1275 / 750) + 16) + (50 + 16) + 1_000
        )
        expected = price_call(
            _HAIKU,
            client._settings,
            input_tokens=tokens,
            cached_tokens=0,
            output_tokens=16_000,
            on=_TODAY,
            cache_write_1h_tokens=tokens,
        )
        assert self._bound(client, request) == pytest.approx(expected)

    def test_a_request_past_the_tier_threshold_is_priced_in_the_upper_tier(self) -> None:
        client, _ = self.client()
        request = MarkSchemeRequest(
            system="x" * 120_075, user="u", pages=(), with_images=False, phase="full"
        )  # 121,108 tokens by the bound
        # 121,108 input tokens at the tier-2 1h write rate, 16,000 output at the tier-2 rate.
        assert self._bound(client, request) == pytest.approx(0.121108 + 0.04, abs=1e-6)

    def test_the_gateway_route_bounds_output_at_the_documented_maximum(self) -> None:
        client, _ = self.client(environment=None, base_url=_GATEWAY)
        request = MarkSchemeRequest(
            system="x" * 120_075, user="u", pages=(), with_images=False, phase="full"
        )
        # The reserve the measured run held for 0606_w24_22's first call: $0.44111.
        assert self._bound(client, request) == pytest.approx(0.441108, abs=1e-6)

    def test_images_raise_the_bound_and_a_text_only_view_lowers_it(self) -> None:
        client, _ = self.client()
        with_images = self._bound(client, _request(pages=4, with_images=True))
        text_only = self._bound(client, _request(pages=4, with_images=False))
        assert with_images > text_only > 0

    def test_the_bound_covers_what_a_call_really_costs(self) -> None:
        client, _ = self.client(_message(input_tokens=6_000, output_tokens=16_000))
        request = _request(pages=4)
        bound = self._bound(client, request)
        client.complete_mark_scheme(request, deadline=self.deadline())
        (record,) = process_call_records()
        assert bound >= record.usd_now

    def test_the_bound_makes_no_call_and_records_nothing(self) -> None:
        client, fake = self.client()
        self._bound(client, _request())
        assert fake.messages.calls == []
        assert process_call_records() == []


class SchemeSettingsTests(unittest.TestCase):
    def test_defaults(self) -> None:
        g = GeminiSettings()
        assert g.mark_scheme_model == _HAIKU
        assert g.model_for("mark_scheme") == _HAIKU
        assert g.mark_scheme_fallback_enabled is False
        assert g.mark_scheme_budget_usd == 1.5

    def test_a_stale_gemini_override_fails_naming_the_key(self) -> None:
        with pytest.raises(ValidationError) as info:
            GeminiSettings(mark_scheme_model="gemini-2.5-flash")
        text = str(info.value)
        assert "[gemini] mark_scheme_model" in text
        assert "LEMELY_GEMINI__MARK_SCHEME_MODEL" in text

    def test_a_global_gemini_fallback_fails_naming_the_key(self) -> None:
        with pytest.raises(ValidationError) as info:
            GeminiSettings(model="gemini-2.5-flash", mark_scheme_model=None)
        assert "[gemini] mark_scheme_model" in str(info.value)

    def test_unset_falls_back_to_a_claude_global_model(self) -> None:
        assert GeminiSettings(mark_scheme_model=None).model_for("mark_scheme") == _HAIKU

    def test_the_environment_override_is_read_at_startup(self) -> None:
        with (
            patch.dict("os.environ", {"LEMELY_GEMINI__MARK_SCHEME_MODEL": "gemini-2.5-flash"}),
            pytest.raises(ValidationError, match="LEMELY_GEMINI__MARK_SCHEME_MODEL"),
        ):
            Settings()

    def test_the_fallback_switch_is_off_everywhere_and_an_env_var_turns_it_on(self) -> None:
        assert Settings().gemini.mark_scheme_fallback_enabled is False
        with patch.dict("os.environ", {"LEMELY_GEMINI__MARK_SCHEME_FALLBACK_ENABLED": "true"}):
            assert Settings().gemini.mark_scheme_fallback_enabled is True

    def test_the_budget_is_positive_and_finite(self) -> None:
        for bad in (0, -1, float("inf"), float("nan")):
            with pytest.raises(ValidationError):
                GeminiSettings(mark_scheme_budget_usd=bad)

    def test_the_gateway_url_reads_both_env_names_and_empty_means_unset(self) -> None:
        with patch.dict("os.environ", {"ANTHROPIC_BASE_URL": _GATEWAY}, clear=False):
            assert Settings().anthropic_base_url == _GATEWAY
        with patch.dict(
            "os.environ",
            {"LEMELY_ANTHROPIC_BASE_URL": "http://gw.invalid", "ANTHROPIC_BASE_URL": _GATEWAY},
        ):
            assert Settings().anthropic_base_url == "http://gw.invalid"
        with patch.dict("os.environ", {"ANTHROPIC_BASE_URL": ""}):
            assert Settings().anthropic_base_url is None

    def test_mark_scheme_needs_only_the_anthropic_key(self) -> None:
        s = Settings(anthropic_api_key=SecretStr("k"), gemini_api_key=None)
        assert llm_key_configured(s, "mark_scheme")
        assert not llm_key_configured(Settings(anthropic_api_key=None), "mark_scheme")
