"""One model request, whatever the provider (spec 2026-10-19 §1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

from lemely.io.providers import is_anthropic_model

Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]
CacheSpot = Literal["system", "documents", "images", "prefix"]
#: Claude's server-side code-execution tool version (docs read 2026-10-20: latest).
CODE_EXECUTION_TOOL = "code_execution_20260521"
#: The API's limit on cache breakpoints in one request.
MAX_CACHE_BREAKPOINTS = 4
#: Below this many tokens a cache breakpoint is not placed (5.5 models' minimum).
CACHE_MIN_TOKENS = 512
#: Text-length estimate of tokens.
CHARS_PER_TOKEN = 4
#: Version of the ``Page index {i}:`` text blocks put before each image of a Claude
#: request that carries several (``anthropic_adapter.labelled_pictures``). It joins the
#: Claude cache key for those requests. Why: with bare image blocks Haiku numbered a
#: 19-page script 1..19 in 3 of 22 reads (.superpowers/sdd/binding-investigation.md).
PAGE_LABEL_VERSION = "v1"
#: Version of the page label that also states the image size, ``Page index {i} ({W} x {H}
#: px):``, put before every image (one image too) of a request that asks for pixel boxes
#: (``LLMRequest.box_convention``). Other multi-image Claude requests keep ``v1``.
PAGE_LABEL_SIZED_VERSION = "v2"


@dataclass(frozen=True)
class ImageInput:
    """One page image as encoded bytes."""

    data: bytes
    media_type: Literal["image/png", "image/jpeg"] = "image/png"


@dataclass(frozen=True)
class DocumentInput:
    """One document. ``source_path`` is kept for Gemini's Files API, which uploads a path."""

    data: bytes
    media_type: Literal["application/pdf", "text/plain"] = "application/pdf"
    cache: bool = False
    citations: bool = False
    title: str | None = None
    source_path: Path | None = None

    @classmethod
    def from_path(cls, path: Path, **kwargs: Any) -> DocumentInput:
        """The document at ``path``: its bytes, and the path itself for Gemini."""
        return cls(data=path.read_bytes(), source_path=path, **kwargs)


@dataclass(frozen=True)
class CodeExecution:
    """Ask the provider's own server-side code-execution tool to run code."""


@dataclass(frozen=True)
class CachePlan:
    """Where a Claude request places its prompt-cache breakpoints (spec §4 B1)."""

    breakpoints: tuple[CacheSpot, ...] = ()
    ttl: Literal["5m"] = "5m"

    def __post_init__(self) -> None:
        """Refuse more than the API's four breakpoints, or one spot named twice."""
        if len(self.breakpoints) > MAX_CACHE_BREAKPOINTS:
            raise ValueError(
                f"at most {MAX_CACHE_BREAKPOINTS} cache breakpoints, got {len(self.breakpoints)}"
            )
        if len(set(self.breakpoints)) != len(self.breakpoints):
            raise ValueError(f"cache breakpoints named twice: {self.breakpoints}")


#: The breakpoints every claude- call has placed since lever A1.
LEGACY_CLAUDE_CACHE_PLAN = CachePlan(breakpoints=("system", "prefix"))


def provider_fingerprint(
    model: str,
    *,
    max_output_tokens: int,
    image_token_budget: int,
    image_floor_px: int,
    image_enhance: bool,
    response_schema: type[BaseModel] | None = None,
    image_count: int = 0,
    box_convention: str | None = None,
    image_max_px: int | None = None,
    request_ceiling: int | None = None,
) -> str:
    """The provider part of a reply's cache key: the single source for it.

    Empty for every Gemini model, so no Gemini key moves. A ``claude-`` model adds
    the provider name, the reply cap it is sent with, the page-image fit version and
    the token budget, pixel floor and enhancement that fit uses (each changes the pixels
    sent; ``image_enhance`` selects the fit version), and, when given, the largest long edge
    and the request token ceiling (flow C1: both change the pixels sent). When
    ``response_schema`` takes the prompt-JSON route, ``|pj=<PROMPT_JSON_VERSION>`` is
    appended, since the instruction wording is part of what is sent. A request with more
    than one image is sent with a page-index label before each
    (``|pg_lbl=<PAGE_LABEL_VERSION>``). A request that asks for pixel boxes
    (``box_convention``) is labelled with the image sizes instead, and its
    reply is converted, so it carries ``|pg_lbl=<PAGE_LABEL_SIZED_VERSION>|box=<version>``.
    """
    if not is_anthropic_model(model):
        return ""
    # Read at call time, and imported here, so importing this module stays free of Pillow.
    from lemely.io.llm import image_fit

    fingerprint = (
        f"|provider=anthropic|max_tokens={max_output_tokens}|img_fit={image_fit.img_fit_version(enhance=image_enhance)}"
        f"|img_budget={image_token_budget}|img_floor={image_floor_px}"
    )
    if image_max_px is not None:
        fingerprint += f"|img_max={image_max_px}"
    if request_ceiling is not None:
        fingerprint += f"|ceiling={request_ceiling}"
    if response_schema is not None:
        from lemely.io.providers.claude_schema import PROMPT_JSON_VERSION, prompt_json_for

        if prompt_json_for(response_schema):
            fingerprint += f"|pj={PROMPT_JSON_VERSION}"
    if box_convention is not None:
        fingerprint += f"|pg_lbl={PAGE_LABEL_SIZED_VERSION}|box={box_convention}"
    elif image_count > 1:
        fingerprint += f"|pg_lbl={PAGE_LABEL_VERSION}"
    return fingerprint


