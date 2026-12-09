"""Flow C1: a Claude request is sized against the 100k price tier before it is sent.

Haiku 5.5 prices every token at 5x once one request's total input passes 100k, so the size
of a request is a money question. These tests pin the pure arithmetic, the API-calibrated
page-token model, the header-only fit estimate the planner uses, and the configured ceiling.

The calibration (2026-12-08, through the magpie gateway, flow/extract/size_calib*.txt): a page
costs ``width * height / 750`` tokens once its long edge is held to 2000 px (1555x2200 and
1414x2000 both measured 3,741 to 3,748; 1109x1568 measured 2,315), text about 2.75 characters
a token (4,348 tokens for the 12,243 characters of the label prompt and scheme of 0580_s25_42).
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


def test_at_a_2000_px_long_edge_the_formula_matches_what_the_api_counted() -> None:
    # Measured through the gateway per page (marginal over a fixed ~2.6k prefix): 3,748 for a
    # 1414x2000 page, 3,067 for 1273x1800, 2,315 for 1109x1568.
    for (width, height), measured in {
        (1414, 2000): 3_748,
        (1273, 1800): 3_067,
        (1109, 1568): 2_315,
    }.items():
        assert image_fit.estimate_tokens(width, height) == pytest.approx(measured, rel=0.015)


def test_above_2000_px_a_page_cost_no_more_so_nothing_larger_is_sent() -> None:
    # 1555x2200, 1568x2217, 2000x2828 and 2576x3643 all measured 3,741 to 3,748 a page: the cost
    # of the 2000 px page. The formula would say 4,562 to 12,513, so the fit never goes above
    # 2000 and the formula stays exact.
    pages = [_png(1555, 2200)] * 3
    fitted = image_fit.fit(
        pages, byte_limit=None, token_budget=95_000, enhance=False, max_edge=2000
    )
    assert fitted.long_edge == 2000
    for data in fitted.images:
        assert max(Image.open(io.BytesIO(data)).size) == 2000
    assert fitted.est_tokens == 3 * 3_771


def test_steps_start_at_the_max_edge() -> None:
    assert image_fit.steps_for(1568, 19, max_edge=2000) == (2000, 1800, 1568)
    assert image_fit.steps_for(1568, 21, max_edge=2000) == (2000, 1800, 1568)
    assert image_fit.steps_for(1568, 19, max_edge=2200) == (2200, 2000, 1800, 1568)
    assert image_fit.steps_for(1568, 19, max_edge=1568) == (1568,)
    assert image_fit.steps_for(1568, 19) == (2576, 2200, 2000, 1800, 1568)


def test_text_estimate_runs_on_the_high_side() -> None:
    # The label prompt and scheme: 12,243 characters measured 4,348 tokens (2.82 a token).
    assert token_budget.estimate_text_tokens(12_243) >= 4_348
    assert token_budget.estimate_text_tokens(10_660) >= 3_851
    assert token_budget.estimate_text_tokens(0) == 0


def test_request_estimate_adds_safety_page_labels_text_and_overhead() -> None:
    got = token_budget.estimate_request_tokens(image_tokens=50_000, images=10, text_chars=9_000)
    expected = (
        52_500  # images x 1.05
        + 10 * token_budget.PAGE_LABEL_TOKENS
        + 3_600  # 9,000 characters at 2.5 a token
        + token_budget.REQUEST_OVERHEAD_TOKENS
    )
    assert got == expected


def test_the_estimate_covers_a_measured_20_page_request() -> None:
    # Measured through the gateway: 0580_s25_42, 20 pages at 1555x2200 and the label prompt
    # with its scheme (12,243 characters), 83,305 tokens less the gateway's 2,861-token prefix.
    pages = 20 * image_fit.estimate_tokens(1414, 2000)
    got = token_budget.estimate_request_tokens(image_tokens=pages, images=20, text_chars=12_243)
    measured = 83_305 - 2_861
    assert measured <= got <= measured * 1.10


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
        90_000, images=20, text_chars=token_budget.JOB_TEXT_ALLOWANCE_CHARS
    )


def test_request_budget_is_the_smaller_of_the_configured_budget_and_the_ceiling_share() -> None:
    g = GeminiSettings()
    assert token_budget.request_image_budget(g, images=20, text_chars=10_000) < (
        g.claude_image_token_budget
    )
    small = GeminiSettings(claude_image_token_budget=700)
    assert token_budget.request_image_budget(small, images=2, text_chars=100) == 700


def test_ceiling_defaults_below_the_tier_line_and_cannot_reach_it() -> None:
    assert GeminiSettings().claude_image_max_px == 2000
    assert GeminiSettings().claude_request_token_ceiling == 90_000
    assert GeminiSettings().claude_request_token_ceiling < token_budget.TIER_LINE_TOKENS
    GeminiSettings(claude_request_token_ceiling=99_000)
    with pytest.raises(ValidationError):
        GeminiSettings(claude_request_token_ceiling=100_000)


def test_the_max_edge_cannot_be_set_below_the_floor() -> None:
    GeminiSettings(claude_image_max_px=1568, claude_image_floor_px=1568)
    with pytest.raises(ValidationError):
        GeminiSettings(claude_image_max_px=1400, claude_image_floor_px=1568)


@pytest.mark.parametrize("budget", [95_000, 70_000, 40_000, 5_000])
def test_fit_estimate_matches_the_real_fit(budget: int) -> None:
    pages = [_png(1555, 2200)] * 20
    estimate = image_fit.estimate_fit_tokens(pages, token_budget=budget, floor_px=1568)
    real = image_fit.fit(pages, byte_limit=None, token_budget=budget, floor_px=1568, enhance=False)
    assert estimate.tokens == real.est_tokens
    assert estimate.long_edge == real.long_edge
    assert estimate.page_tokens == real.page_tokens


@pytest.mark.parametrize("budget", [80_000, 70_000, 40_000, 5_000])
def test_fit_estimate_matches_the_real_fit_under_a_max_edge(budget: int) -> None:
    pages = [_png(1555, 2200)] * 20
    estimate = image_fit.estimate_fit_tokens(
        pages, token_budget=budget, floor_px=1568, max_edge=2000
    )
    real = image_fit.fit(
        pages, byte_limit=None, token_budget=budget, floor_px=1568, enhance=False, max_edge=2000
    )
    assert (estimate.tokens, estimate.long_edge) == (real.est_tokens, real.long_edge)
    assert estimate.page_tokens == real.page_tokens


def test_twenty_a4_pages_fit_whole_at_2000_px_under_the_ceiling_budget() -> None:
    # 20 pages at 2000 px are 75k tokens, inside the ~78k a 90k ceiling leaves for pages with the
    # real prompt; the old 2200 px step was 91k formula tokens and would have stepped down.
    pages = [_png(1555, 2200)] * 20
    at_cap = image_fit.estimate_fit_tokens(pages, token_budget=78_000, floor_px=1568, max_edge=2000)
    assert (at_cap.long_edge, at_cap.tokens) == (2000, 20 * 3_771)


def test_fit_estimate_reads_headers_only() -> None:
    pages = [_png(1555, 2200)] * 3
    with patch("lemely.io.llm.image_fit._encode") as encode:
        image_fit.estimate_fit_tokens(pages, token_budget=95_000, floor_px=1568)
    encode.assert_not_called()
