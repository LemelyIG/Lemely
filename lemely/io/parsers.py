from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lemely.core.loose_schemas import MarkScheme
from lemely.io.gemini import GeminiClient
from lemely.io.llm.request import DocumentInput
from lemely.io.prompts.mark_scheme_parsing import (
    PARSER_SYSTEM_PROMPT,
    PARSER_USER_PROMPT,
    VERSION,
)
from lemely.io.scheme_parse_post import (
    SchemeNormalizationError,
    require_answer_text,
    without_untrusted_fields,
)
from lemely.runtime.errors import ParseError, SchemeStructureRefused

ParserCallable = Callable[[Path], MarkScheme]


def trusted_ai_scheme(scheme: MarkScheme) -> MarkScheme:
    """What an AI parser returned, without the fields no model may write.

    The shared post-step of every AI scheme parser (Gemini here, fin4 through
    ``normalize_scheme``): a ``scoring_rule`` or ``paper_selection`` a model wrote is
    removed, and a scheme that does not stand without them, or has an answer point with
    no text, is a :class:`ParseError`. See ``without_untrusted_fields`` and
    ``require_answer_text``; tests/test_ai_scheme_parser_strip.py lists every scheme
    parser, so a new AI one cannot skip it.
    """
    try:
        return require_answer_text(without_untrusted_fields(scheme))
    except SchemeNormalizationError as exc:
        raise ParseError(
            f"the AI scheme parse was refused ({exc.reason}): it wrote a scoring rule or paper "
            "selection it is not taught to write, or an answer point with no text"
        ) from exc


class GeminiMarkSchemeParser:
    def __init__(self, gemini_client: GeminiClient) -> None:
        self._client = gemini_client

    def __call__(self, pdf_path: Path) -> MarkScheme:
        # A typed PDF: a Claude document block, or (on Gemini) the same Files API
        # upload `file_paths` made, under the same cache key.
        scheme = self._client.generate_structured(
            system_prompt=PARSER_SYSTEM_PROMPT,
            user_prompt=PARSER_USER_PROMPT,
            documents=[DocumentInput.from_path(pdf_path)],
            response_schema=MarkScheme,
            prompt_version=VERSION,
            task_tag="mark_scheme",
        )
        return trusted_ai_scheme(scheme)


class ChainedMarkSchemeParser:
    """Try the deterministic parser first; fall back to the AI parser on ``ParseError``.

    Lets the cheap, fast, offline path handle the majority of papers while
    complex question types (levels-based, indicative content) are transparently
    delegated to the AI parser.

    A :class:`SchemeStructureRefused` is the one ``ParseError`` that is *not*
    delegated: the structure it names (an exclusive route, a nested cap, a section
    rule) cannot be expressed in the AI parser's reply, so its best output is the
    flat pool the refusal prevents. It propagates, and the scheme is read offline.
    """

    def __init__(self, primary: ParserCallable, fallback: ParserCallable) -> None:
        self._primary = primary
        self._fallback = fallback

    def __call__(self, pdf_path: Path) -> MarkScheme:
        try:
            return self._primary(pdf_path)
        except SchemeStructureRefused:
            raise
        except ParseError:
            return self._fallback(pdf_path)
