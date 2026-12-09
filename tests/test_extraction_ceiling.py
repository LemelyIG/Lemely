"""Flow C1: no single extraction request reaches Haiku 5.5's 100k price tier (5x past it).

The provider sizes every image request against ``gemini.claude_request_token_ceiling`` (text
included, estimate checked against the count endpoint and the reply's own usage), the Files API
handle fits once per job against the same ceiling, and a script that cannot be read in one call
at the floor size is read as an overview plus chunks, each chunk under the ceiling. Pages are
sized at no more than ``claude_image_max_px`` (2000 px), where the formula is what the API counts.
"""

from __future__ import annotations

import dataclasses
import io
import tempfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import structlog
from PIL import Image
from pydantic import BaseModel
from structlog.testing import capture_logs

from lemely.core.loose_schemas import MarkScheme
from lemely.io.binding.chunked_read import (
    OVERVIEW_TASK_TAG,
    ChunkedLabelReader,
    PageEntry,
    PageMap,
)
from lemely.io.binding.label_binder import LabelBinder, parse_stream_items
from lemely.io.gemini import GeminiClient
from lemely.io.llm import image_fit, token_budget
from lemely.io.llm.claude_provider import ClaudeProvider
from lemely.io.llm.provider import Usage
from lemely.io.llm.request import LEGACY_CLAUDE_CACHE_PLAN, ImageInput, LLMRequest
from lemely.io.providers.anthropic_adapter import AnthropicReply, _request_parts, _usage_of
from lemely.io.rasterise import RasterisedPage
from tests.gemini_fakes import fake_genai_client, make_settings
from tests.test_extraction_binding import _ROOT

_HAIKU = "claude-haiku-5-5"
_W, _H = 1555, 2200  # a 200 DPI A4 scan, as the rasteriser makes it


def _png(width: int, height: int, grey: int = 255) -> bytes:
    buf = io.BytesIO()
    Image.new("L", (width, height), grey).save(buf, "PNG")
    return buf.getvalue()


def _settings(**gemini: Any):  # type: ignore[no-untyped-def]
    base = make_settings(tempfile.mkdtemp())
    update = {"claude_image_enhance": False, "claude_files_api": False, **gemini}
    return base.model_copy(update={"gemini": base.gemini.model_copy(update=update)})


def _scheme() -> MarkScheme:
    import json

    path = _ROOT / "corpus" / "mark-schemes" / "0625_w24_ms_41.json"
    return MarkScheme.model_validate(json.loads(path.read_text(encoding="utf-8")))


class _Out(BaseModel):
    ok: bool = True


class _Adapter:
    """A stand-in for ``AnthropicAdapter``: records what is sent and counted."""

    def __init__(self, *, counts: list[int | None] | None = None, input_tokens: int = 60_000):
        self.sent: list[dict[str, Any]] = []
        self.count_calls: list[dict[str, Any]] = []
        self._counts = list(counts or [])
        self._input_tokens = input_tokens

    def complete(self, **kwargs: Any) -> AnthropicReply:
        self.sent.append(kwargs)
        usage = Usage(
            input_tokens=self._input_tokens, cached_tokens=0, output_tokens=10, thinking_tokens=0
        )
        return AnthropicReply(text="{}", usage=usage, stop_reason="end_turn")

    def count_tokens(self, **kwargs: Any) -> int | None:
        self.count_calls.append(kwargs)
        return self._counts.pop(0) if self._counts else None


def _request(pages: int, *, system_chars: int = 10_700, prompt_chars: int = 5_300) -> LLMRequest:
    image = _png(_W, _H)
    return LLMRequest(
        model=_HAIKU,
        task_tag="extraction",
        system="s" * system_chars,
        prompt="p" * prompt_chars,
        response_schema=_Out,
        images=tuple(ImageInput(image) for _ in range(pages)),
        cache_plan=LEGACY_CLAUDE_CACHE_PLAN,
    )


def _sent_tokens(call: dict[str, Any]) -> int:
    return sum(
        image_fit.estimate_tokens(*Image.open(io.BytesIO(data)).size) for data in call["images"]
    )


