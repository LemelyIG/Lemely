"""Offline AI read for the leaves the deterministic parser refused for their structure.

The parser (``lemely.io.det.parser.parse_with_refusals``) hands back the rest of a mark scheme and
one :class:`~lemely.io.det.refusals.StructureRefusal` per leaf it would not score. This module
reads each such leaf with a model, checks the reply against the printed text with deterministic
rules, and splices the accepted leaves back into the scheme. It is **offline only**: nothing under
``lemely/`` imports it, it is never part of ``ChainedMarkSchemeParser``, and a source scan
(``tests/test_ai_read_offline_guard.py``) enforces both.

The model writes points and a :class:`~lemely.core.scoring_rules.ScoringRule`; it is never trusted
for either. A reply is rejected, with a reason code that is logged and never shown to a user, at
the first of these checks (the design's V1 to V7, and V8 added by the AI read v4 review):

- V1 the reply is JSON with no extra keys and the reply shape: ``invalid_reply``
- V2 the question id (punctuation and case aside: ``1(b)(iii)`` is ``1b_iii``) and tariff equal
  the refusal's: ``identity``
- V3 the rule and points build a valid ``Question`` of a point-based type: ``rule_invalid``
  or ``type``
- V4 every point's text, and every accept, reject and ignore string, is in the printed cell:
  ``text_not_in_source``; a reject or ignore string is printed in the guidance (after an R / I /
  "not" in the rows when there is no guidance) and is never the words of a credited point
- V5 no fewer points than printed mark markers: ``points_missing``
- V6 the printed phrases (each section, max N, either/OR, "3, 4 and 5" slots) appear as the
  nodes they mean: ``trigger_1`` to ``trigger_4``
- V7 the refusal's reason is met by the shape the rule has: ``reason_shape``
- V8 a table with no marker per row, or with a printed band ("all three correct = 1 mark"), has no
  more points than its tariff and no sum capped below its points: ``reason_shape``

Only V1 failures are retried, once, with the error named; a retry after V2 to V7 would tune the
answer to the checker. A cell is ``accepted`` only when every repeat validates and the repeats'
structure signatures are equal.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    Question,
    QuestionType,
)
from lemely.core.scoring_rules import (
    ScoringBest,
    ScoringCover,
    ScoringNode,
    ScoringPenalty,
    ScoringPoint,
    ScoringRule,
    ScoringSum,
)
from lemely.io.det import reconcile as _reconcile
from lemely.io.llm.request import SCHEME_TASK_TAG, MarkSchemeRequest
from lemely.io.prompts.ai_read import (
    AI_READ_PROMPT_VERSION,
    AI_READ_SYSTEMS,
    ai_read_user_text,
    correction_line,
    prompt_sha256,
)
from lemely.io.providers import ProviderError, ProviderTransientError, is_anthropic_model
from lemely.runtime.config import DetParserSettings
from lemely.runtime.errors import ExternalServiceError, ParseError, RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from lemely.io.det.refusals import StructureRefusal
    from lemely.io.llm.provider import ProviderReply
    from lemely.io.llm.request import SchemePageLike
    from lemely.runtime.config import Settings

__all__ = [
    "ACCEPTED",
    "DISAGREE",
    "REJECTED",
    "AiReadCell",
    "AiReadRejected",
    "AiReadReply",
    "AiReadStopped",
    "Blocked",
    "CellOutcome",
    "CellVerdict",
    "SchemeClient",
    "admin_flags",
    "agree",
    "build_request",
    "call_tag",
    "check_reply",
    "merge_prechecks",
    "outcome_from_reply",
    "parse_reply",
    "read_cell",
    "require_claude_scheme_model",
    "require_loopback_gateway",
    "shape_signature",
    "splice",
    "structure_signature",
    "validate",
]

# ---------------------------------------------------------------------------
# Codes
# ---------------------------------------------------------------------------

ACCEPTED: Final = "accepted"
REJECTED: Final = "rejected"
DISAGREE: Final = "disagree"

INVALID_REPLY: Final = "invalid_reply"
IDENTITY: Final = "identity"
RULE_INVALID: Final = "rule_invalid"
TYPE: Final = "type"
TEXT_NOT_IN_SOURCE: Final = "text_not_in_source"
POINTS_MISSING: Final = "points_missing"
REASON_SHAPE: Final = "reason_shape"
#: One mark total is printed for a table or a block and no row has a mark of its own: the page does
#: not say how it splits, so a read that gives each row a mark invents the split (``ai-read-5``).
BLOCK_MARK: Final = "block_mark"
#: The page prints a band that gives fewer marks for fewer right rows (``ai-read-5``).
GRADED_BAND: Final = "graded_band"
#: A sum holds a capped pool of points ("any one from 1-3") beside a best of routes ("any two from
#: 4 5 OR 6 7 ..."): the pool is also what each route is made of, so the sum counts its marks twice
#: (Opus check of the ``ai-read-5`` holdout, ``0610_w25_ms_43`` 3c_ii).
POOL_BESIDE_ROUTES: Final = "pool_beside_routes"
#: The cell prints a rule that an extra answer cancels a mark ("R each additional letter") and the
#: rule has no penalty or cover node to say it: an extra letter or tick would score where the scheme
#: gives less (Opus recheck of the ``ai-read-5`` holdout, ``0610_w25_ms_43`` 4a_i).
EXTRA_ANSWER_RULE_NO_PENALTY: Final = "extra_answer_rule_no_penalty"
#: The two codes a reply of ``ai-read-5`` may refuse a cell with: ``{"question_id", "refuse"}``.
_REFUSE_CODES: Final = frozenset({BLOCK_MARK, GRADED_BAND})
#: The refusal reason for marks printed once against several rows that carry no marker of their own.
_UNMARKED_ROWS: Final = "unmarked_rows"
#: Outcomes that are not a validation verdict: nothing usable came back from the call.
REFUSED: Final = "refused"
CALL_FAILED: Final = "call_failed"
STOPPED: Final = "stopped"
NO_PAGES: Final = "no_pages"

#: Question types a scoring rule cannot stand on.
_NOT_POINT_BASED: Final = frozenset(
    {
        QuestionType.LIST,
        QuestionType.TICKBOX,
        QuestionType.MCQ,
        QuestionType.LEVELS_BASED,
        QuestionType.INDICATIVE_CONTENT,
    }
)

#: The only keys each rule node may carry; any other key is an invalid reply, not a rule error.
_NODE_KEYS: Final = {
    "point": frozenset({"kind", "point_id"}),
    "sum": frozenset({"kind", "children", "cap"}),
    "best": frozenset({"kind", "children"}),
    "cover": frozenset({"kind", "children", "each", "extra"}),
    "penalty": frozenset({"kind", "base", "extras", "allowed", "per"}),
}
_RULE_KEYS: Final = frozenset({"version", "root"})

#: Most nodes read when looking for stray keys (a model cannot make this walk unbounded).
_MAX_NODES: Final = 5_000
_MAX_ERROR_CHARS: Final = 200

#: ``(stem, cell id, call number)`` of the call in flight, for the spend ledger's lines.
call_tag: contextvars.ContextVar[dict[str, object] | None] = contextvars.ContextVar(
    "ai_read_call_tag", default=None
)


class AiReadRejected(Exception):
    """A reply failed a check. ``code`` is the reason code; ``detail`` is for logs only."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class AiReadRefused(AiReadRejected):
    """The reader refused the cell on purpose (``ai-read-5``): ``code`` says why, not that it erred.

    It is a rejection like any other (nothing is read, the cell goes to a person), but it is not an
    invalid reply, so the corrective retry never follows it.
    """

    def __init__(self, code: str, question_id: str) -> None:
        super().__init__(code, f"the reader refused question {question_id}: {code}")
        self.question_id = question_id


class AiReadStopped(Exception):
    """The run must not make this call (wrong model, no gateway, spend over its limit)."""


class SchemeClient(Protocol):
    """The scheme surface of :class:`~lemely.io.gemini.GeminiClient` the read uses."""

    def complete_mark_scheme(
        self, request: MarkSchemeRequest, *, deadline: float
    ) -> ProviderReply: ...

    def mark_scheme_call_bound_usd(self, request: MarkSchemeRequest) -> float: ...

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float: ...


# ---------------------------------------------------------------------------
# Cells and replies
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AiReadCell:
    """One refused leaf and the pages of the scheme it was read from."""

    stem: str  # "5070_s24_41"
    refusal: StructureRefusal
    pages: tuple[SchemePageLike, ...]


