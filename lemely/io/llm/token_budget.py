"""Request-size arithmetic for Claude's 100k price tier (flow C1). Pure: no I/O, no SDK.

Claude Haiku 5.5 prices every token of a request at 5x once its total input (uncached tokens,
cache reads and cache writes together) passes 100k. A request is therefore sized before it is
sent, against a ceiling kept well under the line (``gemini.claude_request_token_ceiling``).

The estimate is deliberately on the high side:

* pages count ``width * height / 750`` tokens each, plus :data:`IMAGE_ESTIMATE_SAFETY_PERCENT`
  (a written script's reads reported about 5% more than that formula in the 2026-12-06 logs);
* instruction text counts :data:`CHARS_PER_TOKEN` characters a token (a probe through the
  gateway on 2026-12-08 measured about 2.7 for text with numbers and symbols);
* each page carries its ``Page index i (W x H px):`` label, and the request a fixed overhead
  for the message frame and the structured-output instructions.

The count endpoint, when it can be asked, replaces the estimate (``claude_provider``).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lemely.runtime.config import GeminiSettings

#: Haiku 5.5's tier line: above this many total input tokens every rate is 5x.
TIER_LINE_TOKENS = 100_000
CHARS_PER_TOKEN = 3
#: Pages count 10% more than their formula, in whole percent so no float rounds a count up.
IMAGE_ESTIMATE_SAFETY_PERCENT = 110
#: ``Page index 12 (1555 x 2200 px):`` and the text block around it.
PAGE_LABEL_TOKENS = 16
#: The message frame, the structured-output instructions and the schema.
REQUEST_OVERHEAD_TOKENS = 2_000
#: The text the calls of one job (both binder reads, a chunk's map) may add to the pages
#: when the pages are fitted once for all of them (the Files API handle).
JOB_TEXT_ALLOWANCE_TOKENS = 8_000


def estimate_text_tokens(chars: int) -> int:
    """The tokens ``chars`` characters of instruction text come to, on the high side."""
    return math.ceil(max(chars, 0) / CHARS_PER_TOKEN)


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
    return image_budget(
        ceiling, images=images, text_chars=JOB_TEXT_ALLOWANCE_TOKENS * CHARS_PER_TOKEN
    )


def request_image_budget(g: GeminiSettings, *, images: int, text_chars: int) -> int:
    """The page-token budget one request is fitted to: the configured one, or the ceiling's."""
    return min(
        g.claude_image_token_budget,
        image_budget(g.claude_request_token_ceiling, images=images, text_chars=text_chars),
    )
