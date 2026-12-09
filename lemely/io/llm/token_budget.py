"""Request-size arithmetic for Claude's 100k price tier (flow C1). Pure: no I/O, no SDK.

Claude Haiku 5.5 prices every token of a request at 5x once its total input (uncached tokens,
cache reads and cache writes together) passes 100k. A request is therefore sized before it is
sent, against a ceiling kept well under the line (``gemini.claude_request_token_ceiling``).

The estimate is calibrated on measurements through the gateway (2026-12-08) and kept on the high
side:

* a page counts ``width * height / 750`` (``image_fit.estimate_tokens``) at a long edge of at most
  2000 px (``claude_image_max_px``), where it is exact: 3,771 estimated against 3,741 to 3,748
  measured for a 200 DPI A4 scan, 3,056 against 3,067, 2,319 against 2,315; plus
  :data:`IMAGE_ESTIMATE_SAFETY_PERCENT`;
* instruction text counts 2.5 characters a token (measured 2.74 to 2.82 for the
  label and legacy extraction prompts with their schemes);
* each page carries its ``Page index i (W x H px):`` label, and the request a fixed overhead
  for the message frame and the structured-output instructions.

Against the one whole request measured end to end (0580_s25_42, 20 pages, label prompt and scheme)
the estimate is 7% over the 80.4k tokens the API counted.

The count endpoint, when it can be asked, replaces the estimate (``claude_provider``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lemely.runtime.config import GeminiSettings

#: Haiku 5.5's tier line: above this many total input tokens every rate is 5x.
TIER_LINE_TOKENS = 100_000
#: Text characters a token as a ratio, 5 characters to 2 tokens: ``chars * 2 / 5`` (2.5 a token).
CHARS_PER_TOKEN_NUM, CHARS_PER_TOKEN_DEN = 5, 2
#: Pages count 5% more than their calibrated cost, in whole percent so no float rounds a count up
#: (the formula's error at 2000 px and under ran from -0.6% to +4.8%, the latter on small pages).
IMAGE_ESTIMATE_SAFETY_PERCENT = 105
#: ``Page index 12 (1555 x 2200 px):`` and the text block around it.
PAGE_LABEL_TOKENS = 16
#: The message frame, the structured-output instructions and the schema.
REQUEST_OVERHEAD_TOKENS = 2_000
#: The text the calls of one job (both binder reads, a chunk's map) may add to the pages
#: when the pages are fitted once for all of them (the Files API handle): 8,000 tokens.
JOB_TEXT_ALLOWANCE_CHARS = 20_000


def estimate_text_tokens(chars: int) -> int:
    """The tokens ``chars`` characters of instruction text come to, on the high side."""
    return -(-max(chars, 0) * CHARS_PER_TOKEN_DEN // CHARS_PER_TOKEN_NUM)


def estimate_request_tokens(*, image_tokens: int, images: int, text_chars: int) -> int:
    """The total input of a request: ``image_tokens`` of pages and ``text_chars`` of text."""
    return (
        -(-image_tokens * IMAGE_ESTIMATE_SAFETY_PERCENT // 100)
        + images * PAGE_LABEL_TOKENS
        + estimate_text_tokens(text_chars)
        + REQUEST_OVERHEAD_TOKENS
    )


def image_budget(ceiling: int, *, images: int, text_chars: int) -> int:
    """The most page tokens (raw ``w * h / 750``) a request may carry under ``ceiling``.

    The largest ``n`` with ``estimate_request_tokens(image_tokens=n, ...) <= ceiling``, and
    never below 1 (a request whose text alone passes the ceiling still has a floor to fit at).
    """
    room = (
        ceiling
        - REQUEST_OVERHEAD_TOKENS
        - images * PAGE_LABEL_TOKENS
        - estimate_text_tokens(text_chars)
    )
    return max(room * 100 // IMAGE_ESTIMATE_SAFETY_PERCENT, 1)


def job_image_budget(ceiling: int, *, images: int) -> int:
    """:func:`image_budget` for pages fitted once for every call of a job (text: the allowance)."""
    return image_budget(ceiling, images=images, text_chars=JOB_TEXT_ALLOWANCE_CHARS)


def request_image_budget(g: GeminiSettings, *, images: int, text_chars: int) -> int:
    """The page-token budget one request is fitted to: the configured one, or the ceiling's."""
    return min(
        g.claude_image_token_budget,
        image_budget(g.claude_request_token_ceiling, images=images, text_chars=text_chars),
    )