def _long_edge(call: dict[str, Any]) -> int:
    return max(max(Image.open(io.BytesIO(data)).size) for data in call["images"])


# --- the provider keeps every request under the ceiling --------------------------------------


# About 32 pages at the 1568 px floor is the most one request holds under the ceiling; longer
# scripts never reach the provider whole, the chunker splits them (tests below).
@pytest.mark.parametrize("pages", [12, 16, 20, 24, 30, 32])
def test_no_request_for_a_12_to_32_page_script_reaches_the_ceiling(pages: int) -> None:
    settings = _settings()
    adapter = _Adapter()
    request = _request(pages)
    ClaudeProvider(adapter, settings).complete(request, log=structlog.get_logger())  # type: ignore[arg-type]
    (call,) = adapter.sent
    total = token_budget.estimate_request_tokens(
        image_tokens=_sent_tokens(call),
        images=pages,
        text_chars=len(request.system) + len(request.prompt),
    )
    assert total <= settings.gemini.claude_request_token_ceiling < token_budget.TIER_LINE_TOKENS


def test_twenty_a4_pages_with_the_real_extraction_text_go_whole_at_2000_px() -> None:
    # Measured: 20 pages at 1555x2200 and 12,243 characters of prompt and scheme are 80.4k
    # tokens, under the ceiling. The ceiling must not push them below 2000 px, the size the API
    # counts them at (and the largest size sent).
    adapter = _Adapter()
    ClaudeProvider(adapter, _settings()).complete(  # type: ignore[arg-type]
        _request(20, system_chars=10_700, prompt_chars=1_500), log=structlog.get_logger()
    )
    (call,) = adapter.sent
    assert len(call["images"]) == 20 and _long_edge(call) == 2000


def test_twenty_four_pages_step_down_to_fit_instead_of_going_over() -> None:
    adapter = _Adapter()
    ClaudeProvider(adapter, _settings()).complete(  # type: ignore[arg-type]
        _request(24, system_chars=10_700, prompt_chars=5_300), log=structlog.get_logger()
    )
    (call,) = adapter.sent
    assert len(call["images"]) == 24 and _long_edge(call) == 1800


def test_a_script_that_cannot_fit_at_the_floor_is_logged_as_over_the_tier() -> None:
    settings = _settings()
    with capture_logs() as logs:
        ClaudeProvider(_Adapter(), settings).complete(_request(60), log=structlog.get_logger())  # type: ignore[arg-type]
    (over,) = [e for e in logs if e["event"] == "claude_over_tier"]
    assert over["log_level"] == "error"
    assert over["est_total"] > over["ceiling"]


def test_the_preflight_logs_the_estimate_and_the_count_it_was_checked_against() -> None:
    settings = _settings()
    adapter = _Adapter(counts=[70_000], input_tokens=69_000)
    with capture_logs() as logs:
        ClaudeProvider(adapter, settings).complete(_request(20), log=structlog.get_logger())  # type: ignore[arg-type]
    (pre,) = [e for e in logs if e["event"] == "claude_token_preflight"]
    assert pre["counted_tokens"] == 70_000
    assert pre["ceiling"] == 90_000
    assert 60_000 < pre["est_total"] <= 90_000
    (check,) = [e for e in logs if e["event"] == "claude_token_check"]
    assert check["actual_tokens"] == 69_000
    assert check["counted_tokens"] == 70_000
    assert check["est_total"] == pre["est_total"]


def test_a_count_over_the_ceiling_refits_the_pages_once_and_counts_again() -> None:
    settings = _settings()
    adapter = _Adapter(counts=[96_000, 81_000])
    request = _request(20)
    with capture_logs() as logs:
        ClaudeProvider(adapter, settings).complete(request, log=structlog.get_logger())  # type: ignore[arg-type]
    assert len(adapter.count_calls) == 2
    first_fit = _sent_tokens({"images": adapter.count_calls[0]["images"]})
    sent_fit = _sent_tokens(adapter.sent[0])
    assert sent_fit < first_fit
    (pre,) = [e for e in logs if e["event"] == "claude_token_preflight"]
    assert pre["counted_tokens"] == 81_000 and pre["first_count"] == 96_000


