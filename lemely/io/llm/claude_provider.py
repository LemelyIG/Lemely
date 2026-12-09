"""Claude through the Anthropic adapter (spec 2026-10-19 §1).

Imports the Anthropic SDK (through the adapter), so ``GeminiClient`` imports this
module lazily, on the first ``claude-`` call.
"""

from __future__ import annotations

import base64
import dataclasses
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import anthropic

from lemely.io.llm import box_convention, image_fit, token_budget
from lemely.io.llm.errors import TransientCallError
from lemely.io.llm.pricing import CODE_EXECUTION_MIN_BILLED_SECONDS
from lemely.io.llm.provider import ProviderReply, Usage
from lemely.io.providers import ProviderError, ProviderTransientError
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from anthropic.types import DocumentBlockParam

    from lemely.io.llm.image_fit import FittedImages
    from lemely.io.llm.request import DocumentInput, LLMRequest
    from lemely.io.providers.anthropic_adapter import AnthropicAdapter
    from lemely.runtime.config import Settings


def usage_as_gemini_response(usage: Usage) -> SimpleNamespace:
    """A Claude :class:`Usage` in the ``usage_metadata`` shape ``_record_spend`` reads.

    Gemini reports candidate and thought tokens apart; Anthropic's output total
    already includes thinking, so the candidate count is the remainder.
    """
    return SimpleNamespace(
        usage_metadata=SimpleNamespace(
            prompt_token_count=usage.input_tokens,
            candidates_token_count=usage.output_tokens - usage.thinking_tokens,
            thoughts_token_count=usage.thinking_tokens,
            cached_content_token_count=usage.cached_tokens,
            cache_write_5m_tokens=usage.cache_write_5m_tokens,
            cache_write_1h_tokens=usage.cache_write_1h_tokens,
            container_seconds=usage.container_seconds,
        )
    )


#: The API's request limit (PDF support docs, read 2026-10-20).
MAX_REQUEST_BYTES = 32_000_000
#: PDF pages per request: 600 when the context window is 1M tokens (Haiku 5.5, Sonnet 5.5
#: and Opus 5.5 all have 1M; models page, read 2026-10-20), 100 under 1M. The limit
#: assumes 1M-context models: every configured Claude model has one (platform.claude.com
#: models overview, checked 2026-10-19); a model under 1M would need 100.
MAX_PDF_PAGES = 600


def _pdf_pages(data: bytes, number: int) -> int:
    import pypdfium2 as pdfium

    try:
        doc = pdfium.PdfDocument(data)
    except (pdfium.PdfiumError, ValueError, OSError) as exc:
        raise ProviderError(f"document {number} is not a readable PDF: {exc}") from exc
    try:
        return len(doc)
    finally:
        doc.close()


def document_blocks(docs: Sequence[DocumentInput]) -> list[DocumentBlockParam]:
    """``document`` blocks: PDFs as base64, text as plain text; page limit enforced."""
    blocks: list[DocumentBlockParam] = []
    pages = 0
    for number, doc in enumerate(docs, start=1):
        source: dict[str, Any]
        if doc.media_type == "application/pdf":
            pages += _pdf_pages(doc.data, number)
            source = {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.standard_b64encode(doc.data).decode("ascii"),
            }
        else:
            source = {"type": "text", "media_type": "text/plain", "data": doc.data.decode("utf-8")}
        block: dict[str, Any] = {"type": "document", "source": source}
        if doc.cache:
            block["cache_control"] = {"type": "ephemeral"}
        if doc.citations:
            block["citations"] = {"enabled": True}
        if doc.title:
            block["title"] = doc.title
        blocks.append(cast("DocumentBlockParam", block))
    if pages > MAX_PDF_PAGES:
        raise ProviderError(
            f"{pages} PDF pages in one Claude request; the limit is {MAX_PDF_PAGES}"
        )
    return blocks


def _request_bytes(req: LLMRequest, images: Sequence[bytes]) -> int:
    """What the request body carries, near enough: base64 payloads plus the text."""
    docs = sum(
        image_fit.base64_len(len(d.data)) if d.media_type == "application/pdf" else len(d.data)
        for d in req.documents
    )
    pics = sum(image_fit.base64_len(len(i)) for i in images)
    text = sum(len(s.encode()) for s in (req.system, req.prompt, req.cache_prefix or ""))
    return docs + pics + text


