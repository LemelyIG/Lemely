"""Cover-page and filename metadata extraction."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lemely.core.loose_schemas import (
    MarkSchemeMetadata,
    PaperType,
    SchemeFormat,
    SessionMonth,
    Tier,
)
from lemely.io.det.pearson import read_cover as read_pearson_cover
from lemely.io.det.profiles import get_profile
from lemely.io.metadata import parse_caie_filename_metadata
from lemely.runtime.errors import ParseError

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

_PAPER_CODE_RE = re.compile(r"\b(\d{4})/(\d)(\d)\b")
# Two CAIE cover-page wordings, and the second is 94% of everything the
# parser could not read once the corpus was extended back to 2010.
#
#   2017+   "Maximum Mark: 70"
#   2010-16 "0580/21 Paper 2 (Extended), maximum raw mark 70"
#
# Measured over 1,130 source schemes: 411 of 438 parse failures (93.8%)
# were this pattern, and EVERY affected session is 2010-2016 — CAIE changed
# the cover page at the 2016/17 boundary. The parser raised here, before
# looking at a single question, so the whole decade was unreadable.
#
# `raw` is optional but SPECIFIC: a permissive gap such as \S+ would let
# unrelated cover prose ("the maximum number of candidates per mark is 99")
# supply the number, which is worse than failing.
_MAX_MARK_RE = re.compile(r"[Mm]aximum\s+(?:raw\s+)?[Mm]ark\s*[:\s]+(\d+)")
_YEAR_RE = re.compile(r"\b(20\d{2})\b")

_SESSION_PATTERNS: list[tuple[re.Pattern[str], SessionMonth]] = [
    (re.compile(r"May[/–\-]June|May/Jun", re.IGNORECASE), SessionMonth.MAY_JUNE),
    (re.compile(r"Oct(?:ober)?[/–\-]Nov(?:ember)?", re.IGNORECASE), SessionMonth.OCT_NOV),
    (re.compile(r"Feb(?:ruary)?[/–\-]Mar(?:ch)?", re.IGNORECASE), SessionMonth.FEB_MAR),
    (re.compile(r"Specimen", re.IGNORECASE), SessionMonth.SPECIMEN),
]

# Mark-scheme cover errata verified against the matching question papers.
_MAX_MARK_ERRATA: dict[str, tuple[str, int, int]] = {
    "0610_w20_ms_43": ("0610/43", 40, 80),
    "5070_s22_ms_22": ("5070/22", 40, 75),
}

# Lines on the cover page that are definitely NOT the subject name
_SKIP_LINE_TOKENS = frozenset(
    ["cambridge", "igcse", "o level", "mark scheme", "©", "maximum", "published", "confidential"]
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def read_paper_identity(pdf: Any, pdf_path: Path) -> tuple[str, int] | None:
    """The subject code and paper number a scheme names, or ``None`` when it names none.

    Reads the same two places, in the same order, as :func:`extract_metadata` (the CAIE
    filename, then the cover page's ``0580/22`` code), and nothing else: the requirements the
    parse adds after that (a maximum mark, a variant, a session) do not decide which paper it
    is, so a scheme the parser will hand on to a model is still placed first. The caller
    decides what to do with the answer before any parse; this reads one page of text only.

    A Pearson cover names no paper here, on purpose. The run's refusal check
    (``CatalogueService.marking_refusal``) lets an uncatalogued subject through, and a Pearson
    scheme that got through would reach the model parser, which cannot store a Pearson code: paid
    spend for a subject that is not launched. A cover this returns ``None`` for is stopped for
    free as a paper nothing names (owner decision 98), as it was before Pearson was read at all.
    Name Pearson here only once 4MA1 and 4WM are catalogued, with the refusal wired to them.
    """
    try:
        named = parse_caie_filename_metadata(pdf_path)
    except ValueError:
        pass
    else:
        return named.subject_code, named.paper_number
    cover_text = (pdf.pages[0].extract_text() or "") if pdf.pages else ""
    match = _PAPER_CODE_RE.search(cover_text)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def extract_metadata(
    pdf: Any,
    pdf_path: Path,
    skip_line_tokens: frozenset[str] | None = None,
) -> MarkSchemeMetadata:
    """Build :class:`MarkSchemeMetadata` from the filename (primary) and cover page (fallback)."""
    skip_tokens = skip_line_tokens if skip_line_tokens is not None else _SKIP_LINE_TOKENS
    cover_text = (pdf.pages[0].extract_text() or "") if pdf.pages else ""
    if read_pearson_cover(cover_text) is not None:
        raise ParseError(f"Pearson Edexcel mark scheme, no deterministic parser: {pdf_path.name}")

    # --- Filename (authoritative for coded fields) ---
    subject_code: str | None = None
    paper_number: int | None = None
    paper_variant: int | None = None
    session_month: SessionMonth | None = None
    session_year: int | None = None

    try:
        fm = parse_caie_filename_metadata(pdf_path)
        subject_code = fm.subject_code
        paper_number = fm.paper_number
        paper_variant = fm.paper_variant
        session_month = _parse_session_month(fm.session_month)
        session_year = fm.session_year
    except ValueError:
        pass

    # --- Cover-page fallbacks ---
    if subject_code is None or paper_number is None:
        m = _PAPER_CODE_RE.search(cover_text)
        if m:
            subject_code = subject_code or m.group(1)
            paper_number = paper_number or int(m.group(2))
            paper_variant = paper_variant or int(m.group(3))

    if subject_code is None:
        raise ParseError(f"Cannot determine subject_code for {pdf_path.name}")
    if paper_number is None or paper_variant is None:
        raise ParseError(f"Cannot determine paper_number/paper_variant for {pdf_path.name}")

    # --- Session month ---
    if session_month is None:
        for pattern, month_val in _SESSION_PATTERNS:
            if pattern.search(cover_text):
                session_month = month_val
                break
        else:
            session_month = SessionMonth.MAY_JUNE

    # --- Session year ---
    if session_year is None and session_month != SessionMonth.SPECIMEN:
        m2 = _YEAR_RE.search(cover_text)
        if m2:
            session_year = int(m2.group(1))

    # --- Maximum mark (required) ---
    m3 = _MAX_MARK_RE.search(cover_text)
    printed_maximum = int(m3.group(1)) if m3 else None
    # An erratum applies only to the exact document it was verified against:
    # same file stem, same paper code on the page, same misprinted value.
    erratum = _MAX_MARK_ERRATA.get(pdf_path.stem)
    if erratum is not None and erratum[0] in cover_text and erratum[1] == printed_maximum:
        printed_maximum = erratum[2]
    if printed_maximum is None:
        raise ParseError(f"Cannot extract maximum_mark from cover page of {pdf_path.name}")
    maximum_mark = printed_maximum

    # --- Subject profile (drives name + paper_type) ---
    profile = get_profile(subject_code)
    subject = profile.name or _extract_subject_name_from_cover(
        cover_text, subject_code, skip_tokens
    )
    paper_type = profile.paper_type(paper_number, cover_text)
    scheme_format = SchemeFormat.MCQ if paper_type == PaperType.MCQ else SchemeFormat.POINT_BASED
    tier = _detect_tier(cover_text)
    published = "Published" in cover_text

    return MarkSchemeMetadata(
        subject=subject,
        subject_code=subject_code,
        paper_number=paper_number,
        paper_variant=paper_variant,
        session_month=session_month,
        session_year=session_year if session_month != SessionMonth.SPECIMEN else None,
        paper_type=paper_type,
        tier=tier,
        maximum_mark=maximum_mark,
        scheme_format=scheme_format,
        published=published,
        source_document=pdf_path.name,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_session_month(s: str) -> SessionMonth:
    for pattern, val in _SESSION_PATTERNS:
        if pattern.search(s):
            return val
    return SessionMonth.MAY_JUNE


def _extract_subject_name_from_cover(
    cover_text: str,
    subject_code: str,
    skip_tokens: frozenset[str],
) -> str:
    """Return the subject name line from the cover page, or a code-based fallback.

    Heuristics:
    - Skip blank / very short lines.
    - Skip lines containing known non-subject tokens (publisher, session, etc.).
    - Skip lines containing the subject code itself.
    - Skip lines that start with a digit.
    - Skip lines that look like sentences (contain lowercase letters followed by
      punctuation mid-line), which catches boilerplate like
      "It shows the basis on which Examiners were instructed…".
    """
    _SENTENCE_RE = re.compile(r"[a-z][.,:;?!]")

    for line in cover_text.splitlines():
        line = line.strip()
        if not line or len(line) < 4:
            continue
        lower = line.lower()
        if any(tok in lower for tok in skip_tokens):
            continue
        if subject_code in line:
            continue
        if any(p.search(line) for p, _ in _SESSION_PATTERNS):
            continue
        if line[0].isdigit():
            continue
        # Reject sentences — boilerplate paragraph lines
        if _SENTENCE_RE.search(line):
            continue
        return line
    return f"CAIE Subject {subject_code}"


def _detect_tier(cover_text: str) -> Tier | None:
    lower = cover_text.lower()
    if "core" in lower:
        return Tier.CORE
    if "extended" in lower:
        return Tier.EXTENDED
    return None
