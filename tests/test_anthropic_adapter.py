"""Cost-ladder lever A1: the Anthropic adapter behind ``claude-`` model-prefix dispatch.

Every test drives a fake SDK client: no network call, no Anthropic spend.
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
from PIL import Image
from pydantic import BaseModel, SecretStr

from lemely.core.schemas import AIMarkResponse
from lemely.io.gemini import (
    GeminiClient,
    ImageUploads,
    _reset_process_counters,
    price_call,
    price_row,
    process_call_records,
    record_calls,
    set_call_context,
)
from lemely.io.llm import image_fit
from lemely.io.llm.request import CachePlan
from lemely.io.providers import (
    ProviderError,
    ProviderTransientError,
    anthropic_adapter,
    is_anthropic_model,
)
from lemely.io.providers.anthropic_adapter import (
    MAX_OUTPUT_TOKENS,
    AnthropicAdapter,
    Usage,
    effort_for,
)
from lemely.runtime.config import Settings
from lemely.runtime.errors import ExternalServiceError, ParseError
from tests.gemini_fakes import make_settings, mock_response

_TODAY = date(2026, 10, 19)
_HAIKU = "claude-haiku-5-5"
# Over the 512 estimated tokens a cache breakpoint needs (4 characters a token).
_LONG_SYSTEM = "s" * 2_100
_LONG_PREFIX = "p" * 2_100

_VALID_MARK = {
    "awarded_marks": 2,
    "confidence": 0.9,
    "matched_point_ids": ["M1", "A1"],
    "feedback": "Correct method and answer.",
    "point_verdicts": [],
    "addresses_question": "yes",
}


def _image(width: int, height: int, fmt: str = "PNG") -> bytes:
    """A real encoded image of the given size (grey, so it compresses to almost nothing)."""
    buf = io.BytesIO()
    Image.new("L" if fmt == "PNG" else "RGB", (width, height), color=200).save(buf, fmt)
    return buf.getvalue()


def _sent_images(call: dict[str, Any]) -> list[tuple[str, bytes]]:
    """``(media_type, decoded bytes)`` of every image block in the call's user message."""
    (message,) = call["messages"]
    return [
        (block["source"]["media_type"], base64.b64decode(block["source"]["data"]))
        for block in message["content"]
        if block["type"] == "image"
    ]