def test_the_refit_removes_the_whole_excess_so_text_does_not_leave_it_over() -> None:
    # 20 pages at 2000 px are 75.4k formula tokens. A count of 105k is 15k over the ceiling
    # less the 3% margin, i.e. 17.7k of pages must go: 57.7k, which is the 1568 px step (46.4k).
    # Scaling the pages by the whole-request ratio aims at 62.7k and stops at 1800 px (61.3k),
    # which the API would still count at about 90.9k, over the ceiling.
    settings = _settings()
    adapter = _Adapter(counts=[105_000, 85_000])
    ClaudeProvider(adapter, settings).complete(_request(20), log=structlog.get_logger())  # type: ignore[arg-type]
    (call,) = adapter.sent
    assert _long_edge(call) == 1568


def test_a_count_exactly_at_the_ceiling_is_not_refitted() -> None:
    settings = _settings()
    adapter = _Adapter(counts=[settings.gemini.claude_request_token_ceiling])
    with capture_logs() as logs:
        ClaudeProvider(adapter, settings).complete(_request(20), log=structlog.get_logger())  # type: ignore[arg-type]
    assert len(adapter.count_calls) == 1
    assert _long_edge(adapter.sent[0]) == 2000
    assert not [e for e in logs if e["event"] == "claude_over_tier"]


def test_a_count_still_over_the_tier_line_after_the_refit_is_an_error() -> None:
    settings = _settings()
    adapter = _Adapter(counts=[130_000, 118_000])
    with capture_logs() as logs:
        ClaudeProvider(adapter, settings).complete(_request(20), log=structlog.get_logger())  # type: ignore[arg-type]
    (over,) = [e for e in logs if e["event"] == "claude_over_tier"]
    assert over["log_level"] == "error" and over["counted_tokens"] == 118_000


class _Uploads:
    """A Files API handle: ``ensure`` hands back the fit and ids, ``inline_fit`` the inline copy."""

    def __init__(self, request: LLMRequest, settings: Any) -> None:
        g = settings.gemini
        budget = token_budget.job_image_budget(
            g.claude_request_token_ceiling, images=len(request.images)
        )
        self.fitted = image_fit.fit(
            [i.data for i in request.images],
            byte_limit=None,
            token_budget=budget,
            floor_px=g.claude_image_floor_px,
            enhance=False,
            max_edge=g.claude_image_max_px,
        )
        self.ids = tuple(f"file_{n}" for n in range(len(request.images)))

    def ensure(self) -> tuple[Any, tuple[str, ...]]:
        return self.fitted, self.ids

    def inline_fit(self) -> Any:
        return self.fitted


def test_a_count_over_the_ceiling_on_the_files_route_is_sent_inline_and_refitted() -> None:
    settings = _settings(claude_files_api=True)
    request = _request(20)
    request = dataclasses.replace(request, uploads=_Uploads(request, settings))
    adapter = _Adapter(counts=[96_000, 81_000])
    with capture_logs() as logs:
        ClaudeProvider(adapter, settings).complete(request, log=structlog.get_logger())  # type: ignore[arg-type]
    (call,) = adapter.sent
    assert call["image_file_ids"] == ()
    assert len(call["images"]) == 20
    assert _sent_tokens(call) < sum(request.uploads.fitted.page_tokens)
    (pre,) = [e for e in logs if e["event"] == "claude_token_preflight"]
    assert pre["first_count"] == 96_000 and pre["counted_tokens"] == 81_000


def test_a_files_route_request_under_the_ceiling_keeps_its_uploaded_pages() -> None:
    settings = _settings(claude_files_api=True)
    request = _request(12)
    request = dataclasses.replace(request, uploads=_Uploads(request, settings))
    adapter = _Adapter(counts=[60_000])
    ClaudeProvider(adapter, settings).complete(request, log=structlog.get_logger())  # type: ignore[arg-type]
    (call,) = adapter.sent
    assert call["image_file_ids"] == request.uploads.ids and call["images"] == ()


# --- the Files API handle fits once per job against the same ceiling -------------------------