class _ReplyPoint(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    text: str
    marks: int = Field(ge=0, strict=True)
    accept: list[str] = Field(default_factory=list)
    underlined: list[str] = Field(default_factory=list)
    owtte: bool = False


class AiReadReply(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    """The reply shape. ``rule`` stays a plain dict here: V3 turns it into a ``ScoringRule``."""

    model_config = ConfigDict(extra="forbid")

    question_id: str
    marks: int = Field(ge=0, strict=True)
    points: list[_ReplyPoint] = Field(min_length=1)
    rule: dict[str, Any]  # type: ignore[explicit-any]
    #: Text the guidance prints after R / "reject" (``rejected_answers``) and after I / "ignore"
    #: (``ignored_answers``). Both are optional: a reply of the frozen ``ai-read-3`` has neither.
    reject: list[str] = Field(default_factory=list)
    ignore: list[str] = Field(default_factory=list)


def require_claude_scheme_model(settings: Settings) -> str:
    """The scheme model, or stop: the read runs on Claude only, never a ``gemini-`` id."""
    model = settings.gemini.model_for(SCHEME_TASK_TAG)
    if not is_anthropic_model(model):
        raise AiReadStopped(
            f"the AI read runs on Claude only, but the mark-scheme model resolves to {model!r}"
        )
    return model


def require_loopback_gateway(settings: Settings) -> str:
    """The gateway URL, or stop: a local read goes through the loopback gateway only."""
    url = settings.anthropic_base_url or ""
    host = re.sub(r"^https?://", "", url).split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise AiReadStopped("the AI read goes through the loopback gateway only")
    return url


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


def build_request(
    cell: AiReadCell,
    *,
    correction: str | None = None,
    phase: str = "full",
    prompt_version: str = AI_READ_PROMPT_VERSION,
) -> MarkSchemeRequest:
    """The request for one cell; ``correction`` is the V1 retry's added line.

    ``prompt_version`` names the system text (``ai-read-4`` by default; the frozen ``ai-read-3``
    stays available to reproduce a measured request).
    """
    user = ai_read_user_text(cell.refusal, prompt_version)
    if correction:
        user = f"{user}\n{correction}"
    return MarkSchemeRequest(
        system=AI_READ_SYSTEMS[prompt_version],
        user=user,
        pages=cell.pages,
        with_images=True,
        phase=phase,
    )


# ---------------------------------------------------------------------------
# V1: the reply
# ---------------------------------------------------------------------------

_FENCE = re.compile(r"^```(?:json)?[ \t]*\n(?P<body>.*?)\n?```[ \t]*$", re.DOTALL | re.IGNORECASE)


def _short(text: str) -> str:
    one_line = " ".join(text.split())
    return one_line[:_MAX_ERROR_CHARS]


def _rule_nodes(root: object) -> Iterator[dict[str, Any]]:  # type: ignore[explicit-any]
    """Every dict node of a raw rule tree, parents first, bounded (never recursive)."""
    stack: list[object] = [root]
    seen = 0
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        seen += 1
        if seen > _MAX_NODES:
            return
        yield node
        below: list[object] = []
        for key in ("children", "extras"):
            if isinstance(listed := node.get(key), list):
                below.extend(listed)
        below.append(node.get("base"))
        stack.extend(reversed(below))


def _forbid_rule_extras(rule: object) -> None:
    """A key the reply grammar has no place for, anywhere in the rule, is an invalid reply."""
    if not isinstance(rule, dict):
        return
    if extra := set(rule) - _RULE_KEYS:
        raise AiReadRejected(INVALID_REPLY, f"unexpected key in rule: {sorted(extra)}")
    for node in _rule_nodes(rule.get("root")):
        allowed = _NODE_KEYS.get(str(node.get("kind")))
        if allowed is not None and (extra := set(node) - allowed):
            raise AiReadRejected(INVALID_REPLY, f"unexpected key in rule node: {sorted(extra)}")


def _refusal(raw: dict[str, Any]) -> AiReadRejected:  # type: ignore[explicit-any]
    """The rejection a refusal reply stands for, or an ``invalid_reply`` for one of another shape.

    A refusal is exactly ``{"question_id": "<id>", "refuse": "<code>"}`` with a code of
    :data:`_REFUSE_CODES`; any other key beside it, or any other code, is an invalid reply.
    """
    question_id, code = raw.get("question_id"), raw.get("refuse")
    if set(raw) != {"question_id", "refuse"} or not isinstance(question_id, str) or not question_id:
        return AiReadRejected(INVALID_REPLY, "a refusal is exactly question_id and refuse")
    if not isinstance(code, str) or code not in _REFUSE_CODES:
        return AiReadRejected(INVALID_REPLY, f"refuse: {_short(str(code))} is not a refusal code")
    return AiReadRefused(code, question_id)


def parse_reply(text: str) -> AiReadReply:
    """V1: the reply text as an :class:`AiReadReply`, or an ``invalid_reply`` rejection."""
    body = text.strip()
    if (fenced := _FENCE.match(body)) is not None:
        body = fenced["body"].strip()
    try:
        raw = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise AiReadRejected(INVALID_REPLY, f"not JSON: {_short(str(exc))}") from exc
    if not isinstance(raw, dict):
        raise AiReadRejected(INVALID_REPLY, "the reply is not a JSON object")
    if "refuse" in raw:
        raise _refusal(raw)
    _forbid_rule_extras(raw.get("rule"))
    try:
        return AiReadReply.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise AiReadRejected(INVALID_REPLY, _short(f"{where}: {first['msg']}")) from exc


# ---------------------------------------------------------------------------
# V4/V5: the printed text
# ---------------------------------------------------------------------------

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
#: Every dash and the minus sign read as one hyphen (a model may print U+2212 for a printed "-").
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"))
#: "AVP" (any valid point) is printed once per mark it is worth, so it may repeat as a point.
_REPEATABLE_POINT = re.compile(r"avp|any other valid points?")
#: A mark number before the text ("1 idea", "M2 idea"), not the start of a decimal ("4.00").
_LEADING_MARK = re.compile(r"^(?P<label>[mb]\d+|\d+)\b(?![.,]\d)[\s.:)\-]*")


def _fold(text: str) -> str:
    """Casefold, unify dashes, join hyphenated line breaks, drop ``;``, collapse whitespace."""
    folded = unicodedata.normalize("NFKC", text).translate(_QUOTES).translate(_DASHES).casefold()
    folded = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", folded)
    folded = re.sub(r"(?<=\w)-[ \t]+(?=\w)", "", folded)
    return re.sub(r" ?/ ?", "/", " ".join(folded.replace(";", " ").split()))


#: What a cell prints to say an answer may be worded another way (folded text).
_OWTTE_PRINTED = re.compile(
    r"\b(?:owtte|aw|ora)\b|words to (?:that|similar|the same) effect|alternative wording"
    r"|reverse argument"
)

_ID_PUNCTUATION = re.compile(r"[^0-9a-z]")


def _same_id(answered: str, expected: str) -> bool:
    """Question ids are the same leaf when only their punctuation or case differs."""
    return _ID_PUNCTUATION.sub("", answered.casefold()) == _ID_PUNCTUATION.sub(
        "", expected.casefold()
    )


def _fold_point(text: str) -> str:
    """The folded text without a leading mark number: what V5 counts distinct points by."""
    return _LEADING_MARK.sub("", _fold(text)).strip()


def _printed(text: str, source: str, *, after_negation: bool = False) -> bool:
    """V4: the folded text is in the cell, number and all.

    A number at the start of the text is part of the text ("35 °C" is not "25 °C"), so it is
    never dropped before the check. It is only read as a mark label ("1. idea A" for a cell that
    prints "1 idea A", "M2: idea" for "M2 idea") when the cell prints that same label directly
    before the rest of the text. A text that differs from the cell only by the joiners the parser
    puts between table cells, or by the column header it glues into every row, is printed too
    (:func:`_printed_by_tokens`). ``after_negation`` is for a reject or ignore string, see
    :func:`_occurs`; those strings keep the strict check.
    """
    folded = _fold(text)
    if _in_source(folded, source, after_negation=after_negation):
        return True
    lead = _LEADING_MARK.match(folded)
    if lead is not None and (rest := folded[lead.end() :]):
        label = re.escape(lead["label"])
        for printed, tail in ((source, rest), (_squash(source), _squash(rest))):
            pattern = re.compile(rf"(?<![\w.,]){label}[\s.:)\-]*{re.escape(tail)}")
            if any(
                _right_ok(tail[-1], printed, found.end()) for found in pattern.finditer(printed)
            ):
                return True
    return not after_negation and _printed_by_tokens(folded, source)


#: What a reply and a cell are compared by in :func:`_printed_by_tokens`: words, numbers (a minus
#: sign kept) and the symbols that change what a line says, a tick included (a tick the cell does
#: not print is a read of the page image, not of the text). ":" "," "." and brackets are joiners
#: the parser puts between table cells ("neurones.: \u2713"), so they never count.
_TOKEN = re.compile(
    r"(?:(?<![\w.,])[-\u2212])?\d+(?:[.,]\d+)*|[^\W\d_]+"
    r"|[<>=+*^%\u00b0/\u00d7\u00f7\u2264\u2265\u00b1\u2192\u2713\u2714]"
)
#: Words a skipped stretch of the cell may never hold: dropping one changes what the cell credits.
_NEVER_SKIPPED = frozenset(
    [
        "not",
        "no",
        "never",
        "nor",
        "neither",
        "without",
        "only",
        "except",
        "r",
        "i",
        "reject",
        "rejected",
        "ignore",
        "ignored",
        "allow",
        "allowed",
        "accept",
        "accepted",
        "credit",
        "credited",
        "award",
        "con",
        "ecf",
        "owtte",
        "aw",
        "ora",
        "max",
        "any",
        "each",
        "or",
        "and",
        "both",
        "all",
        "more",
        "less",
        "than",
        "least",
        "most",
        "fewer",
        "greater",
        "lower",
        "higher",
        "if",
        "unless",
        "must",
        "should",
        "one",
        "two",
        "three",
        "four",
        "wrong",
        "incorrect",
        "error",
        "errors",
        "mistake",
        "false",
        "partial",
        "partially",
        "half",
        "but",
        "✓",
        "✔",
    ]
)
#: A token that holds a number: a skipped stretch with one is never a header (a value, not a label).
_HAS_DIGIT = re.compile(r"\d")
#: How many cell words may stand between two of the reply's words (a glued column header).
_MAX_SKIPPED_RUN = 12
#: How far back from a match a negation is looked for, in cell words.
_NEGATION_REACH = 6


def _printed_by_tokens(folded: str, source: str) -> bool:
    """V4 for a reply that only differs from the cell by joiners or by glued table header words.

    The parser joins the cells of a table row with ": " and keeps the column header inside the row
    ("uterus: letter in fig. 7.1 a, function ..."). A reply that copies the answer without the
    header ("uterus: A") has every word, in the cell's order. It passes when its words are the
    cell's words in the same order and every stretch of the cell skipped between two of them is
    printed at least twice in the cell (a header repeats down the rows), holds no word of
    :data:`_NEVER_SKIPPED`, holds a word of three letters and holds no number at all (a figure
    reference such as "fig. 7.1" is given up with it: a skipped value would change the answer). A word the cell
    does not print, a word moved, a number or a sign changed, a tick the cell does not print, and a
    match that starts straight after a negation never pass.
    """
    reply = _TOKEN.findall(folded)
    found = [(m.group(), m.start()) for m in _TOKEN.finditer(source)]
    cell = [word for word, _ in found]
    if not reply or len(reply) > len(cell):
        return False
    repeats: dict[tuple[int, int], bool] = {}

    def repeated_header(start: int, end: int) -> bool:
        """The cell words ``start`` to ``end`` are a header: one that repeats and says no rule."""
        if (start, end) not in repeats:
            run = cell[start:end]
            width = len(run)
            repeats[start, end] = (
                not any(word in _NEVER_SKIPPED for word in run)
                and not any(_HAS_DIGIT.search(word) for word in run)
                and any(len(word) >= 3 and word.isalpha() for word in run)
                and sum(1 for k in range(len(cell) - width + 1) if cell[k : k + width] == run) >= 2
            )
        return repeats[start, end]

    failed: set[tuple[int, int]] = set()

    def match_from(i: int, at: int) -> bool:
        """Reply word ``i`` onwards, the next one at cell index ``at`` or later."""
        if i == len(reply):
            return True
        if (i, at) in failed:
            return False
        for k in range(at, min(len(cell), at + _MAX_SKIPPED_RUN)):
            matches = cell[k] == reply[i] and (k == at or repeated_header(at, k))
            if matches and match_from(i + 1, k + 1):
                return True
        failed.add((i, at))
        return False

    def after_negation(index: int) -> bool:
        """A negation stands just before cell word ``index``, in the words or in the raw text."""
        before = " ".join(cell[max(0, index - _NEGATION_REACH) : index])
        raw = source[max(0, found[index][1] - 40) : found[index][1]]
        return _NEGATED.search(before) is not None or _NEGATED.search(raw) is not None

    return any(
        word == reply[0] and not after_negation(start) and match_from(1, start + 1)
        for start, word in enumerate(cell)
    )


def _contained(needle: str, haystack: str) -> bool:
    """``needle`` is plain text inside ``haystack`` (both folded), word stems included."""
    if not needle:
        return False
    return needle in haystack or _squash(needle) in _squash(haystack)


#: A word that turns what follows it into something the cell does NOT accept, straight before a
#: match (a filler such as "the" may sit between): "not oxygen", "reject decreases", "do not
#: credit". A reply that carries the negation itself ("not oxygen") matches from the negation.
_NEGATED = re.compile(
    r"(?:\b(?:not|no|never|without|neither|nor|ignore|reject|except)\b|n't\b)"
    r"(?:\s+(?:accept|allow|award|credit|count|give))?(?:\s+(?:the|a|an|any|that|this))*\s*$"
)
_WORD = re.compile(r"\w")


def _left_ok(first: str, hay: str, start: int) -> bool:
    """No word, decimal or minus sign runs into the start of a match at ``start``."""
    if start == 0 or _WORD.match(first) is None:
        return True
    prev = hay[start - 1]
    if _WORD.match(prev):
        return False
    if first.isdigit():
        before = hay[start - 2] if start >= 2 else ""
        if prev == "." or (prev == "," and before.isdigit()):
            return False  # the end of a longer number
        if prev in "-\u2212" and not (_WORD.match(before) or before in ".,"):
            return False  # a minus sign
    return True


def _right_ok(last: str, hay: str, end: int) -> bool:
    """No word or decimal digit runs on from the end of a match that ends at ``end``."""
    if end >= len(hay) or _WORD.match(last) is None:
        return True
    following = hay[end]
    if _WORD.match(following):
        return False
    return not (last.isdigit() and following in ".," and hay[end + 1 : end + 2].isdigit())


def _occurs(point: str, hay: str, *, after_negation: bool = False) -> bool:
    """``point`` is in ``hay`` as whole words or numbers and not straight after a negation.

    ``after_negation`` lifts the last condition, for text that is printed as what is NOT credited
    (the strings of a reject or ignore list follow "R", "reject", "ignore" or "not" by design).
    """
    if not point:
        return False
    at = hay.find(point)
    while at != -1:
        end = at + len(point)
        if (
            _left_ok(point[0], hay, at)
            and _right_ok(point[-1], hay, end)
            and (after_negation or _NEGATED.search(hay[max(0, at - 40) : at]) is None)
        ):
            return True
        at = hay.find(point, at + 1)
    return False


def _in_source(point: str, source: str, *, after_negation: bool = False) -> bool:
    return _occurs(point, source, after_negation=after_negation) or _occurs(
        _squash(point), _squash(source), after_negation=after_negation
    )


#: What a cell prints in front of text it does not credit (folded text; "R", "I", "reject",
#: "ignore", "not"): the inverse of :data:`_NEGATED`, for the strings of a reject or ignore list.
#: A roman numeral "(i)" is a label, not an I.
_REJECT_MARKER = re.compile(
    r"(?:\b(?:r|reject|rejected|ignore|ignored|not)\b|(?<!\()\bi\b(?!\))|n't\b)"
)
#: How far before a reject or ignore string its R / I / "not" marker may stand.
_MARKER_REACH = 40
#: What a cell prints in front of text it DOES credit: "A", "allow", "accept", "credit", "award",
#: "condone", "CON", "ecf", "give marks". Only an upper-case "A" or "CON" is one (a lower-case "a"
#: is the article), checked before the text is case-folded, and not the "A" of "vitamin A" or "blood
#: group A". A word that follows a negation ("do not credit heat") lists what is NOT credited and
#: ends nothing.
_ALLOW_TOKEN = re.compile(
    r"(?<!\w)(?<![Vv]itamin )(?<![Gg]roup )(?<![Pp]oint )(?<![Tt]ype )(?<![Hh]epatitis )A(?!\w)"
    r"|(?<!\w)(?:CON|Con|FT|ft)(?!\w)"
    r"|(?i:(?<!not )(?<!n't )(?<!\bno )(?<!never )\b"
    r"(?:allow(?:s|ed|able)?|accept(?:s|ed|able)?|credit(?:s|ed)?|award(?:s|ed)?|condone[ds]?"
    r"|ecf|e\.c\.f\.?|ora)(?!\w))"
    r"|(?i:(?<!not )(?<!n't )(?<!\bno )(?<!never )\bgive[sn]?\s+"
    r"(?:(?:the|a|one|1|full)\s+)?marks?(?!\w))"
)
#: What a cell prints AFTER an answer it does credit: "warmth acceptable", "warmth is allowed",
#: "warmth can be credited", "warmth gains credit", "warmth scores", "warmth is fine", "warmth ora",
#: "warmth (A)", "warmth = A", "warmth \u2713", "warmth gets the mark", "warmth earns credit"
#: ("give marks for warmth" puts the credit word before the answer: :data:`_ALLOW_TOKEN`). The
#: credited stretch is cut from the clause back to the last "," or "." or bracket before it and the
#: clause is split there (the stretch is dropped, the text after it is a part of its own), so a
#: marker earlier on the line never reaches either. A negated word ("heat not acceptable") says the
#: answer is NOT credited and cuts nothing.
_POSTFIX_CREDIT = re.compile(
    r"[^,.;(\[{]*?(?:"
    r"\(\s*(?:A|CON)\s*\)|=\s*(?:A|CON)(?!\w)|[\u2713\u2714]"
    r"|(?i:(?<!not )(?<!n't )(?<!\bno )(?<!never )\b(?:(?:is|are|also|can\s+be|may\s+be|be)\s+)*"
    r"(?<!not )(?<!n't )(?:acceptable|allowable|allowed|accepted|credited|creditable|fine|ok|okay"
    r"|(?:gains?|gets?|earns?|receives?)\s+(?:(?:the|a|one|1|full)\s+)?(?:credit|marks?)"
    r"|scores?|ora)(?!\w))"
    r")"
)
_EDGE = re.compile(r"^\W+|\W+$")


def _edge_stripped(folded: str) -> str:
    """Folded text without the non-word characters at its ends ("gas produced." -> "gas produced").

    A string that is all punctuation ("\u2713") is kept as it is.
    """
    return _EDGE.sub("", folded) or folded


def _clauses(line: str) -> list[str]:
    """A printed line cut at every ";" and after every bracket close opened in the clause.

    "R heat ; thermal energy" and "temperature (not heat) / thermal energy" are two clauses each:
    an R / I / not marker never reaches over a ";" or out of the bracket that holds it. A "(", "["
    or "{" opens a bracket and a ")", "]" or "}" closes one; a closer with no opener before it in
    the clause ("1) heat") cuts nothing.
    """
    clauses: list[str] = []
    current: list[str] = []
    depth = 0
    for char in line:
        if char == ";":
            clauses.append("".join(current))
            current, depth = [], 0
            continue
        current.append(char)
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
            clauses.append("".join(current))
            current, depth = [], 0
    clauses.append("".join(current))
    return clauses


def _segments(text: str) -> list[str]:
    """The folded stretches of a cell's text in which an R / I / not marker may reach a string.

    The text is split into its printed lines first, each line again at every ";" and at the bracket
    close that ends a bracket (:func:`_clauses`), and each clause again at every A / allow / accept
    / credit / award / condone / CON / ecf token, so a marker never reaches over a line end, a ";",
    out of its bracket or past the word that starts a credited wording. Hyphenated line breaks are
    joined, as :func:`_fold` joins them.
    """
    raw = unicodedata.normalize("NFKC", text).translate(_QUOTES).translate(_DASHES)
    raw = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", raw)
    return [
        folded
        for line in raw.splitlines()
        for clause in _clauses(line)
        for piece in _POSTFIX_CREDIT.split(clause)
        for part in _ALLOW_TOKEN.split(piece)
        if (folded := _fold(part))
    ]


def _occurs_after_marker(point: str, hay: str) -> bool:
    """``point`` is in ``hay`` as whole words with a reject marker in the 40 characters before.

    A string that starts with the marker itself ("not oxygen") carries it.
    """
    if not point:
        return False
    carries = _REJECT_MARKER.match(point) is not None
    at = hay.find(point)
    while at != -1:
        if (
            _left_ok(point[0], hay, at)
            and _right_ok(point[-1], hay, at + len(point))
            and (carries or _REJECT_MARKER.search(hay[max(0, at - _MARKER_REACH) : at]) is not None)
        ):
            return True
        at = hay.find(point, at + 1)
    return False


#: What may stand beside a marker without being an answer: "do not", "is not", "not the".
_MARKER_FILLER = frozenset(
    {"do", "does", "did", "is", "are", "be", "the", "a", "an", "accept", "allow", "credit", "award"}
)


def _only_a_marker(folded: str) -> bool:
    """The text is a marker word and nothing else ("not", "R", "do not"): no answer is named."""
    return all(word in _MARKER_FILLER for word in _REJECT_MARKER.sub(" ", folded).split())


def _listed(item: str, segments: Sequence[str]) -> bool:
    """``item`` is printed on a line, after an R / I / not on that same line, and no A before it.

    A string that is only a marker word ("not", "R") names no answer and is never listed.
    """
    folded = _edge_stripped(_fold(item))
    if _only_a_marker(folded):
        return False
    return any(
        _occurs_after_marker(folded, segment)
        or _occurs_after_marker(_squash(folded), _squash(segment))
        for segment in segments
    )


#: A hyphen that starts a token before a number is a minus sign, not a joining hyphen.
_MINUS = re.compile(r"(?<![\w.,])-(?=\.?\d)")


def _squash(text: str) -> str:
    """Drop hyphens, read ``/`` as a space (a model may join table rows or alternatives with it).

    A minus sign stays (as U+2212): "-3.2" is not "3.2".
    """
    return " ".join(_MINUS.sub("\u2212", text).replace("-", "").replace("/", " ").split())


_NUMBER_WORDS: Final = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_N: Final = r"(\d+|one|two|three|four|five|six)"
_SLOTS = re.compile(r"\b(\d+(?:\s*,\s*\d+)+)\s*(?:,\s*)?(?:and|&)\s*(\d+)\b(?=\s+[A-Za-z])")


def _number(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token.lower()]


# A band is a mark printed against a number of right answers in a table whose rows carry no marker
# ("all three correct = 1 mark", "4 correct = 2 marks; 2 or 3 correct = 1 mark"). The rule grammar
# has no band node, so the only safe reads are one point worth the tariff (an all-or-nothing band)
# or no read at all (a graded band: see :func:`_graded_band`). A count of one is a single answer,
# not a band; "any two correct ..." is a pick-N list. Each alternative names the group that holds
# the marks it prints (``m1``, ``m2``, ...), so :func:`_band_marks` can say how many.
_BAND_COUNT = r"(?:all|both|[2-9]|\d\d+|two|three|four|five|six|seven|eight|nine|ten)"
_BAND_NUMBER = r"(?:two|three|four|five|six|seven|eight|nine|ten|\d+)"
#: What the count may count: one word ("all 3 rows correct", "all four ticks correct", "both
#: labels needed"). Any word, so a noun nobody listed ("words", "crosses", "names") is not a gap.
_BAND_NOUN = r"(?:\s+[a-z]+)?"
#: "every row correct" is "all rows correct"; a bare "each" is left out, it is a per-item rule.
_BAND_EVERY = r"every(?=\s+[a-z]+\s+(?:is\s+|are\s+)?(?:correct|right)\b)"
_BAND_PHRASE = (
    rf"(?<!\bany )\b(?:{_BAND_COUNT}|{_BAND_EVERY})(?:\s+(?:or|to)\s+\w+|\s*-\s*\d+)?"
    rf"(?:\s+{_BAND_COUNT})?{_BAND_NOUN}(?:\s+(?:are|is))?\s+"
    r"(?:correct|right(?!\s+(?:and|or)\s+left\b))\b"
)
_BAND_MARK = r"(?:\d+|one|two|three|four|five|six)"
#: A mark printed as a number or as "the mark".
_BAND_MARKED = rf"(?:{_BAND_MARK}|the|a)"
_BAND_AWARD = r"(?:scores?|earns?|gets?|gains?|receives?|gives?|awards?|is worth|worth)"
_BAND_ALL = rf"\b(?:all|both)(?:\s+{_BAND_NUMBER})?{_BAND_NOUN}"
#: An arrow or an equals sign, and the same with ":" and a hyphen.
_BAND_ARROW = r"(?:->|→|=>|⇒|=)"
_BAND_SEP = rf"(?:{_BAND_ARROW}|:|-)"
#: "fully correct (table)", "complete table": the whole answer, said without a count.
_BAND_FULL = (
    r"\b(?:(?:fully|completely|entirely)\s+(?:correct|right)(?:\s+(?:table|set|answers?|rows?))?"
    r"|(?:complete|full)(?:\s+and\s+correct)?\s+(?:table|set|answer|response))"
)
_BAND = re.compile(
    # "<count> correct [word] = 1 mark" / "<count> correct 2 marks" / "<count> correct (1)" /
    # "<count> correct scores 2" / "<count> correct -> 1 mark" / "<count> correct for the mark" /
    # "<count> correct, 2 marks" ("each" after the mark is a per-item rule, not a band)
    rf"{_BAND_PHRASE}(?:(?:\s+\w+){{0,2}}?\s*{_BAND_SEP}\s*(?P<m1>\d+)"
    rf"|(?:\s+\w+){{0,2}}?\s*\(?\s*\b(?P<m2>{_BAND_MARKED})\s*marks?\b"
    rf"|(?:\s+\w+){{0,2}}?\s*,\s*(?P<m14>{_BAND_MARKED})\s+marks?\b(?!\s+(?:each|per)\b)"
    rf"|\s*\(\s*(?P<m3>\d+)\s*\)|\s+{_BAND_AWARD}\s+(?P<m4>{_BAND_MARK})\b)"
    # "1 mark for <count> correct" / "award 1 mark if all are correct"
    rf"|(?:(?P<m5>{_BAND_MARK})\s+)?\bmarks?\s+(?:for|if)\s+{_BAND_PHRASE}"
    # "all three needed for the mark" / "both needed (2)" / "all three needed to gain the mark"
    rf"|{_BAND_ALL}\s+(?:are\s+)?(?:needed|required)"
    r"\s+(?:(?:for|to\s+(?:gain|get|score|earn|achieve))\s+(?P<m6>the|a|an|\d+|one)\s+marks?\b"
    r"|\(\s*(?P<m7>\d+)\s*\))"
    # "the mark requires all three" / "2 marks need both"
    rf"|\b(?P<m15>{_BAND_MARKED})\s+marks?\s+(?:requires?|needs?)\s+(?:all|both)\b"
    # "all three for 2 marks", "two for 1 mark", "all four for the mark"
    rf"|(?<!\bany )\b{_BAND_COUNT}(?:\s+{_BAND_NUMBER})?{_BAND_NOUN}\s+for\s+"
    rf"(?P<m8>{_BAND_MARKED})\s+marks?\b(?!\s+each\b)"
    # "both = 2 marks", "all three -> 1"
    rf"|{_BAND_ALL}\s*{_BAND_ARROW}\s*(?P<m9>\d+)\b"
    # "2 marks only if both correct"
    rf"|\b(?P<m10>{_BAND_MARK})\s+marks?\s+only\s+if\s+(?:all|both)(?:\s+{_BAND_NUMBER})?"
    rf"{_BAND_NOUN}(?:\s+(?:are|is))?\s+(?:correct|right)\b"
    # "all must be correct for 1 mark" (a mark must follow: "both must be correct" alone is a note)
    rf"|(?:{_BAND_ALL}|\b(?:each|every)\s+[a-z]+)"
    r"\s+(?:must|need to|needs to|have to|has to)\s+be\s+"
    rf"(?:correct|right)\b(?:\s+for\s+(?P<m11>{_BAND_MARKED})\s+marks?\b"
    rf"|\s*{_BAND_ARROW}\s*(?P<m12>\d+)\b|\s*\(\s*(?P<m13>\d+)\s*\))"
    # "fully correct table (2)" / "complete table = 2" / "complete table, 2 marks"
    rf"|{_BAND_FULL}(?:\s*{_BAND_SEP}\s*(?P<m16>\d+)\b"
    rf"|\s*,?\s*\(?\s*\b(?P<m17>{_BAND_MARKED})\s*marks?\b|\s*\(\s*(?P<m18>\d+)\s*\))"
    # "4/4 = 2 marks", "2/4 or 3/4 = 1 mark": a fraction of the rows against a mark
    rf"|(?<![\d/.])\d/\d(?:\s+(?:or|and|to)\s+\d/\d)?\s*{_BAND_ARROW}\s*(?P<m19>\d+)\s+marks?\b"
)


def _mark_value(token: str) -> int | None:
    word = token.casefold()
    if word.isdigit():
        return int(word)
    if word in ("the", "a", "an"):
        return 1
    return _NUMBER_WORDS.get(word)


def _band_marks(found: re.Match[str]) -> int | None:
    """The marks a printed band awards, or ``None`` when the match prints no number."""
    for token in found.groupdict().values():
        if token is not None:
            return _mark_value(token)
    return None


_MARK_WORDS: Final = {
    **_NUMBER_WORDS,
    "a": 1,
    "the": 1,
    "half": 0.5,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_MARK_NUM = r"\d+(?:[.,]\d+)?"
_MARK_WORD = r"half|one|two|three|four|five|six|seven|eight|nine|ten"
#: A mark count a cell prints (folded text), in any of the forms a scheme prints one: after "=", an
#: arrow, ":", "(" or "[" ("= 1", "(1)", "[1]", "= -1", not a fraction such as "3/4" but "= 1/more
#: errors" is a mark); "= 0 or 1", "= 0/1"; "= one", "= half"; before "mark(s)", "mk" or "m" ("one
#: mark", "the mark", "0.5 marks", "1mk", "(1m)"); "max 1"; "deduct 1", "loses one", "-1 per
#: error"; "scores 1", "worth 1"; "one error 1"; a mark code ("B1"); "1 if two correct", "1 for
#: two correct"; "all four correct 2; two correct 1".
_MARK_COUNT = re.compile(
    rf"(?:=>|\u21d2|->|\u2192|=|:|\(|\[)\s*(?:0\s*(?:/|or|to)\s*(?P<zero>{_MARK_NUM})\b"
    rf"|-?\s*(?P<after>{_MARK_NUM})(?!\s*/\s*\d)\b)"
    rf"|(?:=>|\u21d2|->|\u2192|=)\s*(?P<word>{_MARK_WORD})\b"
    rf"|\b(?P<before>{_MARK_NUM}|{_MARK_WORD}|a|the)(?:\s+marks?\b|\s*mks?\b|(?<=\d)m\b)"
    rf"|\b0\s*(?:/|or|to)\s*(?P<zero_or>{_MARK_NUM})\b"
    rf"|\bmax(?:imum)?\.?\s*(?:of\s+)?(?P<max>{_MARK_NUM}|{_MARK_WORD})\b"
    rf"|\b(?:deduct(?:s|ed|ion)?|lose[sd]?|minus|penalty)\s*(?:of\s+)?"
    rf"(?P<deduct>{_MARK_NUM}|{_MARK_WORD})\b"
    rf"|-\s*(?P<minus>{_MARK_NUM})\s+(?:per|for\s+each|each)\b"
    rf"|\b(?:scores?|earns?|gets?|gains?|receives?|gives?|awards?|worth)\s+(?P<award>{_MARK_NUM})\b"
    rf"|\b(?:errors?|mistakes?|omissions?)\s+(?P<error>{_MARK_NUM})\b"
    rf"|\b[bma](?P<code>1)\b"
    rf"|\b(?P<lead>{_MARK_NUM})\s+(?:if|for)\s+(?:all|both|any|each|every|one|two|three|four|five"
    r"|six|\d)\b"
    rf"|\b(?:correct|right|correctly)\s+(?P<correct>{_MARK_NUM})\b(?!\s*/\s*\d)"
)


def _lower_mark(source: str, tariff: int) -> str | None:
    """The first mark count the folded source prints that is more than 0 and below the tariff.

    A band is read as one point worth the tariff, which scores 0 for a partial answer. A cell that
    prints a lower mark anywhere ("any two = 1 mark", "3/4 = 1", "one error = 1 mark", "(1)")
    gives that mark to a partial answer, whatever words name it. This is deliberately broad: an
    unrelated "(1)" refuses the leaf too, which is the safe side (see ``band_refusals``). A mark of
    0 ("otherwise = 0") is what one point already says, so it refuses nothing.
    """
    for found in _MARK_COUNT.finditer(source):
        token = next(value for value in found.groupdict().values() if value is not None)
        token = token.replace(",", ".")
        value = _MARK_WORDS[token] if token in _MARK_WORDS else float(token)
        if 0 < value < tariff:
            return found.group()
    return None


#: Any number a cell prints, in digits or words, or a mark code ("B1", "C1"), in folded text: not
#: part of a word or a number ("CO2", "H2O", "1.5.2" are no token; "1.5" is one).
_NUMBER_TOKEN = re.compile(
    rf"(?<![\w.])(?:[bmac](?P<code>\d+)|(?P<digit>{_MARK_NUM})|(?P<word>{_MARK_WORD}))(?![\w])"
)


def _lower_number(source: str, tariff: int) -> str | None:
    """The first number the folded source prints that is more than 0 and below the tariff.

    Broader than :func:`_lower_mark` on purpose: that one reads the forms a scheme prints a mark in,
    and a form it cannot read ("- 1", "one for two or three", "otherwise one", "C1", "0, 1 or 2")
    ships a graded band as one all-or-nothing point. A one point read worth the tariff has no use
    for a smaller number anywhere in its cell, so any of them refuses it, a mark or not. A 0 is what
    one point already says, and the tariff itself or a larger number refuses nothing.
    """
    for found in _NUMBER_TOKEN.finditer(source):
        token = next(value for value in found.groupdict().values() if value is not None)
        token = token.replace(",", ".")
        value = _MARK_WORDS[token] if token in _MARK_WORDS else float(token)
        if 0 < value < tariff:
            return found.group()
    return None


#: A reference to a figure, a table or a question ("Fig. 1.1", "table 2"): its number is a label.
_REFERENCE = re.compile(r"\b(?:fig(?:ure)?s?|tables?|questions?)\b\.?\s*\d+(?:\.\d+)*")
#: Words that make a line read as a rule about marks and not as an answer (folded text).
_RULE_WORDS = re.compile(
    r"\b(?:correct|right|wrong|incorrect|errors?|mistakes?|partial(?:ly)?|otherwise|only|each|per"
    r"|all|both|any|either|if|for|or|and|marks?|mks?|credit(?:ed)?|scores?|awards?|deduct\w*"
    r"|lose[sd]?|penalty|max(?:imum)?|first|second|third|fewer|more|single|half)\b"
)
_DECIMAL = re.compile(r"\d[.,]\d")


def _number_source(refusal: StructureRefusal, answer: str) -> str:
    """The folded cell for :func:`_lower_number`, less what is no lower mark (review 483h, S2).

    A number the credited answer is made of ("0.5", "2.5", "1.2 x 10^3") and a figure or table
    reference ("Fig. 1.1") are not marks, yet any number below the tariff refuses one point worth
    the tariff. Only two things are left out, and only for this broad number check (the mark
    forms of :func:`_lower_mark` still read the whole cell): the references, and the one row of
    the answer cell that is the credited point's own text, when that row prints a decimal, says
    nothing about marks (no :data:`_RULE_WORDS`, no leading sign), and no other row has the same
    text. Any doubt keeps the number in, and the leaf refused.
    """
    rows = refusal.text.splitlines()
    same = [i for i, row in enumerate(rows) if (folded := _fold(row)) and folded == answer]
    if len(same) == 1 and _answer_row(answer):
        rows = [row for i, row in enumerate(rows) if i != same[0]]
    text = _fold(f"{chr(10).join(rows)}\n{refusal.guidance or ''}")
    return _REFERENCE.sub(" ", text)


def _answer_row(folded: str) -> bool:
    """A row that is a decimal answer and no rule: the one kind of row whose number is skipped."""
    return (
        _DECIMAL.search(folded) is not None
        and _RULE_WORDS.search(folded) is None
        and not folded.startswith(("-", "+"))
    )


def _graded_band(source: str, tariff: int) -> str | None:
    """Why the printed bands are graded (a lower mark for fewer right answers), or ``None``.

    A band that gives the whole tariff for all the rows is one all-or-nothing point. Two bands
    ("4 correct = 2 marks; 2 or 3 correct = 1 mark"), or a band that prints fewer marks than the
    tariff, give a smaller mark for a partial answer; one point worth the tariff scores nothing
    for it, and the rule grammar has no band node. The same wording printed twice is one band.
    """
    bands: dict[str, int | None] = {}
    for found in _BAND.finditer(source):
        bands.setdefault(" ".join(found.group().split()), _band_marks(found))
    if len(bands) >= 2:
        return f"{len(bands)} bands are printed ({'; '.join(bands)})"
    for text, marks in bands.items():
        if marks is not None and marks < tariff:
            return f"the band '{text}' prints {marks} mark(s) for a tariff of {tariff}"
    if bands and (lower := _lower_mark(source, tariff)) is not None:
        return f"a band is printed beside a lower mark ('{lower}') for a tariff of {tariff}"
    return None


def printed_marker_count(text: str) -> int:
    """The marks the cell prints as markers: ``;`` marks, ``M1``/``B1`` codes, numbered slots.

    The three kinds describe the same marks in different cells, so the largest is taken.
    """
    semicolons = text.count(";")
    codes = len(re.findall(r"\b[MB]\d\b", text))
    slots = sum(len(m[1].split(",")) + 1 for m in _SLOTS.finditer(text))
    return max(semicolons, codes, slots)


# ---------------------------------------------------------------------------
# Rule helpers
# ---------------------------------------------------------------------------


def _below(node: ScoringNode) -> list[ScoringNode]:
    """The nodes directly under a node: its children, or a penalty's base then its extras."""
    if isinstance(node, ScoringPoint):
        return []
    if isinstance(node, ScoringPenalty):
        return [node.base, *node.extras]
    return list(node.children)


def _walk(node: ScoringNode) -> Iterator[ScoringNode]:
    yield node
    for child in _below(node):
        yield from _walk(child)


def _route_paths(rule: ScoringRule) -> dict[str, tuple[int, ...]]:
    """Each point's place among exclusive routes: the child index at every ``best`` above it."""
    paths: dict[str, tuple[int, ...]] = {}

    def visit(node: ScoringNode, path: tuple[int, ...]) -> None:
        if isinstance(node, ScoringPoint):
            paths[node.point_id] = path
        elif isinstance(node, ScoringBest):
            for index, child in enumerate(node.children):
                visit(child, (*path, index))
        else:
            for child in _below(node):
                visit(child, path)

    visit(rule.root, ())
    return paths


def _best_root(rule: ScoringRule) -> ScoringBest | None:
    """The root when it is a ``best``, or the only child of a capless root ``sum``."""
    root = rule.root
    if isinstance(root, ScoringSum) and root.cap is None and len(root.children) == 1:
        root = root.children[0]
    return root if isinstance(root, ScoringBest) else None


def _has_cap(rule: ScoringRule, cap: int) -> bool:
    return any(isinstance(n, ScoringSum) and n.cap == cap for n in _walk(rule.root))


def _sections_capped(rule: ScoringRule, cap: int, point_marks: Mapping[str, int]) -> bool:
    """A printed maximum of ``cap`` marks from each section holds: one sum holds every point.

    Each section is a sum capped at ``cap``, or a sum whose points cannot add up to more than
    ``cap`` (its cap would never bind). A section left uncapped, or points left outside the
    sections, would let a student score more than ``cap`` from one section.
    """
    every = {n.point_id for n in _walk(rule.root) if isinstance(n, ScoringPoint)}
    for node in _walk(rule.root):
        sections = _below(node)
        if not isinstance(node, ScoringSum) or len(sections) < 2:
            continue
        if all(
            isinstance(section, ScoringSum)
            and (section.cap == cap or _attainable(_shape(section, point_marks)) <= cap)
            for section in sections
        ) and every == {n.point_id for n in _walk(node) if isinstance(n, ScoringPoint)}:
            return True
    return False


# ---------------------------------------------------------------------------
# V6/V7: triggers
# ---------------------------------------------------------------------------

_EACH_SECTION = re.compile(rf"(?:{_N}\s+marks?\s+from\s+)?each\s+section", re.IGNORECASE)
_CAP_LEAD = re.compile(r"\bmax(?:imum)?\.?(?:\s+of)?\s*$", re.IGNORECASE)
_ANY_OTHER = re.compile(rf"any\s+other\s+{_N}\b", re.IGNORECASE)
_MAX_N = re.compile(rf"\bmax(?:imum)?\.?(?:\s+of)?\s+{_N}\b", re.IGNORECASE)
_ANY_N = re.compile(rf"\bany\s+{_N}\b", re.IGNORECASE)
_PICK_N_EACH = re.compile(rf"\b1\s+mark\s+each\s+for\s+any\s+{_N}\s+(?:of|from)\b", re.IGNORECASE)
_EITHER_LINE = re.compile(r"^\s*either\b", re.IGNORECASE | re.MULTILINE)
_OR_LINE = re.compile(r"^\s*OR\b", re.MULTILINE)


def _section_phrases(text: str) -> tuple[list[int], list[int]]:
    """``(covers, caps)``: the counts printed with "each section", as coverage and as a cap.

    "One mark from each section" must be met in every section (a cover). "Maximum two marks from
    each section" only limits each section (a capped sum) and asks for no mark from any.
    """
    covers: list[int] = []
    caps: list[int] = []
    for phrase in _EACH_SECTION.finditer(text):
        count = _number(phrase[1]) if phrase[1] else 1
        (caps if _CAP_LEAD.search(text[: phrase.start()]) else covers).append(count)
    return covers, caps


def _stated_caps(text: str) -> set[int]:
    """Every "max N" and "any N" count in the text."""
    return {_number(m[1]) for m in _MAX_N.finditer(text)} | {
        _number(m[1]) for m in _ANY_N.finditer(text)
    }


def _own_caps(text: str, marks: int) -> set[int]:
    """The stated counts this leaf can be capped at.

    The parser can hand a leaf the next part's first rows too ("viscosity" then "Any two from:"
    for the part below): a count above the leaf's own tariff is not a cap on it.
    """
    return {cap for cap in _stated_caps(text) if cap <= marks}


def _trigger_codes(
    text: str, rule: ScoringRule, marks: int, point_marks: Mapping[str, int]
) -> str | None:
    """V6: the first printed phrase whose node the rule lacks, as ``trigger_<n>``."""
    if covers := _section_phrases(text)[0]:
        each = covers[0]
        other = _ANY_OTHER.search(text)
        extra = _number(other[1]) if other else None
        nodes = [n for n in _walk(rule.root) if isinstance(n, ScoringCover)]
        if not any(c.each == each and (extra is None or c.extra == extra) for c in nodes):
            return "trigger_1"
    if any(not _has_cap(rule, cap) for cap in _own_caps(text, marks)):
        return "trigger_2"
    per_section = [cap for cap in _section_phrases(text)[1] if cap <= marks]
    if any(not _sections_capped(rule, cap, point_marks) for cap in per_section):
        return "trigger_2"
    if _EITHER_LINE.search(text) and _OR_LINE.search(text):
        best = _best_root(rule)
        if best is None or not all(isinstance(c, ScoringSum) for c in best.children):
            return "trigger_3"
    for slots in _SLOTS.finditer(text):
        if not _has_cap(rule, len(slots[1].split(",")) + 1):
            return "trigger_4"
    return None


def _has_any_cap(rule: ScoringRule) -> bool:
    return any(isinstance(n, ScoringSum) and n.cap is not None for n in _walk(rule.root))


def _reason_shape_ok(reason: str, rule: ScoringRule, text: str, marks: int) -> bool:
    """V7: the node the refusal's reason names is in the rule."""
    if reason == "section_coverage":
        if any(isinstance(n, ScoringCover) for n in _walk(rule.root)):
            return True
        # "Maximum two marks from each section" is filed here too; it is a cap in each section
        covers, caps = _section_phrases(text)
        return bool(caps) and not covers and _has_any_cap(rule)
    if reason == "planning_routes":
        best = _best_root(rule)
        if best is not None and all(isinstance(c, ScoringSum) for c in best.children):
            return True
        # det also files a multi-mark planning heading ("method ;;;") here; that is a pool with
        # a cap, not routes. Printed routes (an "either" line and an "OR" line) are trigger 3.
        return _has_any_cap(rule)
    if reason == "local_max":
        if _has_any_cap(rule):
            return True
        # a "max N" or "any N" above the leaf's tariff belongs to the part below it
        return bool(_stated_caps(text)) and not _own_caps(text, marks)
    return True


# ---------------------------------------------------------------------------
# V2-V7: validate
# ---------------------------------------------------------------------------


#: A string that states a rule about marks, not an answer the cell does not credit: "each
#: additional tick", "additional ticks", "more than two ticks", "per extra answer", "not in
#: combination with MP3", "only once", "max 2", "max2", "1 mark only".
#: The marker is told not to credit a reject form, so such a string in "reject" would stop an extra
#: tick from ever being awarded and the penalty or combination node that holds the rule from ever
#: applying. The rule is a node of the rule tree; the printed guidance stays on the question.
_RULE_NOUN = (
    r"(?:ticks?|crosse?s?|answers?|responses?|box(?:es)?|lines?|labels?|words?|circles?|names?"
    r"|items?|choices?)"
)
_COUNT_WORD = r"(?:one|two|three|four|five|six|seven|eight|nine|ten)"
_MARK_RULE = re.compile(
    r"\b(?:each|any|every|per)\s+(?:additional|extra)\b|\bin\s+combination\b|\bonly\s+once\b"
    rf"|\b(?:additional|extra|excess|incorrect|wrong|further|surplus)\s+{_RULE_NOUN}\b"
    rf"|\bmore\s+than\s+\w+\s+{_RULE_NOUN}\b|\b{_RULE_NOUN}\s+(?:beyond|over)\s+\w+\b"
    r"|\bin\s+excess\s+of\b|\bmax\.?\s*\d|\bmarks?\s+(?:only|max(?:imum)?)\b"
    r"|\b(?:each|per|every)\s+(?:error|mistake|omission)s?\b|\bup\s+to\s+\w+\s+marks?\b"
    r"|\bonce\s+only\b|\bnot\s+both\b|\bonly\s+the\s+first\b"
    r"|\bfirst\s+(?:\w+\s+)?(?:answers?|responses?)\s+only\b"
    r"|\b(?:contradictory|conflicting)\s+(?:answers?|responses?)\b|\blist\s+of\s+answers\b"
    # review 483g S3'': a count of ticks or answers ("a second tick", "five ticks", "5 or more
    # ticks", "two ticks in one row"), "at most", "at least", "no more than", "any more", and the
    # plural of a heading ("contradictions", "lists", "a list of more than two")
    rf"|\b(?:second|third|fourth|fifth|sixth)\s+{_RULE_NOUN}\b"
    rf"|\b(?:\d+|{_COUNT_WORD})\s+(?:or\s+(?:more|fewer|less)\s+)?{_RULE_NOUN}\b"
    r"|\bat\s+(?:most|least)\b|\bno\s+(?:more|fewer)\s+than\b|\bany\s+more\b"
    r"|\bcontradictions\b|\blists\b|\blist\s+of\s+(?:more|over|at\s+least|up\s+to)\b"
)


def _states_mark_rule(folded: str) -> bool:
    return _MARK_RULE.search(folded) is not None or _MAX_N.search(folded) is not None


def _check_lists(reply: AiReadReply, rows: str, guidance: str) -> None:
    """V4 for the reject and ignore lists: each string is printed text the cell does NOT credit.

    A string is not a creditable answer, which is what the marker would otherwise be told to
    refuse. So (a) it is printed, in the guidance column or in the rows, on a line that carries an
    R, I, "reject", "ignore" or "not" before it (within 40 characters, with no A / allow / accept /
    credit / award, ";" or bracket end between: see :func:`_segments`); a row of the answer cell
    with no such marker is a credited answer, not an R line. And (b) no string equals, or lies
    inside, the text or an ``accept`` string of a point that is worth marks, compared without the
    punctuation at either end. And (c) no string states a rule about marks ("each additional
    tick", "only once", "max 2"): that is a node of the rule, see :data:`_MARK_RULE`.
    """
    credited: list[str] = []
    for point in reply.points:
        if point.marks > 0:
            credited += [_edge_stripped(_fold(point.text)), _edge_stripped(_fold_point(point.text))]
            credited += [_edge_stripped(_fold(item)) for item in point.accept]
    segments = [*_segments(guidance), *_segments(rows)]
    for label, listed in (("reject", reply.reject), ("ignore", reply.ignore)):
        for item in listed:
            if _states_mark_rule(_fold(item)):
                raise AiReadRejected(
                    TEXT_NOT_IN_SOURCE,
                    f"{label}: {_short(item)} states a mark rule, not an answer the cell does "
                    "not credit",
                )
            if not _listed(item, segments):
                raise AiReadRejected(
                    TEXT_NOT_IN_SOURCE,
                    f"{label}: {_short(item)} does not follow an R / I / not on its line",
                )
            folded = _edge_stripped(_fold(item))
            if any(_in_source(folded, text, after_negation=True) for text in credited):
                raise AiReadRejected(
                    TEXT_NOT_IN_SOURCE, f"{label}: {_short(item)} is a credited answer"
                )


def _check_extras(reply: AiReadReply, source: str) -> None:
    """V4 for what a reply carries beside its point texts.

    An ``accept`` string is printed in the cell (or its guidance). An ``underlined`` string is
    printed there too and is part of its own point (a word stem such as "decomposi" counts, so it
    is matched as plain text). ``owtte`` is set only when the cell prints "owtte", "AW" or "ora".
    The reject and ignore lists are checked apart (:func:`_check_lists`).
    """
    for point in reply.points:
        for item in point.accept:
            if not _printed(item, source):
                raise AiReadRejected(TEXT_NOT_IN_SOURCE, f"point {point.id} accept: {_short(item)}")
        text = _fold(point.text)
        for item in point.underlined:
            underlined = _fold(item)
            if not (_contained(underlined, text) and _contained(underlined, source)):
                raise AiReadRejected(
                    TEXT_NOT_IN_SOURCE, f"point {point.id} underlined: {_short(item)}"
                )
        if point.owtte and _OWTTE_PRINTED.search(source) is None:
            raise AiReadRejected(
                TEXT_NOT_IN_SOURCE, f"point {point.id} owtte: the cell prints no owtte, AW or ora"
            )


#: A line that prints only a mark total: "(3)", "[3]", "( 3 )".
_TOTAL_LINE = re.compile(r"^\s*[\(\[]\s*(?P<n>\d+)\s*[\)\]]\s*$")
#: A mark a line prints for itself: "(1)", "[2]", ";", a tick, or a code such as "M1" / "B1" / "A1".
_OWN_MARK = re.compile(r"[\(\[]\s*\d+\s*[\)\]]|;|[✓✔]|\b[MBA]\d\b")


def _unmarked_block(lines: Sequence[str], total_at: int) -> list[str]:
    """The lines straight above the total line at ``total_at`` that print no mark of their own.

    Blank lines are skipped; the walk up stops at a line that carries a mark of its own, at an
    earlier total line, or at the start of the cell.
    """
    block: list[str] = []
    for line in reversed(lines[:total_at]):
        if not line.strip():
            continue
        if _OWN_MARK.search(line) or _TOTAL_LINE.match(line):
            break
        block.append(line)
    block.reverse()
    return block


def _is_pool(node: ScoringNode) -> bool:
    """A sum of points with a cap below their number: "any N from" a list."""
    return (
        isinstance(node, ScoringSum)
        and node.cap is not None
        and len(node.children) >= 2
        and node.cap < len(node.children)
        and all(isinstance(child, ScoringPoint) for child in node.children)
    )


def _is_route_best(node: ScoringNode) -> bool:
    """A best that picks between routes: at least one of its children is more than a point.

    A best over bare points is a "not in combination" rule, not a choice of routes.
    """
    return isinstance(node, ScoringBest) and any(
        not isinstance(child, ScoringPoint) for child in node.children
    )


def pool_beside_routes(
    rule: ScoringRule, point_marks: Mapping[str, int], tariff: int
) -> str | None:
    """Why a sum holds a capped pool beside routes that can fill it alone, or ``None``.

    "any one from 1-3" then "any two from 4 5 OR 6 7 OR ..." for 2 marks is a best of routes whose
    first route holds the pool. A sum of the pool and the best of routes adds the pool's mark to
    the route's marks, so one idea from the pool and one from a route score the whole tariff
    where the scheme gives 1 (``ai-read-5`` on ``0610_w25_ms_43`` 3c_ii: 245 of 4096 answers
    over-credit, none under-credit). That holds when one route alone reaches what the sum can
    give (its cap, or the tariff when it has none): the pool is then no extra mark, it is a way
    into a route. When the routes fall short of it ("method: route A OR route B ; max two from
    the variables" under a cap of 6) the pool is a mark of its own and the sum is right, so it is
    read as before, as are a lone best of routes, a lone pool, a sum of rows, a point beside
    routes and a best of bare points.
    """
    for node in _walk(rule.root):
        if not isinstance(node, ScoringSum):
            continue
        pools = [child for child in node.children if _is_pool(child)]
        routes = [child for child in node.children if _is_route_best(child)]
        if not (pools and routes and isinstance(pools[0], ScoringSum)):
            continue
        limit = min(node.cap, tariff) if node.cap is not None else tariff
        for route in routes:
            reach = _attainable(_shape(route, point_marks))
            if reach >= limit:
                return (
                    f"a sum holds a pool of {len(pools[0].children)} points (cap {pools[0].cap}) "
                    f"beside a best of routes that reaches {reach} of the {limit} mark(s) the "
                    "sum can give: the pool is a way into a route, so two ideas of one route "
                    "would score where the scheme gives less"
                )
    return None


#: An extra-answer rule as a cell prints it (folded text): "R each additional letter", "any extra
#: ticks", "-1 for each extra answer", "additional answers cancel". It names the extra answer; what
#: the rule does to it is read from the rest of the line (see :data:`_EXTRA_IS_FREE`).
_EXTRA_ANSWER_RULE = re.compile(
    # not "any additional points:", the heading of the AVP lines of a plan question
    r"\b(?:each|any|every|per)\s+(?:additional|extra)\b"
    r"(?!\s+(?:valid\s+|marking\s+|correct\s+)?(?:points?|ideas?|marks?|marking)\b)"
    r"|\b(?:additional|extra|surplus|excess)\s+(?:ticks?|crosse?s?|answers?|letters?|responses?"
    r"|box(?:es)?|choices?|items?)\b"
)
#: A line that says an extra answer costs nothing ("I each additional correct answer", "ignore",
#: "not credited", "no penalty"): a cap holds that, no penalty node is needed.
_EXTRA_IS_FREE = re.compile(
    r"^i\b|\b(?:ignore[ds]?|disregard\w*|not\s+(?:credited|penalised|penalized)|no\s+penalty)\b"
)


def _extra_answer_rule(
    refusal: StructureRefusal, reply: AiReadReply, rule: ScoringRule
) -> str | None:
    """Why a printed extra-answer rule is not in the rule, or ``None``.

    "R each additional letter" under "J ; F ;" for 2 marks cancels a mark for every wrong letter
    beyond the two right ones. A flat sum of the two letters drops it: "J ; F, K" would score 2
    where the scheme gives 1. The rule grammar says it with a penalty node (the printed wrong
    answers as extras) and the prompt leaves the node out when the cell prints no wrong answers, so
    the leaf cannot be read at all and is refused. A rule that frees the extra answer ("I each
    additional correct answer"), a phrase that is part of a credited point's own text, and a tree
    that has a penalty or cover node are read as before.
    """
    if any(isinstance(node, (ScoringPenalty, ScoringCover)) for node in _walk(rule.root)):
        return None
    credited = [_fold_point(p.text) for p in reply.points if p.marks > 0]
    for line in f"{refusal.text}\n{refusal.guidance or ''}".splitlines():
        folded = _fold(line)
        found = _EXTRA_ANSWER_RULE.search(folded) if folded else None
        if found is None or _EXTRA_IS_FREE.search(folded):
            continue
        core = _fold_point(line)
        if core and any(core in text for text in credited):
            continue  # a line of a credited answer's own wording, not a rule about marks
        return (
            f"the cell prints an extra-answer rule ('{found.group()}' in '{_short(folded)}') and "
            "the rule has no penalty or cover node: an extra answer would cancel nothing, so a "
            "student's extra letter or tick would score where the scheme gives less"
        )
    return None


def _check_block_mark(refusal: StructureRefusal, reply: AiReadReply) -> None:
    """``ai-read-5``: one printed total for a block is never split or made all-or-nothing.

    A cell that prints a lone "(3)" under two or more lines that have no mark of their own (a
    titration table) gives 3 marks to the block as a whole; the page does not say whether they go
    one per row, one per column or only when every row is right. A reply that holds two or more
    points worth marks inside that block invents the split, and one point worth two or more marks
    that holds the block invents the all-or-nothing read (a student with two rows right would lose
    marks the scheme may give), so the leaf is refused and goes to a person. Rows that print a mark
    of their own (";", "(1)", a tick, "M1") end the block, a total of 1 is a marker, a pick-N list
    ("any two from") with a total is a cap, and a printed band ("all three correct = 3 marks")
    is read by the band checks.
    """
    lines = refusal.text.splitlines()
    for at, line in enumerate(lines):
        total = _TOTAL_LINE.match(line)
        if total is None or int(total["n"]) < 2:
            continue
        block = _unmarked_block(lines, at)
        if len(block) < 2:
            continue
        block_text = _fold(" ".join(block))
        if _ANY_N.search(block_text) or _MAX_N.search(block_text) or _BAND.search(block_text):
            continue
        marked = [
            point
            for point in reply.points
            if point.marks > 0 and (own := _fold(point.text)) and _contained(own, block_text)
        ]
        if len(marked) >= 2 or any(point.marks >= 2 for point in marked):
            raise AiReadRejected(
                BLOCK_MARK,
                f"one total '({total['n']})' is printed under {len(block)} lines that carry no "
                f"mark of their own, and {len(marked)} point(s) inside them carry marks: the "
                "page does not say how the total splits, or that it is all or nothing",
            )


def _check_unmarked_table(
    refusal: StructureRefusal, source: str, reply: AiReadReply, rule: ScoringRule
) -> None:
    """V8: a table with no marker per row, or with a printed band, is not credited per row.

    A printed band ("all three correct = 1 mark") gives its marks for the whole table, so a reply
    holds ONE point worth the tariff (a student with two of three rows right scores nothing).
    The rule grammar cannot say a band, and a per-row read of one over-credits. Marks printed once
    for several rows, with no band (``unmarked_rows``), are read as either one point worth the
    tariff or as one 1-mark point per row, and the second only when the printed row lines are as
    many as the tariff. No sum may be capped below the number of points it holds (a cap that makes
    some rows count once).
    """
    banded = _BAND.search(source) is not None
    tariff = refusal.marks
    if not banded and any(_number(m[1]) == tariff for m in _PICK_N_EACH.finditer(source)):
        return  # "1 mark each for any two of:" is a pick-N list, not a table with no marker per row
    worth = {point.id: point.marks for point in reply.points if point.marks > 0}
    one_point = len(worth) == 1 and next(iter(worth.values())) == tariff
    if banded and (graded := _graded_band(source, tariff)) is not None:
        raise AiReadRejected(
            REASON_SHAPE,
            f"a graded band cannot be read: {graded}. One point worth the tariff scores nothing "
            "for a partial answer that the scheme gives a mark, and the rule has no band node",
        )
    # A band `_BAND` does not recognise ("two marks for all four; one mark for two or three") is
    # read as one all-or-nothing point too (the prompt says so), so a lower mark printed anywhere
    # beside one point worth the tariff refuses the leaf, band found or not. A form of a lower mark
    # `_MARK_COUNT` cannot read ("- 1", "one for", "otherwise one", "C1", "0, 1 or 2") is no way
    # out: any number below the tariff refuses (review 483g, B1'').
    credited = next((_fold(p.text) for p in reply.points if p.marks > 0), "") if one_point else ""
    if (
        one_point
        and tariff >= 2
        and (
            lower := _lower_mark(source, tariff)
            or _lower_number(_number_source(refusal, credited), tariff)
        )
        is not None
    ):
        raise AiReadRejected(
            REASON_SHAPE,
            f"a graded band cannot be read: a lower mark ('{lower}') is printed beside one point "
            f"worth the tariff {tariff}. One point scores nothing for a partial answer that the "
            "scheme gives a mark, and the rule has no band node",
        )
    if refusal.reason != _UNMARKED_ROWS and not banded:
        return
    rows = sum(1 for line in refusal.text.splitlines() if _fold(line))
    per_row = (
        len(worth) == tariff and all(marks == 1 for marks in worth.values()) and rows == tariff
    )
    if len(worth) > tariff:
        raise AiReadRejected(
            REASON_SHAPE,
            f"{len(worth)} points worth marks outnumber the tariff {tariff} of a table "
            f"of {rows} rows with no marker per row or a printed band: keep it one point worth "
            "the tariff",
        )
    if banded and not one_point:
        raise AiReadRejected(
            REASON_SHAPE,
            f"a printed band is one point worth the tariff {tariff}, not {len(worth)} point(s) "
            "worth marks: two right rows would score where the band gives nothing",
        )
    if not banded and not one_point and not per_row:
        raise AiReadRejected(
            REASON_SHAPE,
            f"{len(worth)} point(s) worth marks for {rows} printed rows and a tariff of "
            f"{tariff} with no marker per row: keep it one point worth the tariff, or one 1-mark "
            "point per row when the rows are as many as the tariff",
        )
    positive = set(worth)
    for node in _walk(rule.root):
        if isinstance(node, ScoringSum) and node.cap is not None:
            held = {n.point_id for n in _walk(node) if isinstance(n, ScoringPoint)} & positive
            if node.cap < len(held):
                raise AiReadRejected(
                    REASON_SHAPE,
                    f"a sum capped at {node.cap} holds {len(held)} points of a table with no "
                    "marker per row or a printed band",
                )


def validate(cell: AiReadCell, reply: AiReadReply) -> Question:
    """The reply as a ``Question`` for the refused leaf, or an :class:`AiReadRejected`."""
    refusal = cell.refusal
    if not _same_id(reply.question_id, refusal.question_id) or reply.marks != refusal.marks:
        raise AiReadRejected(
            IDENTITY,
            f"reply is for {reply.question_id!r} ({reply.marks}), "
            f"expected {refusal.question_id!r} ({refusal.marks})",
        )
    if refusal.question_type in _NOT_POINT_BASED:
        raise AiReadRejected(TYPE, f"{refusal.question_type} is not a point-based leaf")
    try:
        rule = ScoringRule.model_validate(reply.rule)
        question = Question(
            id=refusal.question_id,
            parent_id=refusal.parent_id,
            marks=refusal.marks,
            type=refusal.question_type,
            answer_points=[
                AnswerPoint(
                    id=point.id,
                    point=point.text,
                    marks=point.marks,
                    accept=point.accept,
                    owtte=point.owtte,
                    underlined_required=point.underlined,
                )
                for point in reply.points
            ],
            scoring_rule=rule,
            rejected_answers=list(reply.reject),
            ignored_answers=list(reply.ignore),
            notes=refusal.guidance if refusal.guidance and refusal.guidance.strip() else None,
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        raise AiReadRejected(RULE_INVALID, _short(f"{first['loc']}: {first['msg']}")) from exc

    source = _fold(f"{refusal.text}\n{refusal.guidance or ''}")
    folded: dict[str, str] = {}
    for point in reply.points:
        folded[point.id] = _fold_point(point.text)
        if not _printed(point.text, source):
            raise AiReadRejected(TEXT_NOT_IN_SOURCE, f"point {point.id}: {_short(point.text)}")

    _check_extras(reply, source)
    _check_lists(reply, refusal.text, refusal.guidance or "")

    paths = _route_paths(rule)
    capacity: dict[tuple[tuple[int, ...], str], int] = {}
    for point in reply.points:
        if point.marks == 0:
            continue  # worth nothing, it makes up no printed marking point
        text = folded[point.id]
        repeatable = _REPEATABLE_POINT.fullmatch(text) is not None
        key = (paths.get(point.id, ()), point.id if repeatable else text)
        # one AVP point may carry the marks of several printed ";"
        capacity[key] = max(capacity.get(key, 0), max(1, point.marks) if repeatable else 1)
    covered = sum(capacity.values())
    markers = printed_marker_count(refusal.text)
    if markers > covered:
        raise AiReadRejected(
            POINTS_MISSING, f"{markers} printed mark markers, {covered} distinct points"
        )

    point_marks = {point.id: point.marks for point in reply.points}
    if (code := _trigger_codes(refusal.text, rule, refusal.marks, point_marks)) is not None:
        raise AiReadRejected(code, "a printed phrase has no matching node in the rule")
    if not _reason_shape_ok(refusal.reason, rule, refusal.text, refusal.marks):
        raise AiReadRejected(REASON_SHAPE, f"the rule has no node for {refusal.reason}")
    _check_block_mark(refusal, reply)
    if (beside := pool_beside_routes(rule, point_marks, refusal.marks)) is not None:
        raise AiReadRejected(POOL_BESIDE_ROUTES, beside)
    if (unmodelled := _extra_answer_rule(refusal, reply, rule)) is not None:
        raise AiReadRejected(EXTRA_ANSWER_RULE_NO_PENALTY, unmodelled)
    _check_unmarked_table(refusal, source, reply, rule)
    return question


def check_reply(cell: AiReadCell, text: str) -> Question:
    """V1 to V8 on a reply's text (a refusal reply, ``ai-read-5``, is a rejection with its code)."""
    try:
        parsed = parse_reply(text)
    except AiReadRefused as refused:
        asked = cell.refusal.question_id
        if not _same_id(refused.question_id, asked):
            raise AiReadRejected(
                IDENTITY, f"refusal is for {refused.question_id!r}, expected {asked!r}"
            ) from refused
        raise
    return validate(cell, parsed)


# ---------------------------------------------------------------------------
# Signature
# ---------------------------------------------------------------------------

Shape = tuple[Any, ...]  # type: ignore[explicit-any]


def _attainable(shape: Shape) -> int:
    kind = shape[0]
    if kind == "p":
        return int(shape[1])
    if kind == "flat":
        return 0
    if kind == "sum":
        total = sum(_attainable(child) for child in shape[2])
        return min(int(shape[1]), total) if shape[1] is not None else total
    if kind == "best":
        return max(_attainable(child) for child in shape[1])
    if kind == "penalty":
        return _attainable(shape[3])
    scores = [_attainable(child) for child in shape[3]]
    each, extra = int(shape[1]), int(shape[2])
    spare = sum(max(0, score - each) for score in scores)
    return sum(min(score, each) for score in scores) + min(extra, spare)


def _order(shapes: list[Shape]) -> tuple[Shape, ...]:
    return tuple(sorted(shapes, key=lambda shape: json.dumps(shape, separators=(",", ":"))))


def _normalise(shape: Shape) -> Shape:
    """The shape with what carries no meaning removed.

    Ids and order mean nothing; a capless sum inside a capless sum, a capless sum of one, and a
    cap equal to the children's total are the same rule without them.
    """
    kind = shape[0]
    if kind in ("p", "flat"):
        return shape
    if kind == "best":
        return ("best", _order([_normalise(child) for child in shape[1]]))
    if kind == "penalty":
        return ("penalty", shape[1], shape[2], _normalise(shape[3]))
    if kind == "cover":
        return ("cover", shape[1], shape[2], _order([_normalise(c) for c in shape[3]]))
    cap = shape[1]
    children: list[Shape] = []
    for child in (_normalise(c) for c in shape[2]):
        if child[0] == "sum" and child[1] is None:
            children.extend(child[2])  # a capless sum inside a sum adds to it
        else:
            children.append(child)
    if cap is not None and cap >= sum(_attainable(child) for child in children):
        cap = None
    if cap is None and len(children) == 1:
        return children[0]
    return ("sum", cap, _order(children))


def _shape(node: ScoringNode, marks: Mapping[str, int]) -> Shape:
    if isinstance(node, ScoringPoint):
        return ("p", marks[node.point_id])
    if isinstance(node, ScoringPenalty):
        return ("penalty", node.allowed, node.per, _shape(node.base, marks))
    children = [_shape(child, marks) for child in node.children]
    if isinstance(node, ScoringBest):
        return ("best", tuple(children))
    if isinstance(node, ScoringCover):
        return ("cover", node.each, node.extra, tuple(children))
    return ("sum", node.cap, tuple(children))


def _jsonable(shape: Shape) -> list[object]:
    kind = shape[0]
    if kind in ("p", "flat"):
        return list(shape)
    if kind == "sum":
        return ["sum", shape[1], [_jsonable(child) for child in shape[2]]]
    if kind == "best":
        return ["best", [_jsonable(child) for child in shape[1]]]
    if kind == "penalty":
        return ["penalty", shape[1], shape[2], _jsonable(shape[3])]
    return ["cover", shape[1], shape[2], [_jsonable(child) for child in shape[3]]]


def shape_signature(shape: Shape) -> str:
    """Canonical JSON of a normalised structure shape (what a key leaf is compared by too)."""
    return json.dumps(_jsonable(_normalise(shape)), separators=(",", ":"))


def structure_signature(question: Question) -> str:
    """The structure of a leaf: points as their marks, caps, routes and covers, no ids or text."""
    if question.scoring_rule is None:
        return shape_signature(("flat",))
    marks = {point.id: point.marks for point in question.answer_points}
    shape = _normalise(_shape(question.scoring_rule.root, marks))
    if _is_flat(shape, question.marks):
        return shape_signature(("flat",))
    return shape_signature(shape)


def _is_flat(shape: Shape, tariff: int) -> bool:
    """A rule that adds up its points and nothing else scores the same as no rule."""
    if shape[0] == "p":
        return int(shape[1]) == tariff
    return (
        shape[0] == "sum"
        and shape[1] is None
        and all(child[0] == "p" for child in shape[2])
        and _attainable(shape) == tariff
    )


# ---------------------------------------------------------------------------
# Reading one cell
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CellOutcome:
    """One repeat of one cell."""

    stem: str
    question_id: str
    repeat: int
    status: str  # ACCEPTED | REJECTED
    reason: str | None
    detail: str
    signature: str | None
    question: Question | None
    reply_sha256: str | None
    calls: int
    usd: float
    seconds: float
    reply_text: str | None = None  # the last reply as received, kept for diagnosis


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def no_answer(exc: BaseException) -> bool:
    """The call got no answer: a timeout or a dropped connection (a cause with no HTTP status).

    A call that was answered with an error status (a 4xx, a 529, a 5xx) is not this: the provider
    spoke, so retrying it is not a stall's remedy and a 5xx may have been billed.
    """
    if not isinstance(exc, (ProviderError, ProviderTransientError)):
        return False
    cause = exc.__cause__
    return cause is not None and not isinstance(getattr(cause, "status_code", None), int)


def timed_out(exc: BaseException) -> bool:
    """The call ran out its own timeout (the SDK's, httpx's or the socket's), not just lost its line.

    A request that passed its timeout is final, as the adapter treats it
    (:meth:`~lemely.io.providers.anthropic_adapter.AnthropicAdapter._send`): the provider may still
    have run it and billed it, so trying again would double the bound the caller asked for.
    """
    import anthropic
    import httpx

    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if isinstance(link, (TimeoutError, anthropic.APITimeoutError, httpx.TimeoutException)):
            return True
        link = link.__cause__ or link.__context__
    return False


def dropped_connection(exc: BaseException) -> bool:
    """No answer, and not a timeout: the line broke before the provider said anything."""
    return no_answer(exc) and not timed_out(exc)


def _complete(
    client: SchemeClient,
    request: MarkSchemeRequest,
    *,
    deadline_seconds: float,
    clock: Callable[[], float],
) -> ProviderReply:
    """One call; a dropped connection is tried once more (a broken line, not a verdict).

    Only a dropped connection is repeated: never a timeout (the request may have run and billed,
    and the adapter treats a passed timeout as final), never one the provider answered with an
    error status. A second failure, and any run or spend stop, is raised as it is.
    """
    try:
        return client.complete_mark_scheme(request, deadline=clock() + deadline_seconds)
    except (RunStopError, AiReadStopped):
        raise
    except (ProviderError, ProviderTransientError, ExternalServiceError, OSError) as exc:
        if not dropped_connection(exc):
            raise
    return client.complete_mark_scheme(request, deadline=clock() + deadline_seconds)


def read_cell(
    client: SchemeClient,
    cell: AiReadCell,
    *,
    repeat: int = 1,
    deadline_seconds: float = 120.0,
    clock: Callable[[], float] = time.monotonic,
) -> CellOutcome:
    """Read one cell: at most two answered calls, the second only after an invalid reply (V1).

    A call whose connection dropped is tried once more before the cell is ``call_failed``; a
    timeout is not. A spend or run stop (:class:`~lemely.runtime.errors.RunStopError`,
    :class:`AiReadStopped`) is raised to the caller; a transport failure is an outcome.
    """
    started = clock()
    refusal = cell.refusal
    usd = 0.0
    calls = 0
    last_sha: str | None = None
    last_text: str | None = None
    correction: str | None = None
    code, detail = CALL_FAILED, ""
    for attempt in (1, 2):
        request = build_request(
            cell, correction=correction, phase="full" if attempt == 1 else "retry"
        )
        token = call_tag.set({"stem": cell.stem, "cell": refusal.question_id, "call": attempt})
        try:
            reply = _complete(client, request, deadline_seconds=deadline_seconds, clock=clock)
        except (RunStopError, AiReadStopped):
            raise
        except (ProviderError, ProviderTransientError, ExternalServiceError, OSError) as exc:
            code, detail = CALL_FAILED, _short(f"{type(exc).__name__}: {exc}")
            break
        finally:
            call_tag.reset(token)
        calls += 1
        usd += client.mark_scheme_reply_usd(reply)
        last_sha = _sha(reply.text)
        last_text = reply.text
        if reply.stop_reason == "refusal":
            code, detail = REFUSED, "the model refused"
            break
        try:
            question = check_reply(cell, reply.text)
        except AiReadRejected as exc:
            code, detail = exc.code, exc.detail
            if exc.code == INVALID_REPLY and attempt == 1:
                correction = correction_line(exc.detail)
                continue
            break
        return CellOutcome(
            stem=cell.stem,
            question_id=refusal.question_id,
            repeat=repeat,
            status=ACCEPTED,
            reason=None,
            detail="",
            signature=structure_signature(question),
            question=question,
            reply_sha256=last_sha,
            calls=calls,
            usd=usd,
            seconds=clock() - started,
            reply_text=last_text,
        )
    return CellOutcome(
        stem=cell.stem,
        question_id=refusal.question_id,
        repeat=repeat,
        status=REJECTED,
        reason=code,
        detail=detail,
        signature=None,
        question=None,
        reply_sha256=last_sha,
        calls=calls,
        usd=usd,
        seconds=clock() - started,
        reply_text=last_text,
    )


def outcome_from_reply(
    cell: AiReadCell,
    text: str,
    *,
    repeat: int = 1,
    calls: int = 0,
    usd: float = 0.0,
    seconds: float = 0.0,
) -> CellOutcome:
    """The outcome of a reply that was already received: V1 to V7 on its text, no call.

    A run that resumes and a replay of a finished run read their saved replies through this, so a
    reply is always judged by the checks of the code that reads it now. ``calls``, ``usd`` and
    ``seconds`` are what the original read cost (zero for a reply that was never paid for here).
    """
    refusal = cell.refusal
    try:
        question = check_reply(cell, text)
    except AiReadRejected as exc:
        return CellOutcome(
            stem=cell.stem,
            question_id=refusal.question_id,
            repeat=repeat,
            status=REJECTED,
            reason=exc.code,
            detail=exc.detail,
            signature=None,
            question=None,
            reply_sha256=_sha(text),
            calls=calls,
            usd=usd,
            seconds=seconds,
            reply_text=text,
        )
    return CellOutcome(
        stem=cell.stem,
        question_id=refusal.question_id,
        repeat=repeat,
        status=ACCEPTED,
        reason=None,
        detail="",
        signature=structure_signature(question),
        question=question,
        reply_sha256=_sha(text),
        calls=calls,
        usd=usd,
        seconds=seconds,
        reply_text=text,
    )


# ---------------------------------------------------------------------------
# Repeat agreement
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CellVerdict:
    """What a cell came to over its repeats."""

    stem: str
    question_id: str
    refusal_reason: str
    status: str  # ACCEPTED | REJECTED | DISAGREE
    reason: str | None
    question: Question | None
    signature: str | None
    reply_sha256: str | None
    outcomes: tuple[CellOutcome, ...]

    @property
    def usd(self) -> float:
        return sum(o.usd for o in self.outcomes)

    @property
    def calls(self) -> int:
        return sum(o.calls for o in self.outcomes)


def _in_every_repeat(lists: Sequence[Sequence[str]]) -> list[str]:
    """The strings of the first list that every other list has too (folded, edge punctuation off).

    The first list's wording and order are kept; a string one repeat left out is dropped.
    """
    keys = [{_edge_stripped(_fold(item)) for item in other} for other in lists[1:]]
    common: list[str] = []
    seen: set[str] = set()
    for item in lists[0]:
        key = _edge_stripped(_fold(item))
        if key not in seen and all(key in other for other in keys):
            common.append(item)
            seen.add(key)
    return common


def agree(cell: AiReadCell, outcomes: Sequence[CellOutcome]) -> CellVerdict:
    """``accepted`` only if every repeat validated with the same structure signature.

    All repeats rejected is ``rejected`` (the first reason); a mix of accepted and rejected, or
    accepted with different signatures, is ``disagree``. The reject and ignore lists are not part
    of the signature, so repeats may differ on them: an accepted leaf ships the strings that every
    repeat listed (a string one read added and the other did not is a single read's guess).
    """
    first = outcomes[0]
    accepted = [o for o in outcomes if o.status == ACCEPTED]
    if not accepted:
        status, reason = REJECTED, first.reason
    elif len(accepted) < len(outcomes):
        status, reason = DISAGREE, "repeat_rejected"
    elif len({o.signature for o in outcomes}) > 1:
        status, reason = DISAGREE, "signatures_differ"
    else:
        status, reason = ACCEPTED, None
    question = None
    if status == ACCEPTED and first.question is not None:
        questions = [o.question for o in outcomes if o.question is not None]
        question = first.question.model_copy(
            update={
                "rejected_answers": _in_every_repeat([q.rejected_answers for q in questions]),
                "ignored_answers": _in_every_repeat([q.ignored_answers for q in questions]),
            }
        )
    return CellVerdict(
        stem=cell.stem,
        question_id=cell.refusal.question_id,
        refusal_reason=cell.refusal.reason,
        status=status,
        reason=reason,
        question=question,
        signature=first.signature if status == ACCEPTED else None,
        reply_sha256=first.reply_sha256,
        outcomes=tuple(outcomes),
    )


# ---------------------------------------------------------------------------
# Splice
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Blocked:
    """A scheme that cannot be completed: no draft scheme is written for it."""

    stem: str
    reason: str
    cells: tuple[dict[str, object], ...]


_ROMAN: Final = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
}


def _id_key(question_id: str) -> tuple[tuple[int, str], ...]:
    """Source order of a leaf id: ``2``, ``2a``, ``2c_i``, ``2c_ii``, ``10``."""
    key: list[tuple[int, str]] = []
    for index, part in enumerate(question_id.split("_")):
        digits = re.match(r"\d+", part)
        if digits:
            key.append((int(digits[0]), ""))
            part = part[digits.end() :]
        if part:
            roman = _ROMAN.get(part) if index else None
            key.append((roman, "") if roman is not None else (0, part))
    return tuple(key)


def _find(questions: list[Question], question_id: str) -> Question | None:
    for question in questions:
        if question.id == question_id:
            return question
        if (found := _find(question.parts, question_id)) is not None:
            return found
    return None


def _insert(siblings: list[Question], leaf: Question) -> None:
    here = _id_key(leaf.id)
    for index, sibling in enumerate(siblings):
        if _id_key(sibling.id) > here:
            siblings.insert(index, leaf)
            return
    siblings.append(leaf)


def splice(
    stem: str,
    metadata: MarkSchemeMetadata,
    questions: Sequence[Question],
    refusals: Sequence[StructureRefusal],
    verdicts: Mapping[str, CellVerdict],
) -> MarkScheme | Blocked:
    """The parsed tree with every refused leaf put back, or :class:`Blocked`.

    Only when every refusal is ``accepted``. The paper-total reconcile det left out runs here,
    on the whole scheme, with det's strict settings, and the scheme is validated as a whole.
    """
    unread: list[dict[str, object]] = []
    for refusal in refusals:
        verdict = verdicts.get(refusal.question_id)
        if verdict is None or verdict.status != ACCEPTED or verdict.question is None:
            unread.append(
                {
                    "question_id": refusal.question_id,
                    "status": verdict.status if verdict else "not_read",
                    "reason": verdict.reason if verdict else None,
                }
            )
    if unread:
        return Blocked(stem, "cell_not_accepted", tuple(unread))
    tree = [question.model_copy(deep=True) for question in questions]
    for refusal in refusals:
        leaf = verdicts[refusal.question_id].question
        assert leaf is not None  # accepted verdicts carry their question  # noqa: S101
        parent = _find(tree, refusal.parent_id) if refusal.parent_id else None
        if refusal.parent_id and parent is None:
            return Blocked(
                stem,
                "parent_missing",
                ({"question_id": refusal.question_id, "parent_id": refusal.parent_id},),
            )
        _insert(parent.parts if parent else tree, leaf.model_copy(deep=True))
    cfg = DetParserSettings()
    try:
        _reconcile.check(
            tree,
            metadata,
            escalate_on_mark_mismatch=cfg.escalate_on_mark_mismatch,
            mark_reconcile_tolerance=cfg.mark_reconcile_tolerance,
            escalate_on_defaulted_marks=cfg.escalate_on_defaulted_marks,
            escalate_on_duplicate_leaf_ids=cfg.escalate_on_duplicate_leaf_ids,
            escalate_on_primary_sum_breach=cfg.escalate_on_primary_sum_breach,
            source=stem,
        )
        scheme = MarkScheme(metadata=metadata, questions=tree)
    except (ParseError, ValidationError) as exc:
        return Blocked(stem, "reconcile_failed", ({"detail": _short(str(exc))},))
    if blanks := scheme.blank_answer_point_ids():
        return Blocked(stem, "blank_answer_point", ({"points": blanks},))
    return scheme


# ---------------------------------------------------------------------------
# The admin flag (owner decision 124)
# ---------------------------------------------------------------------------

PRECHECK_PENDING: Final = "pending"
PRECHECK_VERDICTS: Final = frozenset({"ok", "wrong", "unsure"})


def admin_flags(
    stem: str, verdicts: Sequence[CellVerdict], *, prompt_version: str = AI_READ_PROMPT_VERSION
) -> dict[str, object]:
    """The per-cell flags an admin draft shows beside each AI-read question.

    One row per refused leaf. ``precheck`` is the Opus check (``pending`` until one is merged);
    an admin publishing the scheme is the human check, so no field asks for another. The admin
    draft reads this file, ``<stem>.ai_read.json``, by ``question_id``.
    """
    return {
        "version": 1,
        "stem": stem,
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256(prompt_version),
        "cells": [
            {
                "question_id": v.question_id,
                "ai_read": True,
                "status": v.status,
                "reason": v.reason,
                "refusal_reason": v.refusal_reason,
                "precheck": PRECHECK_PENDING,
                "needs_review": True,
                "reply_sha256": v.reply_sha256,
            }
            for v in verdicts
        ],
    }


def merge_prechecks(  # type: ignore[explicit-any]
    flags: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The flags with each cell's Opus verdict attached.

    A row counts only when its ``reply_sha256`` is the cell's: a verdict on another reply says
    nothing about this one. A cell with no matching row stays ``pending``; any verdict other
    than ``ok`` leaves ``needs_review`` set.
    """
    merged: dict[str, Any] = json.loads(json.dumps(flags))  # type: ignore[explicit-any]
    by_cell = {(str(r.get("question_id")), str(r.get("reply_sha256"))): r for r in rows}
    for cell in merged["cells"]:
        row = by_cell.get((cell["question_id"], str(cell["reply_sha256"])))
        verdict = str(row.get("verdict", "")) if row else ""
        verdict = verdict.split("(", 1)[0]
        if verdict in PRECHECK_VERDICTS and cell["status"] == ACCEPTED:
            cell["precheck"] = verdict
            cell["needs_review"] = verdict != "ok"
    return merged
