"""Flow C1: a Claude request is sized against the 100k price tier before it is sent.

Haiku 5.5 prices every token at 5x once one request's total input passes 100k, so the size
of a request is a money question. These tests pin the pure arithmetic, the header-only fit
estimate the planner uses, and the configured ceiling.
"""

from __future__ import annotations

import io
from unittest.mock import patch

import pytest
from PIL import Image
from pydantic import ValidationError

from lemely.io.llm import image_fit, token_budget
from lemely.runtime.config import GeminiSettings


def _png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("L", (width, height), 255).save(buf, "PNG")
    return buf.getvalue()


def test_text_estimate_runs_on_the_high_side() -> None:
    # Instruction text with numbers and symbols measured ~2.7 characters a token.
    assert token_budget.estimate_text_tokens(3_000) >= 1_000
    assert token_budget.estimate_text_tokens(0) == 0


def test_request_estimate_adds_safety_page_labels_text_and_overhead() -> None:
    got = token_budget.estimate_request_tokens(image_tokens=50_000, images=10, text_chars=9_000)
    expected = (
        55_000  # images x 1.10
        + 10 * token_budget.PAGE_LABEL_TOKENS
        + 3_000  # 9,000 characters at 3 a token
        + token_budget.REQUEST_OVERHEAD_TOKENS
    )
    assert got == expected


@pytest.mark.parametrize(("images", "chars"), [(20, 10_000), (12, 30_000), (40, 2_000), (1, 0)])
def test_image_budget_is_the_largest_that_keeps_the_request_under_the_ceiling(
    images: int, chars: int
) -> None:
    budget = token_budget.image_budget(90_000, images=images, text_chars=chars)
    assert (
        token_budget.estimate_request_tokens(image_tokens=budget, images=images, text_chars=chars)
        <= 90_000
    )
    assert (
        token_budget.estimate_request_tokens(
            image_tokens=budget + 1, images=images, text_chars=chars
        )
        > 90_000
    )


def test_image_budget_is_never_below_one_token() -> None:
    assert token_budget.image_budget(90_000, images=10, text_chars=10_000_000) == 1


def test_job_budget_leaves_the_text_allowance_for_a_handle_shared_by_several_calls() -> None:
    assert token_budget.job_image_budget(90_000, images=20) == token_budget.image_budget(
        90_000,
        images=20,
        text_chars=token_budget.JOB_TEXT_ALLOWANCE_TOKENS * token_budget.CHARS_PER_TOKEN,
    )


def test_request_budget_is_the_smaller_of_the_configured_budget_and_the_ceiling_share() -> None:
    g = GeminiSettings()
    assert token_budget.request_image_budget(g, images=20, text_chars=10_000) < (
        g.claude_image_token_budget
    )
    small = GeminiSettings(claude_image_token_budget=700)
    assert token_budget.request_image_budget(small, images=2, text_chars=100) == 700


def test_ceiling_defaults_below_the_tier_line_and_cannot_reach_it() -> None:
    assert GeminiSettings().claude_request_token_ceiling == 90_000
    assert GeminiSettings().claude_request_token_ceiling < token_budget.TIER_LINE_TOKENS
    GeminiSettings(claude_request_token_ceiling=99_000)
    with pytest.raises(ValidationError):
        GeminiSettings(claude_request_token_ceiling=100_000)


@pytest.mark.parametrize("budget", [95_000, 70_000, 40_000, 5_000])
def test_fit_estimate_matches_the_real_fit(budget: int) -> None:
    pages = [_png(1555, 2200)] * 20
    estimate = image_fit.estimate_fit_tokens(pages, token_budget=budget, floor_px=1568)
    real = image_fit.fit(pages, byte_limit=None, token_budget=budget, floor_px=1568, enhance=False)
    assert estimate.tokens == real.est_tokens
    assert estimate.long_edge == real.long_edge
    assert estimate.page_tokens == real.page_tokens


def test_fit_estimate_reads_headers_only() -> None:
    pages = [_png(1555, 2200)] * 3
    with patch("lemely.io.llm.image_fit._encode") as encode:
        image_fit.estimate_fit_tokens(pages, token_budget=95_000, floor_px=1568)
    encode.assert_not_called()