def test_the_files_api_handle_fits_against_the_ceiling_not_the_image_budget_alone() -> None:
    settings = _settings(claude_files_api=True)
    client = GeminiClient(settings, _genai_client=fake_genai_client(), ledger=None)
    pages = [_png(_W, _H, grey) for grey in range(20)]
    handle = client.image_uploads(pages, concurrency=1).for_claude(client)
    g = settings.gemini
    assert handle._token_budget == min(
        g.claude_image_token_budget,
        token_budget.job_image_budget(g.claude_request_token_ceiling, images=20),
    )
    assert handle._token_budget < g.claude_image_token_budget
    assert handle._max_edge == g.claude_image_max_px == 2000


# --- a script too long to read at a good resolution in one call is chunked -------------------


class _Model:
    """Answers the overview with the true map and each call with the truth for its pages."""

    def __init__(self, pages: list[RasterisedPage]) -> None:
        self.index = {p.png_bytes: p.index for p in pages}
        self.count = len(pages)
        self.calls: list[dict[str, Any]] = []

    def truth(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for p in range(self.count):
            items.append({"type": "label", "page": p, "text": f"{p + 1}", "kind": "printed"})
            items.append(
                {
                    "type": "answer",
                    "page": p,
                    "answer": f"answer {p + 1}",
                    "confidence": 0.9,
                    "placed_by": "position",
                }
            )
        # A question that starts on page 9 and carries on, unlabelled, onto page 10: the pair
        # a chunk boundary must neither drop nor repeat.
        items.append(
            {
                "type": "answer",
                "page": 10,
                "answer": "carried over",
                "confidence": 0.9,
                "placed_by": "position",
            }
        )
        items.sort(key=lambda item: item["page"])
        return items

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if kwargs["task_tag"] == OVERVIEW_TASK_TAG:
            return PageMap(
                pages=[PageEntry(page=p, labels=[f"{p + 1}"]) for p in range(self.count)]
            )
        sent = [self.index[b] for b in kwargs["image_parts"]]
        local = [
            {**item, "page": sent.index(item["page"])}
            for item in self.truth()
            if item["page"] in sent
        ]
        return kwargs["response_schema"].model_validate({"items": local})


def _pages(count: int) -> list[RasterisedPage]:
    return [
        RasterisedPage(index=i, width=_W, height=_H, png_bytes=_png(_W, _H, i * 10 % 256))
        for i in range(count)
    ]


def _client(**gemini: Any) -> GeminiClient:
    return GeminiClient(_settings(**gemini), _genai_client=fake_genai_client(), ledger=None)


def test_scripts_up_to_the_floor_fit_are_read_whole_and_longer_ones_are_chunked() -> None:
    reader = ChunkedLabelReader(_client(), tier_guard=True)
    # At the 1568 px floor a page is 2,319 tokens; the job budget is ~75k, so ~32 pages fit.
    assert [reader.applies(_pages(n), _HAIKU) for n in (12, 20, 24, 30)] == [False] * 4
    assert [reader.applies(_pages(n), _HAIKU) for n in (36, 40, 60)] == [True] * 3


@pytest.mark.parametrize("count", [12, 20, 24, 30, 40, 60])
def test_every_call_the_binder_makes_stays_under_the_ceiling(count: int) -> None:
    client = _client()
    pages = _pages(count)
    model = _Model(pages)
    binder = LabelBinder(client, chunked=ChunkedLabelReader(client, tier_guard=True))
    with patch.object(client, "generate_structured", side_effect=model):
        for tag in ("extraction", "binding_second_read"):
            binder.read(
                pages,
                _scheme(),
                uploads=MagicMock(),
                model=_HAIKU,
                extra_cache_key="k",
                task_tag=tag,
            )
    g = client._settings.gemini
    reads = [c for c in model.calls if c["task_tag"] != OVERVIEW_TASK_TAG]
    assert reads
    for call in reads:
        images = len(call["image_parts"])
        text_chars = len(call["system_prompt"]) + len(call["user_prompt"])
        # the whole-script call goes by the job's handle, a chunk by the request's own fit
        budget = (
            token_budget.job_image_budget(g.claude_request_token_ceiling, images=images)
            if call.get("image_uploads") is not None
            else token_budget.request_image_budget(g, images=images, text_chars=text_chars)
        )
        fit = image_fit.estimate_fit_tokens(
            call["image_parts"],
            token_budget=min(g.claude_image_token_budget, budget),
            floor_px=g.claude_image_floor_px,
            max_edge=g.claude_image_max_px,
        )
        total = token_budget.estimate_request_tokens(
            image_tokens=fit.tokens, images=images, text_chars=text_chars
        )
        assert total <= g.claude_request_token_ceiling, (count, images, total)


@pytest.mark.parametrize("ceiling", [30_000, 45_000, 60_000, 90_000])
def test_the_merge_keeps_every_item_once_wherever_the_chunks_fall(ceiling: int) -> None:
    client = _client(claude_request_token_ceiling=ceiling)
    pages = _pages(20)
    model = _Model(pages)
    reader = ChunkedLabelReader(client, tier_guard=True)
    with patch.object(client, "generate_structured", side_effect=model):
        merged = reader.read(
            pages, _scheme(), model=_HAIKU, extra_cache_key="k", task_tag="extraction"
        )
    assert merged.items == parse_stream_items(model.truth(), page_count=20).items
    chunk_calls = [c for c in model.calls if c["task_tag"] != OVERVIEW_TASK_TAG]
    assert len(chunk_calls) >= (1 if ceiling == 90_000 else 2)


def test_planning_the_chunks_encodes_no_page() -> None:
    client = _client()
    pages = _pages(20)
    model = _Model(pages)
    reader = ChunkedLabelReader(client, tier_guard=True)
    with (
        patch.object(client, "generate_structured", side_effect=model),
        patch("lemely.io.llm.image_fit._encode", return_value=b"thumb") as encode,
    ):
        reader.read(pages, _scheme(), model=_HAIKU, extra_cache_key="k", task_tag="extraction")
    # only the overview's thumbnails are encoded: the plan reads headers
    assert encode.call_count == len(pages)


# --- the cache and the usage the gateway and the API report ----------------------------------


def test_every_cache_breakpoint_asks_for_an_explicit_five_minute_write() -> None:
    system, message = _request_parts(
        system_prompt="s" * 2_100,
        user_prompt="u",
        cache_prefix="p" * 2_100,
        documents=(),
        images=(_png(100, 100),),
        image_file_ids=(),
        cache_plan=LEGACY_CLAUDE_CACHE_PLAN,
    )
    marked = [
        b["cache_control"]
        for b in [*system, *message["content"]]
        if "cache_control" in b  # type: ignore[index]
    ]
    assert marked
    assert all(m == {"type": "ephemeral", "ttl": "5m"} for m in marked)


def _message(*, fresh: int, read: int, created: int, w5: int, w1: int) -> SimpleNamespace:
    return SimpleNamespace(
        usage=SimpleNamespace(
            input_tokens=fresh,
            cache_read_input_tokens=read,
            cache_creation_input_tokens=created,
            output_tokens=10,
            output_tokens_details=None,
            cache_creation=SimpleNamespace(
                ephemeral_5m_input_tokens=w5, ephemeral_1h_input_tokens=w1
            ),
        )
    )


def test_usage_trusts_the_top_level_write_count_when_the_split_does_not_add_up() -> None:
    # The gateway's 0625_s20_23 row: 67,883 read, 5,439 written, and a 1-hour split that
    # repeats the read count. Pricing the split as it stands bills 135,768 tokens, tier 2.
    usage = _usage_of(_message(fresh=2, read=67_883, created=5_439, w5=0, w1=67_883))  # type: ignore[arg-type]
    assert usage.input_tokens == 2 + 67_883 + 5_439
    assert usage.cache_write_5m_tokens + usage.cache_write_1h_tokens == 5_439


def test_usage_with_a_split_that_adds_up_is_read_as_reported() -> None:
    usage = _usage_of(_message(fresh=2, read=102_929, created=5_999, w5=1_000, w1=4_999))  # type: ignore[arg-type]
    assert usage.input_tokens == 108_930
    assert (usage.cache_write_5m_tokens, usage.cache_write_1h_tokens) == (1_000, 4_999)