@dataclass(frozen=True)
class LLMRequest:
    """Everything one attempt sends; built by ``GeminiClient`` and read by a provider.

    ``effort`` is the provider's own effort value (Claude) or None. ``uploads`` is a
    provider's uploads handle (Gemini ``ImageUploads``, Claude ``ClaudeImageUploads``).
    ``box_convention`` is a Claude-only version string: the request asks for pixel boxes,
    labels each page with its size, and has its reply converted to the 0-1000 convention
    (``lemely.io.llm.box_convention``). ``shared_prefix`` is a Gemini-only ``SharedPrefix``
    for its explicit cache; on Claude the prefix arrives split into ``system`` and
    ``cache_prefix``. ``timeout_seconds`` is the HTTP timeout of each request, or None for
    the SDK default; it is not part of the cache key.
    """

    model: str
    task_tag: str | None
    system: str
    prompt: str
    response_schema: type[BaseModel] | None
    images: tuple[ImageInput, ...] = ()
    documents: tuple[DocumentInput, ...] = ()
    tool: CodeExecution | None = None
    cache_plan: CachePlan = field(default_factory=CachePlan)
    effort: str | None = None
    max_output_tokens: int = 65536
    cache_prefix: str | None = None
    media_resolution: str | None = None
    uploads: Any = None
    shared_prefix: Any = None
    box_convention: str | None = None
    timeout_seconds: float | None = None

    def fingerprint(
        self,
        *,
        image_token_budget: int,
        image_floor_px: int,
        image_enhance: bool,
        image_max_px: int | None = None,
        request_ceiling: int | None = None,
    ) -> str:
        """The provider part of this request's cache key (:func:`provider_fingerprint`)."""
        return provider_fingerprint(
            self.model,
            max_output_tokens=self.max_output_tokens,
            image_token_budget=image_token_budget,
            image_floor_px=image_floor_px,
            image_enhance=image_enhance,
            response_schema=self.response_schema,
            image_count=len(self.images),
            box_convention=self.box_convention,
            image_max_px=image_max_px,
            request_ceiling=request_ceiling,
        )


#: The measured fin4 request: this many output tokens (thinking included), adaptive
#: thinking, this effort. Fixed, not read from settings: a different value is a different
#: candidate (plan, "Fin4 contract and evidence").
SCHEME_MAX_OUTPUT_TOKENS = 16_000
SCHEME_EFFORT: Literal["low"] = "low"
#: The scheme task's one tag. The verifier call is billed on the same line, apart by phase.
SCHEME_TASK_TAG = "mark_scheme"


class SchemePageLike(Protocol):
    """One mark-scheme page as the scheme request reads it.

    ``png`` is None for the text-only (verifier) view of a page. ``Fin4Page``
    (``lemely.io.scheme_parse_input``) meets this.
    """

    @property
    def number(self) -> int: ...

    @property
    def text(self) -> str: ...

    @property
    def png(self) -> bytes | None: ...


def scheme_page_label(number: int, total: int) -> str:
    """The text that heads a page's extracted text in a scheme request."""
    return f"[PDF page {number} of {total}: extracted text]\n"


@dataclass(frozen=True, kw_only=True)
class MarkSchemeRequest:
    """One mark-scheme generation: the system text, the pages, then the user text.

    Content order is, for every page, its labelled extracted text and (with
    ``with_images``) its PNG, then ``user`` as the last block. ``system`` goes out as one
    cached text block, whole as given: the caller owns the prompt and the schema
    instruction. ``phase`` (``full``, ``resend``, ``fixq3``, ``redo``, ``retry``,
    ``verify``) is recorded with the spend. ``GeminiClient.complete_mark_scheme`` sends it.
    """

    system: str
    user: str
    pages: Sequence[SchemePageLike]
    with_images: bool
    phase: str = "full"
    task_tag: Literal["mark_scheme"] = "mark_scheme"