def _message(
    payload: dict[str, object] | str,
    *,
    input_tokens: int = 1_000,
    cache_read: int = 0,
    cache_write: int = 0,
    output_tokens: int = 200,
    thinking_tokens: int = 0,
    stop_reason: str = "end_turn",
    cache_write_5m: int | None = None,
    cache_write_1h: int | None = None,
) -> SimpleNamespace:
    """A stand-in for ``anthropic.types.Message`` with real ints in every usage field."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    # If cache_write_5m and cache_write_1h are provided, use the SDK's split cache_creation path.
    if cache_write_5m is not None or cache_write_1h is not None:
        cache_creation = SimpleNamespace(
            ephemeral_5m_input_tokens=cache_write_5m or 0,
            ephemeral_1h_input_tokens=cache_write_1h or 0,
        )
    else:
        cache_creation = None

    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=input_tokens,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_write,
            output_tokens=output_tokens,
            output_tokens_details=SimpleNamespace(thinking_tokens=thinking_tokens),
            cache_creation=cache_creation,
        ),
    )


class _FakeStream:
    def __init__(self, outcome: object) -> None:
        self._outcome = outcome

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self._outcome


class _FakeMessages:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.streamed: list[dict[str, Any]] = []
        self.count_calls: list[dict[str, Any]] = []
        self.count_result = 1_000

    def _next(self) -> object:
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def create(self, **kwargs: Any) -> object:
        self.calls.append(kwargs)
        return self._next()

    def stream(self, **kwargs: Any) -> _FakeStream:
        self.calls.append(kwargs)
        self.streamed.append(kwargs)
        return _FakeStream(self._next())

    def count_tokens(self, **kwargs: Any) -> object:
        self.count_calls.append(kwargs)
        return SimpleNamespace(input_tokens=self.count_result)


class _FakeAnthropic:
    """Stands in for ``anthropic.Anthropic``: ``messages`` and ``files``."""

    def __init__(self, *outcomes: object) -> None:
        self.messages = _FakeMessages(list(outcomes))
        self.files = MagicMock()


def _status_error(status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    classes: dict[int, type[anthropic.APIStatusError]] = {
        400: anthropic.BadRequestError,
        401: anthropic.AuthenticationError,
        429: anthropic.RateLimitError,
        500: anthropic.InternalServerError,
        529: anthropic.OverloadedError,
    }
    cls = classes.get(status, anthropic.APIStatusError)
    return cls(f"status {status}", response=response, body=None)


def _settings(tmp: str, **gemini_updates: object) -> Settings:
    s = make_settings(tmp)
    return s.model_copy(
        update={
            "gemini": s.gemini.model_copy(update={"backoff_seconds": 0.01, **gemini_updates}),
            "anthropic_api_key": SecretStr("test-key"),
        }
    )


class _ClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        # Call records are kept only while a recorder is open.
        self.enterContext(record_calls())
        _reset_process_counters()
        set_call_context(case_key=None)
        today = patch("lemely.io.gemini._today", lambda: _TODAY)
        today.start()
        self.addCleanup(today.stop)
        no_sleep = patch("lemely.io.gemini.time.sleep")
        no_sleep.start()
        self.addCleanup(no_sleep.stop)

    def _client(
        self, *outcomes: object, settings: Settings | None = None
    ) -> tuple[GeminiClient, _FakeAnthropic, MagicMock]:
        fake = _FakeAnthropic(*outcomes)
        genai = MagicMock()
        client = GeminiClient(
            settings or _settings(self.tmp),
            _genai_client=genai,
            _anthropic_client=fake,
            ledger=None,
        )
        return client, fake, genai

    def _mark(self, client: GeminiClient, **kwargs: Any) -> AIMarkResponse:
        params: dict[str, Any] = {
            "system_prompt": "You are a CAIE examiner.",
            "user_prompt": "Mark this answer.",
            "response_schema": AIMarkResponse,
            "prompt_version": "v1",
            "model": _HAIKU,
            "task_tag": "correction",
        }
        params.update(kwargs)
        return client.generate_structured(**params)


class AdapterTests(unittest.TestCase):
    def test_schema_roundtrip_ai_mark_response(self) -> None:
        fake = _FakeAnthropic(
            _message(
                _VALID_MARK, input_tokens=900, cache_read=100, output_tokens=250, thinking_tokens=50
            )
        )
        parsed, usage = AnthropicAdapter(fake).generate(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking="low",
            cache_prefix=None,
        )
        self.assertIsInstance(parsed, AIMarkResponse)
        self.assertEqual(parsed, AIMarkResponse.model_validate(_VALID_MARK))
        self.assertEqual(
            usage,
            Usage(input_tokens=1_000, cached_tokens=100, output_tokens=250, thinking_tokens=50),
        )
        (call,) = fake.messages.calls
        self.assertEqual(call["model"], _HAIKU)
        self.assertEqual(call["max_tokens"], MAX_OUTPUT_TOKENS)
        fmt = call["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(fmt["schema"], anthropic.transform_schema(AIMarkResponse))
        # The provider schema cannot carry numeric bounds: they must not be sent.
        sent = json.dumps(fmt["schema"])
        for keyword in ('"minimum"', '"maximum"', '"exclusiveMinimum"'):
            self.assertNotIn(keyword, sent)
        # ``addresses_question`` stays required on the wire (AIMarkResponse's override).
        self.assertIn("addresses_question", fmt["schema"]["required"])

    def test_out_of_bounds_marks_rejected(self) -> None:
        cases: list[tuple[dict[str, object], int | None]] = [
            ({**_VALID_MARK, "awarded_marks": -1}, None),
            ({**_VALID_MARK, "confidence": 1.5}, None),
            ({**_VALID_MARK, "awarded_marks": 4}, 3),
        ]
        for payload, max_marks in cases:
            with self.subTest(payload=payload, max_marks=max_marks):
                adapter = AnthropicAdapter(_FakeAnthropic(_message(payload)))
                with self.assertRaises(ParseError):
                    adapter.generate(
                        model=_HAIKU,
                        system_prompt="sys",
                        user_prompt="user",
                        response_schema=AIMarkResponse,
                        thinking=None,
                        cache_prefix=None,
                        max_awarded_marks=max_marks,
                    )
        # The bound is inclusive.
        adapter = AnthropicAdapter(_FakeAnthropic(_message({**_VALID_MARK, "awarded_marks": 3})))
        parsed, _usage = adapter.generate(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking=None,
            cache_prefix=None,
            max_awarded_marks=3,
        )
        self.assertEqual(parsed.awarded_marks, 3)

    def test_effort_mapping(self) -> None:
        self.assertEqual(effort_for("minimal"), "low")
        self.assertEqual(effort_for("low"), "low")
        self.assertEqual(effort_for("medium"), "medium")
        self.assertEqual(effort_for("high"), "high")
        with self.assertRaises(ValueError):
            effort_for("xhigh-ish")
        for level, expected in [("minimal", "low"), ("medium", "medium"), ("high", "high")]:
            with self.subTest(level=level):
                fake = _FakeAnthropic(_message(_VALID_MARK))
                AnthropicAdapter(fake).generate(
                    model=_HAIKU,
                    system_prompt="sys",
                    user_prompt="user",
                    response_schema=AIMarkResponse,
                    thinking=level,
                    cache_prefix=None,
                )
                self.assertEqual(fake.messages.calls[0]["output_config"]["effort"], expected)
                self.assertEqual(fake.messages.calls[0]["thinking"], {"type": "adaptive"})
        fake = _FakeAnthropic(_message(_VALID_MARK))
        AnthropicAdapter(fake).generate(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking=None,
            cache_prefix=None,
        )
        self.assertNotIn("effort", fake.messages.calls[0]["output_config"])

    def test_prompt_caching_marks_system_and_prefix(self) -> None:
        fake = _FakeAnthropic(_message(_VALID_MARK), _message(_VALID_MARK))
        adapter = AnthropicAdapter(fake)
        adapter.generate(
            model=_HAIKU,
            system_prompt=_LONG_SYSTEM,
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking=None,
            cache_prefix="mark scheme",
        )
        first = fake.messages.calls[0]
        self.assertEqual(
            first["system"],
            [
                {
                    "type": "text",
                    "text": _LONG_SYSTEM,
                    "cache_control": {"type": "ephemeral", "ttl": "5m"},
                }
            ],
        )
        self.assertEqual(
            first["messages"],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "mark scheme",
                            "cache_control": {"type": "ephemeral", "ttl": "5m"},
                        },
                        {"type": "text", "text": "user"},
                    ],
                }
            ],
        )
        adapter.generate(
            model=_HAIKU,
            system_prompt=_LONG_SYSTEM,
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking=None,
            cache_prefix=None,
        )
        self.assertEqual(fake.messages.calls[1]["messages"], [{"role": "user", "content": "user"}])

    def test_sdk_errors_split_into_transient_and_permanent(self) -> None:
        for status in (408, 409, 429, 500, 503, 529):
            with self.subTest(status=status):
                adapter = AnthropicAdapter(_FakeAnthropic(_status_error(status)))
                with self.assertRaises(ProviderTransientError):
                    adapter.complete(
                        model=_HAIKU,
                        system_prompt="s",
                        user_prompt="u",
                        response_schema=AIMarkResponse,
                        thinking=None,
                        cache_prefix=None,
                    )
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        adapter = AnthropicAdapter(_FakeAnthropic(anthropic.APIConnectionError(request=request)))
        with self.assertRaises(ProviderTransientError):
            adapter.complete(
                model=_HAIKU,
                system_prompt="s",
                user_prompt="u",
                response_schema=AIMarkResponse,
                thinking=None,
                cache_prefix=None,
            )
        for status in (400, 401):
            with self.subTest(status=status):
                adapter = AnthropicAdapter(_FakeAnthropic(_status_error(status)))
                with self.assertRaises(ExternalServiceError) as ctx:
                    adapter.complete(
                        model=_HAIKU,
                        system_prompt="s",
                        user_prompt="u",
                        response_schema=AIMarkResponse,
                        thinking=None,
                        cache_prefix=None,
                    )
                self.assertNotIsInstance(ctx.exception, ProviderTransientError)

    def test_model_prefix(self) -> None:
        self.assertTrue(is_anthropic_model("claude-haiku-5-5"))
        self.assertFalse(is_anthropic_model("gemini-3.8-flash"))
        self.assertFalse(is_anthropic_model("anthropic.claude-haiku-5-5"))

    def test_haiku_price_row_pinned(self) -> None:
        settings = make_settings(tempfile.mkdtemp())
        row = price_row(_HAIKU, settings, on=_TODAY)
        self.assertEqual((row.input, row.cached_input, row.output), (0.0001, 0.00001, 0.0005))


class ImageInputTests(unittest.TestCase):
    """Page images go to Claude as base64 ``image`` blocks, ahead of the text."""

    def _complete(self, images: list[bytes], **kwargs: Any) -> dict[str, Any]:
        fake = _FakeAnthropic(_message(_VALID_MARK))
        AnthropicAdapter(fake).complete(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt=kwargs.pop("user_prompt", "user"),
            response_schema=AIMarkResponse,
            thinking="low",
            cache_prefix=kwargs.pop("cache_prefix", None),
            images=images,
        )
        (call,) = fake.messages.calls
        return call

    def test_images_go_first_as_base64_blocks_in_page_order(self) -> None:
        png, jpeg = _image(40, 60), _image(30, 20, "JPEG")
        call = self._complete([png, jpeg])
        (message,) = call["messages"]
        self.assertEqual(message["role"], "user")
        content = message["content"]
        # Several images: a page-index label precedes each (F1).
        self.assertEqual([b["type"] for b in content], ["text", "image", "text", "image", "text"])
        self.assertEqual(content[1]["source"]["type"], "base64")
        # Small pages are sent exactly as they came: same bytes, same order.
        self.assertEqual(_sent_images(call), [("image/png", png), ("image/jpeg", jpeg)])
        self.assertEqual(content[4], {"type": "text", "text": "user"})
        # The base64 text has no line breaks (the API rejects them).
        self.assertNotIn("\n", content[1]["source"]["data"])

    def test_several_images_are_each_preceded_by_a_page_index_label(self) -> None:
        # Evidence: binding-investigation.md, 3 of 22 full-script reads numbered 1..N.
        pages = [_image(10 + i, 20) for i in range(3)]
        content = self._complete(pages)["messages"][0]["content"]
        self.assertEqual(
            [b["type"] for b in content],
            ["text", "image", "text", "image", "text", "image", "text"],
        )
        self.assertEqual(
            [b["text"] for b in content[0:6:2]],
            ["Page index 0:", "Page index 1:", "Page index 2:"],
        )
        self.assertEqual(content[-1], {"type": "text", "text": "user"})

    def test_a_single_image_carries_no_label(self) -> None:
        content = self._complete([_image(10, 10)])["messages"][0]["content"]
        self.assertEqual([b["type"] for b in content], ["image", "text"])

    def test_the_images_breakpoint_stays_on_the_last_image_and_labels_are_unmarked(self) -> None:
        big = [_image(900, 900), _image(901, 900)]
        fake = _FakeAnthropic(_message(_VALID_MARK))
        AnthropicAdapter(fake).complete(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking="low",
            cache_prefix=None,
            images=big,
            cache_plan=CachePlan(("images",)),
        )
        content = fake.messages.calls[0]["messages"][0]["content"]
        marked = [i for i, b in enumerate(content) if "cache_control" in b]
        self.assertEqual(marked, [3])
        self.assertEqual(content[3]["type"], "image")

    def test_file_ids_are_labelled_the_same_way(self) -> None:
        blocks = anthropic_adapter.labelled_pictures(
            anthropic_adapter.file_image_blocks(["file_a", "file_b"])
        )
        self.assertEqual([b["type"] for b in blocks], ["text", "image", "text", "image"])
        self.assertEqual(blocks[2], {"type": "text", "text": "Page index 1:"})
        self.assertEqual(blocks[3]["source"], {"type": "file", "file_id": "file_b"})

    def test_images_come_before_a_cached_prefix_too(self) -> None:
        png = _image(10, 10)
        call = self._complete([png], cache_prefix=_LONG_PREFIX)
        content = call["messages"][0]["content"]
        self.assertEqual([b["type"] for b in content], ["image", "text", "text"])
        self.assertEqual(
            content[1:],
            [
                {
                    "type": "text",
                    "text": _LONG_PREFIX,
                    "cache_control": {"type": "ephemeral", "ttl": "5m"},
                },
                {"type": "text", "text": "user"},
            ],
        )

    def test_no_images_sends_the_message_as_before(self) -> None:
        call = self._complete([])
        self.assertEqual(call["messages"], [{"role": "user", "content": "user"}])

    def test_a_call_timeout_is_passed_to_the_request(self) -> None:
        fake = _FakeAnthropic(_message(_VALID_MARK))
        AnthropicAdapter(fake).complete(
            model=_HAIKU,
            system_prompt="sys",
            user_prompt="user",
            response_schema=AIMarkResponse,
            thinking="low",
            cache_prefix=None,
            timeout_seconds=7.5,
        )
        self.assertEqual(fake.messages.calls[0]["timeout"], 7.5)

    def test_no_call_timeout_leaves_the_sdk_default(self) -> None:
        call = self._complete([])
        self.assertNotIn("timeout", call)

    def test_a_timed_out_request_is_final_not_retried(self) -> None:
        fake = _FakeAnthropic(_message(_VALID_MARK))
        fake.messages.create = MagicMock(  # type: ignore[method-assign]
            side_effect=anthropic.APITimeoutError(
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            )
        )
        with self.assertRaises(ProviderError) as ctx:
            AnthropicAdapter(fake).complete(
                model=_HAIKU,
                system_prompt="sys",
                user_prompt="user",
                response_schema=AIMarkResponse,
                thinking="low",
                cache_prefix=None,
                timeout_seconds=1.0,
            )
        self.assertNotIsInstance(ctx.exception, ProviderTransientError)
        self.assertIsInstance(ctx.exception.__cause__, anthropic.APITimeoutError)

    def test_too_many_pages_are_refused_before_any_request(self) -> None:
        fake = _FakeAnthropic(_message(_VALID_MARK))
        images = [_image(8, 8)] * (anthropic_adapter.MAX_IMAGES_PER_REQUEST + 1)
        with self.assertRaisesRegex(ProviderError, "images"):
            AnthropicAdapter(fake).complete(
                model=_HAIKU,
                system_prompt="sys",
                user_prompt="user",
                response_schema=AIMarkResponse,
                thinking="low",
                cache_prefix=None,
                images=images,
            )
        self.assertEqual(fake.messages.calls, [])

    def test_an_image_over_the_per_image_size_is_refused(self) -> None:
        png = _image(64, 64)
        with (
            patch.object(anthropic_adapter, "MAX_IMAGE_BASE64_BYTES", 10),
            self.assertRaisesRegex(ProviderError, "page 1"),
        ):
            self._complete([png])

    def test_bytes_that_are_not_png_or_jpeg_are_refused(self) -> None:
        for data in (b"GIF89a....", b""):
            with self.subTest(data=data[:6]), self.assertRaises(ProviderError):
                self._complete([data])


class ClientDispatchTests(_ClientTestCase):
    def test_dispatch_by_model_prefix(self) -> None:
        client, fake, genai = self._client(_message(_VALID_MARK))
        result = self._mark(client)
        self.assertEqual(result.awarded_marks, 2)
        self.assertEqual(len(fake.messages.calls), 1)
        genai.models.generate_content.assert_not_called()

        # The reply is cached by the client: a second identical call is free.
        self.assertEqual(self._mark(client), result)
        self.assertEqual(len(fake.messages.calls), 1)

        # A Gemini model on the same client never touches the Anthropic SDK.
        genai.models.generate_content.return_value = mock_response(json.dumps(_VALID_MARK))
        self._mark(client, model="gemini-3.8-flash")
        genai.models.generate_content.assert_called_once()
        self.assertEqual(len(fake.messages.calls), 1)

        # A claude- model reached through task_tag routing dispatches too.
        settings = _settings(self.tmp, correction_model=_HAIKU)
        client2, fake2, genai2 = self._client(_message(_VALID_MARK), settings=settings)
        self._mark(client2, model=None, cache_mode="bypass")
        self.assertEqual(len(fake2.messages.calls), 1)
        genai2.models.generate_content.assert_not_called()

    def test_usage_fills_call_record_with_provider_anthropic(self) -> None:
        client, _fake, _genai = self._client(
            _message(
                _VALID_MARK,
                input_tokens=600,
                cache_read=3_000,
                cache_write=400,
                output_tokens=700,
                thinking_tokens=300,
            )
        )
        self._mark(client, attempt="first", question_id="Q1")
        (rec,) = process_call_records()
        self.assertEqual(rec.provider, "anthropic")
        self.assertEqual(rec.model, _HAIKU)
        self.assertEqual(rec.input_tokens, 4_000)  # 600 + 3000 + 400, the plain total
        self.assertEqual(rec.cached_tokens, 3_000)
        self.assertEqual(rec.output_tokens, 700)
        self.assertEqual(rec.thinking_tokens, 300)
        self.assertEqual(rec.attempt, "first")
        self.assertEqual(rec.question_id, "Q1")
        self.assertTrue(rec.parse_ok)
        settings = make_settings(self.tmp)
        expected = price_call(
            _HAIKU,
            settings,
            input_tokens=4_000,
            cached_tokens=3_000,
            output_tokens=700,
            cache_write_5m_tokens=400,
            on=_TODAY,
        )
        self.assertAlmostEqual(rec.usd_now, expected, places=12)
        self.assertEqual(rec.usd_2027, rec.usd_now)
        self.assertAlmostEqual(
            expected, (600 * 0.0001 + 3_000 * 0.00001 + 400 * 0.000125 + 700 * 0.0005) / 1000
        )

    def test_cache_write_premium_priced(self) -> None:
        client, _fake, _genai = self._client(
            _message(_VALID_MARK, input_tokens=1_000, cache_write=2_000, output_tokens=0)
        )
        self._mark(client)
        (rec,) = process_call_records()
        # uncached 1000 + cache write 2000 at 1.25x the input rate.
        self.assertAlmostEqual(rec.usd_now, (1_000 + 1.25 * 2_000) * 0.0001 / 1000, places=12)
        self.assertEqual(rec.usd_2027, rec.usd_now)

    def test_sdk_cache_creation_split_into_5m_and_1h(self) -> None:
        # The real SDK path: cache_creation.ephemeral_5m_input_tokens and
        # ephemeral_1h_input_tokens are read when cache_creation is not None.
        client, _fake, _genai = self._client(
            _message(
                _VALID_MARK,
                input_tokens=1_000,
                cache_write=3_000,  # for consistency, even though the split takes precedence
                output_tokens=0,
                cache_write_5m=2_000,
                cache_write_1h=1_000,
            )
        )
        self._mark(client)
        (rec,) = process_call_records()
        # The split cache_creation structure is read: 5m and 1h are separate.
        self.assertEqual(rec.cache_write_5m_tokens, 2_000)
        self.assertEqual(rec.cache_write_1h_tokens, 1_000)
        # input_tokens is the sum: uncached + cache_write_5m + cache_write_1h
        self.assertEqual(rec.input_tokens, 1_000 + 2_000 + 1_000)
        # USD: 1000 uncached @ 0.0001 + 2000 5m @ 0.000125 + 1000 1h @ 0.000200
        expected_usd = (1_000 * 0.0001 + 2_000 * 0.000125 + 1_000 * 0.000200) / 1000
        self.assertAlmostEqual(rec.usd_now, expected_usd, places=12)
        self.assertEqual(rec.usd_2027, rec.usd_now)

    def test_sdk_exception_outside_api_error_becomes_external_service_error(self) -> None:
        client, fake, _genai = self._client(anthropic.AnthropicError("boom"))
        with self.assertRaises(ExternalServiceError):
            self._mark(client)
        self.assertEqual(len(fake.messages.calls), 1)

    def test_programming_errors_are_not_rewrapped(self) -> None:
        for exc in (TypeError("t"), AttributeError("a"), AssertionError("x")):
            with self.subTest(exc=type(exc).__name__):
                client, fake, _genai = self._client(exc)
                with self.assertRaises(type(exc)):
                    self._mark(client, cache_mode="bypass")
                self.assertEqual(len(fake.messages.calls), 1)

    def test_record_thinking_is_the_effort_sent(self) -> None:
        settings = _settings(self.tmp, thinking_level_for={"correction": "high"})
        client, fake, _genai = self._client(_message(_VALID_MARK), settings=settings)
        self._mark(client)
        self.assertEqual(fake.messages.calls[0]["output_config"]["effort"], "high")
        (rec,) = process_call_records()
        self.assertEqual(rec.thinking, "high")
        self.assertEqual(client.resolved_thinking("correction", _HAIKU), "high")

    def test_transient_error_retried_permanent_not(self) -> None:
        client, fake, _genai = self._client(
            _status_error(429),
            _status_error(529),
            _status_error(500),
            _message(_VALID_MARK),
            settings=_settings(self.tmp, max_retries=3),
        )
        self.assertEqual(self._mark(client).awarded_marks, 2)
        self.assertEqual(len(fake.messages.calls), 4)

        client, fake, _genai = self._client(
            _status_error(400),
            _message(_VALID_MARK),
            settings=_settings(self.tmp, max_retries=3),
        )
        with self.assertRaises(ExternalServiceError):
            self._mark(client, cache_mode="bypass")
        self.assertEqual(len(fake.messages.calls), 1)

        # Exhausted transient retries surface as ExternalServiceError.
        client, fake, _genai = self._client(
            _status_error(529),
            _status_error(529),
            settings=_settings(self.tmp, max_retries=1),
        )
        with self.assertRaises(ExternalServiceError):
            self._mark(client, cache_mode="bypass")
        self.assertEqual(len(fake.messages.calls), 2)

    def test_max_tokens_stop_is_retried_and_still_billed(self) -> None:
        client, fake, _genai = self._client(
            _message('{"awarded_marks": 2', stop_reason="max_tokens"),
            _message(_VALID_MARK),
        )
        self._mark(client)
        self.assertEqual(len(fake.messages.calls), 2)
        self.assertEqual([r.parse_ok for r in process_call_records()], [False, True])

    def test_max_tokens_twice_fails_after_one_fresh_retry(self) -> None:
        """Not a tenacity-transient: a runaway is paid for twice at most, not max_retries + 1."""
        truncated = '{"awarded_marks": 2'
        client, fake, _genai = self._client(
            *[_message(truncated, stop_reason="max_tokens") for _ in range(4)],
            settings=_settings(self.tmp, max_retries=3),
        )
        with self.assertRaisesRegex(ExternalServiceError, "max_tokens"):
            self._mark(client, cache_mode="bypass")
        self.assertEqual(len(fake.messages.calls), 2)
        self.assertEqual([r.parse_ok for r in process_call_records()], [False, False])

    def test_out_of_bounds_reply_goes_through_schema_correction_retry(self) -> None:
        client, fake, _genai = self._client(
            _message({**_VALID_MARK, "awarded_marks": -2}),
            _message({**_VALID_MARK, "confidence": 7}),
        )
        with self.assertRaises(ParseError):
            self._mark(client)
        self.assertEqual(len(fake.messages.calls), 2)
        self.assertIn("failed validation", fake.messages.calls[1]["messages"][0]["content"])
        self.assertEqual([r.parse_ok for r in process_call_records()], [False, False])

    def test_files_rejected(self) -> None:
        client, fake, genai = self._client(_message(_VALID_MARK))
        with self.assertRaises(ValueError):
            self._mark(client, file_paths=[Path(self.tmp) / "scheme.pdf"])
        self.assertEqual(fake.messages.calls, [])
        genai.files.upload.assert_not_called()

    def test_image_parts_are_sent_to_claude(self) -> None:
        pages = [_image(20, 30), _image(30, 20)]
        client, fake, genai = self._client(_message(_VALID_MARK))
        self._mark(client, image_parts=pages, media_resolution="high")
        (call,) = fake.messages.calls
        fitted = image_fit.fit(pages).images
        self.assertEqual(_sent_images(call), [("image/png", fitted[0]), ("image/png", fitted[1])])
        self.assertEqual(
            call["messages"][0]["content"][-1], {"type": "text", "text": "Mark this answer."}
        )
        genai.models.generate_content.assert_not_called()

    def test_files_api_off_keeps_gemini_uploads_unused(self) -> None:
        """With claude_files_api off, a claude- call sends the bytes and never ensures uploads."""
        pages = [_image(20, 30)]
        settings = _settings(self.tmp)
        settings = settings.model_copy(
            update={"gemini": settings.gemini.model_copy(update={"claude_files_api": False})}
        )
        client, fake, genai = self._client(_message(_VALID_MARK), settings=settings)
        uploads = MagicMock(spec=ImageUploads)
        uploads.matches.return_value = True
        self._mark(client, image_parts=pages, image_uploads=uploads)
        uploads.ensure.assert_not_called()
        uploads.for_claude.assert_not_called()
        self.assertEqual(
            _sent_images(fake.messages.calls[0]), [("image/png", image_fit.fit(pages).images[0])]
        )
        genai.files.upload.assert_not_called()

    def test_claude_image_cache_key_follows_the_image_bytes(self) -> None:
        client, _fake, _genai = self._client()
        args: dict[str, Any] = {
            "system_prompt": "sys",
            "user_prompt": "user",
            "response_schema": AIMarkResponse,
            "prompt_version": "v1",
            "model": _HAIKU,
            "task_tag": "binding_second_read",
        }
        no_images = client.structured_cache_key(**args)
        one = client.structured_cache_key(image_parts=[b"page-a"], **args)
        other = client.structured_cache_key(image_parts=[b"page-b"], **args)
        self.assertEqual(len({no_images, one, other}), 3)
        self.assertEqual(one, client.structured_cache_key(image_parts=[b"page-a"], **args))
        # The same hashing as a Gemini call: the files component is the bytes' hash.
        fingerprint = client._params_fingerprint(_HAIKU, "binding_second_read", AIMarkResponse)
        self.assertEqual(
            one,
            client._cache_key(
                _HAIKU, "sys", "user", "v1", None, "", fingerprint, image_parts=[b"page-a"]
            ),
        )

    def test_an_image_call_is_cached_and_replayed_by_bytes(self) -> None:
        page_a, page_b = _image(20, 30), _image(21, 30)
        client, fake, _genai = self._client(_message(_VALID_MARK), _message(_VALID_MARK))
        self._mark(client, image_parts=[page_a])
        self._mark(client, image_parts=[page_a])
        self.assertEqual(len(fake.messages.calls), 1)
        self._mark(client, image_parts=[page_b])
        self.assertEqual(len(fake.messages.calls), 2)

    def test_image_tokens_are_priced_as_input(self) -> None:
        """Anthropic bills image tokens inside ``usage.input_tokens``: nothing special."""
        client, _fake, _genai = self._client(
            _message(_VALID_MARK, input_tokens=48_000, output_tokens=2_000)
        )
        self._mark(client, image_parts=[_image(20, 30)], task_tag="binding_second_read")
        (rec,) = process_call_records()
        self.assertEqual(rec.provider, "anthropic")
        self.assertEqual(rec.task_tag, "binding_second_read")
        self.assertEqual(rec.input_tokens, 48_000)
        self.assertEqual(rec.cached_tokens, 0)
        self.assertAlmostEqual(rec.usd_now, (48_000 * 0.0001 + 2_000 * 0.0005) / 1000, places=12)

    def test_missing_api_key_is_a_permanent_error(self) -> None:
        settings = _settings(self.tmp).model_copy(update={"anthropic_api_key": None})
        client = GeminiClient(settings, _genai_client=MagicMock(), ledger=None)
        with self.assertRaises(ExternalServiceError):
            self._mark(client)

    def test_claude_cache_key_carries_a_provider_component(self) -> None:
        client, _fake, _genai = self._client()
        args: dict[str, Any] = {
            "system_prompt": "sys",
            "user_prompt": "user",
            "response_schema": AIMarkResponse,
            "prompt_version": "v1",
            "task_tag": "correction",
        }
        fp_claude = client._params_fingerprint(_HAIKU, "correction", AIMarkResponse)
        with patch("lemely.io.gemini.is_anthropic_model", return_value=False):
            fp_without_provider = client._params_fingerprint(_HAIKU, "correction", AIMarkResponse)
        self.assertNotEqual(fp_claude, fp_without_provider)
        self.assertNotEqual(
            client.structured_cache_key(model=_HAIKU, **args),
            client.structured_cache_key(model="claude-haiku-5-6", **args),
        )


class _PinnedSchema(BaseModel):
    value: str


class GeminiCacheKeyStabilityTests(unittest.TestCase):
    def test_gemini_cache_keys_unchanged(self) -> None:
        """Values captured on 983c977e, before this task touched gemini.py.

        Every Gemini entry already on disk is addressed by these keys; the
        Anthropic provider component must not move a single one of them. They
        depend on the default ``thinking_level_for``, so a deliberate change to
        those defaults is the one legitimate reason to re-capture them. The two
        ``extraction``-tag keys were re-captured when ``max_output_tokens_for``
        began capping that tag at 16384 (cost-ladder B12), and again when the
        shipped ``extraction`` cap was raised to 32768 (the cap is part of the
        params fingerprint, so every extraction-tag key moves with it; the cache
        entries written under 16384 are simply not reused). The ``correction`` and
        untagged keys did not move either time, which is the proof the cap is
        tag-scoped.
        """
        client = GeminiClient(
            make_settings(tempfile.mkdtemp()), _genai_client=object(), ledger=None
        )
        pinned = [
            ("gemini-3.8-flash", "correction", "62e1535661dcbc4c"),
            ("gemini-2.5-flash", None, "95b0df425f53e2b3"),
            ("gemini-3.5-flash-lite", "extraction", "e085585624b85b62"),
        ]
        for model, tag, expected in pinned:
            with self.subTest(model=model, tag=tag):
                self.assertEqual(
                    client.structured_cache_key(
                        system_prompt="sys",
                        user_prompt="user",
                        response_schema=_PinnedSchema,
                        prompt_version="v1",
                        model=model,
                        task_tag=tag,
                    ),
                    expected,
                )
        self.assertEqual(
            client.structured_cache_key(
                system_prompt="sys",
                user_prompt="user",
                image_parts=[b"png"],
                media_resolution="medium",
                response_schema=_PinnedSchema,
                prompt_version="v1",
                model="gemini-3.8-flash",
                task_tag="extraction",
            ),
            "2ccf959d2b070367",
        )


if __name__ == "__main__":
    unittest.main()