#: Preflight with the count endpoint when the pages' estimate is within 10% of the image budget.
PREFLIGHT_SHARE = 0.9
#: Flow C1: ... and when the whole request's estimate (pages and text) reaches this share of
#: ``claude_request_token_ceiling``, where the estimate's error decides which side of it it is on.
CEILING_PREFLIGHT_SHARE = 0.8
#: The estimate is checked against the reply's own usage (``claude_token_check``) for requests of
#: at least this share of the ceiling: whole-script reads, not the crops a marker re-reads.
CHECK_LOG_SHARE = 0.5
#: A refit after a count over the ceiling aims a little under it, as the count covers the text too.
REFIT_MARGIN = 0.97


class ClaudeProvider:
    """One attempt on a ``claude-`` model."""

    def __init__(self, adapter: AnthropicAdapter, settings: Settings) -> None:
        self._adapter = adapter
        self._settings = settings

    def _text_chars(self, req: LLMRequest) -> int:
        return len(req.system) + len(req.prompt) + len(req.cache_prefix or "")

    def _fit(self, req: LLMRequest, *, inline: bool, budget: int | None = None) -> FittedImages:
        """The request's pages fitted to ``budget`` (default: its own, under the ceiling).

        The default is the smaller of ``claude_image_token_budget`` and what the ceiling leaves
        for pages once this request's text is counted (:func:`token_budget.request_image_budget`).
        """
        g = self._settings.gemini
        if inline and req.uploads is not None and budget is None:
            # The job's handle fits the inline fallback once, not once per call.
            inline_fitted: FittedImages = req.uploads.inline_fit()
            return inline_fitted
        if budget is None:
            budget = token_budget.request_image_budget(
                g, images=len(req.images), text_chars=self._text_chars(req)
            )
        return image_fit.fit(
            [image.data for image in req.images],
            byte_limit=image_fit.DEFAULT_BYTE_LIMIT if inline else None,
            token_budget=budget,
            floor_px=g.claude_image_floor_px,
            enhance=g.claude_image_enhance is True,
            max_edge=g.claude_image_max_px,
        )

    def _pages(
        self, req: LLMRequest, log: Any
    ) -> tuple[FittedImages | None, tuple[bytes, ...], tuple[str, ...]]:
        """The fit, and the inline images or the Files API ids to send.

        Uploads first (no inline byte limit); an upload failure falls back to inline
        base64, where the byte limit at the floor is the one refusal.
        """
        if not req.images:
            return None, (), ()
        started = time.monotonic()

        def ready(route: str) -> None:
            log.info(
                "claude_pages_ready",
                seconds=round(time.monotonic() - started, 3),
                pages=len(req.images),
                route=route,
                tag=req.task_tag,
            )

        if req.uploads is not None:
            try:
                fitted, file_ids = req.uploads.ensure()
                ready("files_api")
                return fitted, (), file_ids
            except ExternalServiceError as exc:
                log.warning("claude_files_api_fallback", error=str(exc)[:200], tag=req.task_tag)
        fitted = self._fit(req, inline=True)
        if fitted.over_byte_limit:
            raise ProviderError(
                f"{len(req.images)} pages are {fitted.base64_bytes} bytes base64-encoded at "
                f"the {fitted.long_edge} px floor; one Claude request takes at most "
                f"{image_fit.DEFAULT_BYTE_LIMIT} bytes of inline images"
            )
        ready("inline")
        return fitted, fitted.images, ()

    def count_tokens(
        self,
        req: LLMRequest,
        *,
        images: tuple[bytes, ...] | None = None,
        file_ids: tuple[str, ...] = (),
        documents: Sequence[DocumentBlockParam] = (),
    ) -> int | None:
        """The count endpoint's figure for ``req``, or None if it fails.

        ``images`` and ``file_ids`` are the pages already prepared for sending; left
        out, the request's own images are fitted.
        """
        if images is None:
            images = self._fit(req, inline=True).images if req.images else ()
        # The request labels its pages with their sizes (``complete``); so does its count.
        sizes = (
            tuple(box_convention.image_size(data) for data in images)
            if req.box_convention is not None and images
            else None
        )
        try:
            return self._adapter.count_tokens(
                model=req.model,
                system_prompt=req.system,
                user_prompt=req.prompt,
                cache_prefix=req.cache_prefix,
                images=images,
                image_file_ids=file_ids,
                documents=documents,
                cache_plan=req.cache_plan,
                page_sizes=sizes,
            )
        except ExternalServiceError:
            return None

    def _size_check(
        self,
        req: LLMRequest,
        log: Any,
        fitted: FittedImages,
        images: tuple[bytes, ...],
        file_ids: tuple[str, ...],
        documents: Sequence[DocumentBlockParam],
    ) -> tuple[FittedImages, tuple[bytes, ...], tuple[str, ...], int, int | None]:
        """Size the request against the ceiling: estimate, count where possible, refit once.

        Returns the pages to send (and the Files API ids, emptied when they were dropped), the
        request's estimated total input, and the count endpoint's figure (None when not asked
        or it failed). A request counted over the ceiling is refitted once and sent inline,
        also when its pages were uploaded: the count endpoint refuses file sources, so a Files
        API request is counted from the inline copy of the very pages uploaded, and refitting
        means sending a smaller copy of them inline instead (the upload is simply not used).
        Without a count the estimate decides: a request estimated over the ceiling is refitted
        to this request's own budget. The estimate covers images and text, not documents: no
        request sends both today, and the count endpoint (which does include them) decides
        where it is asked.
        """
        g = self._settings.gemini
        ceiling = g.claude_request_token_ceiling
        text_chars = self._text_chars(req)

        def estimate(f: FittedImages) -> int:
            return token_budget.estimate_request_tokens(
                image_tokens=f.est_tokens,
                images=len(f.images),
                text_chars=text_chars,
            )

        est_total = estimate(fitted)
        counted: int | None = None
        first_count: int | None = None
        near = est_total >= CEILING_PREFLIGHT_SHARE * ceiling
        pages_near = fitted.est_tokens >= PREFLIGHT_SHARE * g.claude_image_token_budget
        extra: dict[str, Any] = {}
        if near or pages_near:
            if file_ids and not near:
                extra["reason"] = "file_sources"
            else:
                if file_ids:
                    extra["reason"] = "file_route_inline_copy"
                counted = self.count_tokens(
                    req,
                    images=fitted.images if file_ids else images,
                    file_ids=(),
                    documents=documents,
                )
        over_count = counted is not None and counted > ceiling
        over_estimate = counted is None and est_total > ceiling
        if over_count or over_estimate:
            if counted is not None:
                first_count = counted
                # Page tokens are what the count says they are (the formula is exact at the max
                # edge), so the pages carry the whole excess over the margin, text included.
                excess = counted - int(ceiling * REFIT_MARGIN)
                aim = max(fitted.est_tokens - excess, 1)
            else:
                aim = token_budget.request_image_budget(
                    g, images=len(req.images), text_chars=text_chars
                )
            refit = self._fit(req, inline=True, budget=aim)
            if refit.est_tokens < fitted.est_tokens and not refit.over_byte_limit:
                fitted, images, file_ids = refit, refit.images, ()
                est_total = estimate(fitted)
                extra["refit"] = True
                if counted is not None:
                    counted = self.count_tokens(
                        req, images=images, file_ids=(), documents=documents
                    )
        if first_count is not None:
            extra["first_count"] = first_count
        if near or pages_near:
            log.info(
                "claude_token_preflight",
                est_tokens=fitted.est_tokens,
                est_total=est_total,
                ceiling=ceiling,
                counted_tokens=counted,
                tag=req.task_tag,
                **extra,
            )
        # The count, when there is one, is the better figure; the estimate decides without it.
        over = (counted > ceiling) if counted is not None else est_total > ceiling
        if fitted.over_token_budget or over:
            (log.error if over else log.warning)(
                "claude_over_tier",
                pages=len(req.images),
                est_tokens=fitted.est_tokens,
                est_total=est_total,
                ceiling=ceiling,
                counted_tokens=counted,
                long_edge=fitted.long_edge,
                tag=req.task_tag,
            )
        return fitted, images, file_ids, est_total, counted

    def _complete_code_execution(self, req: LLMRequest) -> ProviderReply:
        """Claude's code-execution tool; container time billed at the 5-minute minimum."""
        t0 = time.monotonic()
        try:
            reply = self._adapter.complete_code_execution(
                model=req.model,
                prompt=req.prompt,
                thinking=req.effort,
                max_tokens=req.max_output_tokens,
            )
        except ProviderTransientError as exc:
            raise TransientCallError(str(exc), retry_after=exc.retry_after) from exc
        except ExternalServiceError:
            raise
        except (anthropic.AnthropicError, OSError) as exc:
            raise ExternalServiceError(str(exc)) from exc
        latency_ms = int((time.monotonic() - t0) * 1000)
        # Container time is estimated from the request's wall-clock (all legs of a
        # paused turn, one container), floored at the 5-minute minimum. The monthly
        # 1,550 free container hours are ignored on purpose: the estimate stays
        # conservative (never under-billed).
        seconds = (
            max(latency_ms / 1000, float(CODE_EXECUTION_MIN_BILLED_SECONDS))
            if reply.ran_code
            else 0.0
        )
        usage = dataclasses.replace(reply.usage, container_seconds=seconds)
        return ProviderReply(
            text=reply.text,
            usage_response=usage_as_gemini_response(usage),
            stop_reason=reply.stop_reason,
            stop_detail=str(reply.stop_reason),
            latency_ms=latency_ms,
            usage=usage,
        )

    def complete(self, req: LLMRequest, *, log: Any) -> ProviderReply:
        """Send ``req``; 429/529/5xx/connection raise ``TransientCallError``."""
        if req.tool is not None:
            return self._complete_code_execution(req)
        if req.response_schema is None:
            raise ProviderError("a Claude call needs a response schema")
        if any(d.citations for d in req.documents):
            raise ProviderError(
                "citations cannot be combined with a response schema (the API returns 400)"
            )
        documents = document_blocks(req.documents)
        fitted, images, file_ids = self._pages(req, log)
        size = _request_bytes(req, images)
        if size > MAX_REQUEST_BYTES:
            raise ProviderError(
                f"the request is {size} bytes; one Claude request takes at most {MAX_REQUEST_BYTES}"
            )
        est_total: int | None = None
        counted: int | None = None
        if fitted is not None:
            fitted, images, file_ids, est_total, counted = self._size_check(
                req, log, fitted, images, file_ids, documents
            )
        # The sizes of the very images sent (the uploaded bytes on the Files API route, the
        # inline ones otherwise): the labels state them and the reply is converted by them.
        sizes = (
            tuple(box_convention.image_size(data) for data in fitted.images)
            if req.box_convention is not None and fitted is not None
            else None
        )
        t0 = time.monotonic()
        try:
            reply = self._adapter.complete(
                model=req.model,
                system_prompt=req.system,
                user_prompt=req.prompt,
                response_schema=req.response_schema,
                thinking=req.effort,
                cache_prefix=req.cache_prefix,
                images=images,
                image_file_ids=file_ids,
                documents=documents,
                max_tokens=req.max_output_tokens,
                cache_plan=req.cache_plan,
                page_sizes=sizes,
                timeout_seconds=req.timeout_seconds,
            )
        except ProviderTransientError as exc:
            raise TransientCallError(str(exc), retry_after=exc.retry_after) from exc
        except ExternalServiceError:
            # ProviderError and friends already say what failed.
            raise
        except (anthropic.AnthropicError, OSError) as exc:
            # SDK and I/O failures only: a programming error propagates as itself.
            raise ExternalServiceError(str(exc)) from exc
        latency_ms = int((time.monotonic() - t0) * 1000)
        text = reply.text
        if sizes is not None:
            text, found = box_convention.convert_reply(text, sizes)
            log.info(
                "box_convention",
                tag=req.task_tag,
                version=req.box_convention,
                page_sizes=[list(size) for size in sizes],
                **found.log_fields(),
            )
        if est_total is not None:
            actual = reply.usage.input_tokens
            if est_total >= CHECK_LOG_SHARE * self._settings.gemini.claude_request_token_ceiling:
                log.info(
                    "claude_token_check",
                    est_total=est_total,
                    counted_tokens=counted,
                    actual_tokens=actual,
                    est_over_actual=round(est_total / actual, 3) if actual else None,
                    tag=req.task_tag,
                )
            if actual > token_budget.TIER_LINE_TOKENS:
                log.error(
                    "claude_tier_crossed",
                    actual_tokens=actual,
                    est_total=est_total,
                    counted_tokens=counted,
                    tag=req.task_tag,
                )
        return ProviderReply(
            text=text,
            usage_response=usage_as_gemini_response(reply.usage),
            stop_reason=reply.stop_reason,
            stop_detail=str(reply.stop_reason),
            latency_ms=latency_ms,
            usage=reply.usage,
        )
