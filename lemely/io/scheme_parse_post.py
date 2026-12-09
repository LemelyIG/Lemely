"""Post-processing of a fin4 mark-scheme candidate, and the flag-only total check.

The fin4 parser (``lemely.io.fin4_scheme_parser``) runs :func:`normalize_scheme` on every full typed
candidate and on every candidate reassembled from a targeted retry, before it computes the leaf
total, picks a retry candidate, runs the verifier or writes the cache. Order, as measured in the
haiku-iter experiment (``scripts/canon.py``) but hardened as the plan asks:

0. :func:`without_untrusted_fields` removes the fields no model may write (a question's
   ``scoring_rule`` and ``discounted`` flag, an answer point's ``exclusive`` flag, and the
   scheme's ``paper_selection``), and
   :func:`require_answer_text` refuses
   a candidate with an answer point that has no answer text. Every AI scheme parser applies both
   to what it returns, and :func:`normalize_scheme` applies them first, so a fin4 candidate never
   carries either.
1. :func:`normalize_scheme` renames grouped roman children of a bare question number (``1ii`` to
   ``1_ii``), follows the rename through descendant ids and ``parent_id`` references, and drops a
   flat copy of a nested row only when the two are the same row. A flat copy whose marking content
   differs, or any other repeated id, rejects the candidate with :class:`SchemeNormalizationError`.
   The experiment's ``dedupe_flat`` (drop the flat copy whenever a nested twin exists) is
   deliberately not ported: on ``0606_w24_22`` it discarded a flat 9a/9b whose points the targeted
   retry had changed (5 to 6 and 4 to 6 points, other SC conditions), and its tariff gain does not
   validate that change.
   Then :func:`require_hierarchy`, a separate step (normalisation alone leaves an unsafe id as
   written), rejects a candidate whose ids do not form a hierarchy the label binders can follow: a
   row not under the parent its id names, a missing container, or a numbered piece the paper does
   not print. Such a scheme can have the right total and the wrong tree.
2. :func:`scheme_total` and :func:`leaf_marks` read the leaf marks with the measured semantics: a
   leaf is a row whose id is no other row's parent (by nesting or by ``parent_id``), continuation
   rows (``1a_cont``) add to their base leaf, and a container's own marks are never counted.
3. :func:`diagnose_totals` compares the total with the printed maximum and, when given the
   verifier's reply, records its suggestions. It reads the scheme and never changes it: the typed
   report has no operation that applies a suggestion, because recorded ungated suggestions turned 11
   correct leaves wrong. A known mismatch is the flag of record; the suggestions only say where to
   look.

Everything here is pure: no I/O, no model call, no logging of marking content. Identity comparisons
use one canonical key (:func:`question_key`): ``1ci``, ``1c_i`` and ``1(c)(i)`` are the same row,
while ``1a`` and ``1a_cont`` are not. The exact ids stay as the model wrote them in the typed
output.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme, Question
from lemely.runtime.errors import LemelyError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "NORMALIZATION_VERSION",
    "VERIFIER_SYSTEM_PROMPT",
    "JsonObject",
    "LeafSuggestion",
    "NormalizationResult",
    "SchemeNormalizationError",
    "VerificationOutcome",
    "VerificationReport",
    "diagnose_totals",
    "leaf_key",
    "leaf_marks",
    "normalize_scheme",
    "normalize_scheme_detailed",
    "parse_verifier_reply",
    "printed_maximum_from_text",
    "question_key",
    "require_answer_text",
    "require_hierarchy",
    "scheme_total",
    "verifier_user_prompt",
    "without_untrusted_fields",
]

#: Joins the fin4 cache key: bump it whenever the canonicalisation or the duplicate rule changes.
NORMALIZATION_VERSION = "fin4-post-1"

_PUNCTUATION = re.compile(r"[()\[\]\s.]")
_CONTINUATION = re.compile(r"_cont\d*$")
_FIRST_SEGMENT = re.compile(r"^(\d+)([a-z]?)([ivx]*)$")
_ROMANS = ("viii", "vii", "iii", "ix", "iv", "vi", "ii", "i", "v", "x")
_BARE_NUMBER = re.compile(r"\d+")
#: An id that follows the question-number scheme: a number, then letters, then ``_`` segments.
_NUMBERED_ID = re.compile(r"\d+[a-z]*(?:_[a-z0-9]+)*")
_LETTERED = re.compile(r"(\d+)[a-z]+")

#: A JSON object as the model wrote it (what normalisation rewrites in place). The one explicit
#: ``Any``.
JsonObject = dict[str, Any]  # type: ignore[explicit-any]

#: Marking content ignores how a row is represented: its id, its parent and its nested parts.
_REPRESENTATION_FIELDS = frozenset({"id", "parent_id", "parts"})


class SchemeNormalizationError(LemelyError):
    """A candidate that cannot be normalised safely; the parser rejects it.

    ``reason`` is a code: ``conflicting_duplicate`` (a flat copy of a nested row with different
    marking content), ``id_collision`` (an id that appears more than once in any other way),
    ``dangling_reference`` (the transform left a ``parent_id`` pointing nowhere that it did not
    before), ``invalid_after_transform``, ``invalid_without_untrusted_fields`` (the candidate
    does not validate once the fields a model may not write are removed), ``blank_answer_text``
    (an answer point with no text) or ``broken_hierarchy`` (a row not under the parent its id
    names, a missing container, or a numbered piece the paper does not print). ``ids`` are the
    question ids involved, as the model wrote them. The text carries the reason only: no marking
    content, no ids.
    """

    def __init__(self, reason: str, ids: Sequence[str] = ()) -> None:
        super().__init__(reason, tuple(ids))
        self.reason = reason
        self.ids = tuple(ids)

    def __str__(self) -> str:
        """The reason code only."""
        return f"scheme candidate rejected by normalisation: {self.reason}"


# ---------------------------------------------------------------- untrusted fields


def _without_rules(question: JsonObject) -> None:
    question.pop("scoring_rule", None)
    question.pop("discounted", None)
    for point in question.get("answer_points") or []:
        point.pop("exclusive", None)
    for part in question.get("parts") or []:
        _without_rules(part)


def without_untrusted_fields(scheme: MarkScheme) -> MarkScheme:
    """The scheme without any untrusted field a model wrote.

    The fields are a question's ``scoring_rule`` and ``discounted`` flag, an answer point's
    ``exclusive`` flag and the scheme's ``paper_selection``. A question's scoring rule is its
    arithmetic, a paper selection says which questions count, a discounted flag credits every
    candidate a mark without marking anything, and an exclusive flag turns an either/or group
    into a best-of one, so a wrong one on an additive group (``C1 + C1``) silently pays less.
    None of them is in the reply schema or taught by an AI scheme-parse prompt, and
    one that validates is still one the parser did not read from the printed scheme, so a model
    that writes one anyway is not trusted with it. Only the deterministic parser and a
    human-checked read set them. The scheme is validated again without them: its
    ``is_alternative`` / ``is_optional`` flags must carry the marks on their own, and a
    discounted question has no answer letter left, or the candidate is rejected with
    :class:`SchemeNormalizationError`. A scheme carrying none is returned as it came.
    """
    if scheme.paper_selection is None and all(
        question.scoring_rule is None
        and not question.discounted
        and not any(point.exclusive for point in question.answer_points)
        for question in scheme.all_questions_flat()
    ):
        return scheme
    document = scheme.model_dump(mode="json")
    document.pop("paper_selection", None)
    for question in document["questions"]:
        _without_rules(question)
    try:
        return MarkScheme.model_validate(document)
    except ValidationError as exc:
        raise SchemeNormalizationError("invalid_without_untrusted_fields") from exc


def require_answer_text(scheme: MarkScheme) -> MarkScheme:
    """``scheme``, or :class:`SchemeNormalizationError` when an answer point has no text.

    A point with nothing to look for cannot be marked. This is checked when a scheme is
    parsed, never when one is loaded, so schemes already stored are unaffected.
    """
    if blanks := scheme.blank_answer_point_ids():
        raise SchemeNormalizationError("blank_answer_text", blanks)
    return scheme


# ---------------------------------------------------------------- identity


def _stripped(raw: object) -> str:
    """The id lower-cased, without brackets, dots or whitespace."""
    return _PUNCTUATION.sub("", str(raw).lower())


def question_key(raw: object) -> str:
    """The canonical identity of a question id: number, letter, roman, further ``_`` segments.

    ``6(b)(ii)`` and ``6b_ii`` are ``6b_ii``; ``1ci`` is ``1c_i``. A continuation suffix is kept,
    so a ``_cont`` row is its own row (see :func:`leaf_key` for the leaf it adds to).
    """
    segments = [part for part in _stripped(raw).split("_") if part]
    if not segments:
        return ""
    first = segments[0]
    match = _FIRST_SEGMENT.match(first)
    if match and not (match.group(2) == "" and match.group(3)):
        head = [match.group(1) + match.group(2)]
        if match.group(3):
            head.append(match.group(3))
    else:
        head = [first]
    return "_".join(head + segments[1:])


def leaf_key(raw: object) -> str:
    """:func:`question_key` of the id with any ``_cont`` suffix removed: the leaf a row adds to."""
    return question_key(_CONTINUATION.sub("", _stripped(raw)))


# ---------------------------------------------------------------- totals


def leaf_marks(scheme: MarkScheme) -> dict[str, int]:
    """Leaf key to marks, in paper order, with continuation rows summed into their leaf.

    A leaf is a row whose key is no row's parent. A row's parent is its ``parent_id`` when it has
    one, else the row it is nested in. Iterative: a scheme may be nested without end.
    """
    rows: list[tuple[str, str | None, int]] = []
    stack: list[tuple[Question, str | None]] = [(q, None) for q in reversed(scheme.questions)]
    while stack:
        question, above = stack.pop()
        key = leaf_key(question.id)
        parent = leaf_key(question.parent_id) if question.parent_id else above
        rows.append((key, parent, question.marks or 0))
        stack.extend((part, key) for part in reversed(question.parts))
    parents = {parent for _, parent, _ in rows if parent}
    out: dict[str, int] = {}
    for key, _, marks in rows:
        if key in parents:
            continue
        out[key] = out.get(key, 0) + marks
    return out


def scheme_total(scheme: MarkScheme) -> int:
    """The sum of the leaf marks (:func:`leaf_marks`)."""
    return sum(leaf_marks(scheme).values())


# ---------------------------------------------------------------- normalisation


@dataclass(frozen=True)
class NormalizationResult:
    """The normalised scheme and what the transform did, for counts in telemetry."""

    scheme: MarkScheme
    renamed: int
    dropped_duplicates: int


@dataclass
class _Ref:
    """One row of the JSON tree: the node, the row it is nested in, and the list that holds it."""

    node: JsonObject
    container: _Ref | None
    holder: list[JsonObject]


def _refs(questions: list[JsonObject]) -> list[_Ref]:
    """Every row in paper order (parents before their parts); iterative."""
    out: list[_Ref] = []
    stack = [_Ref(q, None, questions) for q in reversed(questions)]
    while stack:
        ref = stack.pop()
        out.append(ref)
        parts = ref.node.get("parts") or []
        stack.extend(_Ref(part, ref, parts) for part in reversed(parts))
    return out


def _effective_parent(ref: _Ref) -> str | None:
    """The stripped id of the row's parent by structure: the nesting, else ``parent_id``."""
    if ref.container is not None:
        return _stripped(ref.container.node["id"])
    parent = ref.node.get("parent_id")
    return _stripped(parent) if parent else None


def _plan_group(
    number: str, hits: list[tuple[_Ref, str]], continuations: list[_Ref], refs: list[_Ref]
) -> tuple[dict[int, str], dict[str, str]] | None:
    """New ids for a roman group, its continuation rows and their descendants; ``None`` when unsafe.

    Returns the new id by node identity, and the new id by old stripped id (for ``parent_id``
    references).
    """
    plan: dict[int, str] = {}
    old_to_new: dict[str, str] = {}
    romans = "|".join(roman for _, roman in hits)
    for ref, roman in hits:
        new = f"{number}_{roman}"
        plan[id(ref.node)] = new
        old_to_new[_stripped(ref.node["id"])] = new
    for ref in continuations:
        old = _stripped(ref.node["id"])
        match = re.fullmatch(rf"{number}({romans})(_cont\d*)", old)
        if match is None:  # cannot happen: the caller matched it
            return None
        new = f"{number}_{match.group(1)}{match.group(2)}"
        plan[id(ref.node)] = new
        old_to_new[old] = new
    parents = {id(ref.node): _effective_parent(ref) for ref in refs}
    grew = True
    while grew:
        grew = False
        for ref in refs:
            if id(ref.node) in plan:
                continue
            parent = parents[id(ref.node)]
            if parent is None or parent not in old_to_new:
                continue
            old = _stripped(ref.node["id"])
            if not old.startswith(parent):
                continue  # its id does not carry the renamed prefix: only its parent_id follows
            rest = old[len(parent) :]
            if rest and not rest.startswith("_"):
                return None  # an id that extends the old one in a way no rename can follow
            new = old_to_new[parent] + rest
            plan[id(ref.node)] = new
            old_to_new[old] = new
            grew = True
    return plan, old_to_new


def _roman_group(refs: list[_Ref]) -> tuple[str, dict[int, str], dict[str, str]] | None:
    """The next bare-number parent whose roman children can be renamed, with its plan."""
    children: dict[str, list[_Ref]] = defaultdict(list)
    for ref in refs:
        parent = _effective_parent(ref)
        if parent is not None:
            children[parent].append(ref)
    existing_all = {question_key(ref.node["id"]) for ref in refs}
    for ref in refs:
        number = _stripped(ref.node["id"])
        if not _BARE_NUMBER.fullmatch(number) or number not in children:
            continue
        shape = re.compile(rf"{re.escape(number)}({'|'.join(_ROMANS)})")
        hits: list[tuple[_Ref, str]] = []
        others: list[_Ref] = []
        for child in children[number]:
            match = shape.fullmatch(_stripped(child.node["id"]))
            if match:
                hits.append((child, match.group(1)))
            else:
                others.append(child)
        numerals = [roman for _, roman in hits]
        if (
            len(hits) < 2
            or len(set(numerals)) != len(numerals)
            or not any(len(n) > 1 for n in numerals)
        ):
            continue
        tail = re.compile(rf"{re.escape(number)}(?:{'|'.join(numerals)})_cont\d*")
        continuations = [child for child in others if tail.fullmatch(_stripped(child.node["id"]))]
        if len(continuations) != len(others):
            continue  # a row that is neither a roman child nor a continuation of one: mixed shape
        planned = _plan_group(number, hits, continuations, refs)
        if planned is None:
            continue
        plan, old_to_new = planned
        new_keys = [question_key(new) for new in plan.values()]
        kept = existing_all - {question_key(r.node["id"]) for r in refs if id(r.node) in plan}
        if len(set(new_keys)) != len(new_keys) or kept & set(new_keys):
            continue  # a destination is taken: leave the group as the model wrote it
        return number, plan, old_to_new
    return None


def _canonicalise_ids(questions: list[JsonObject]) -> tuple[int, dict[str, str]]:
    """Rename every eligible roman group in place: ids rewritten, and old key to new key."""
    renamed = 0
    key_map: dict[str, str] = {}
    while True:
        refs = _refs(questions)
        found = _roman_group(refs)
        if found is None:
            return renamed, key_map
        _, plan, old_to_new = found
        for ref in refs:
            new = plan.get(id(ref.node))
            if new is not None:
                key_map[question_key(ref.node["id"])] = question_key(new)
                ref.node["id"] = new
                renamed += 1
        for ref in refs:
            parent = ref.node.get("parent_id")
            if parent and _stripped(parent) in old_to_new:
                ref.node["parent_id"] = old_to_new[_stripped(parent)]


def _squash(value: object) -> object:
    """Whitespace-collapsed copy of a JSON value, for comparing marking content."""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return [_squash(item) for item in value]
    if isinstance(value, dict):
        return {key: _squash(item) for key, item in value.items()}
    return value


def _marking_content(node: JsonObject) -> object:
    return _squash({key: value for key, value in node.items() if key not in _REPRESENTATION_FIELDS})


def _drop_duplicates(questions: list[JsonObject]) -> int:
    """Drop the flat copy of each nested row that is the same row; reject any other repeated id.

    A flat copy is a top-level row with a ``parent_id``. It qualifies only when its key and its
    parent match the nested twin's and the marking content is equal after normalising representation
    fields.
    """
    refs = _refs(questions)
    groups: dict[str, list[_Ref]] = defaultdict(list)
    for ref in refs:
        groups[question_key(ref.node["id"])].append(ref)
    drops: list[_Ref] = []
    offending: list[str] = []
    conflicting = False
    for group in groups.values():
        if len(group) == 1:
            continue
        flat = [r for r in group if r.container is None and r.node.get("parent_id")]
        nested = [r for r in group if r.container is not None]
        if len(group) == 2 and len(flat) == 1 and len(nested) == 1:
            copy_, twin = flat[0], nested[0]
            assert twin.container is not None  # noqa: S101 (narrowing for the type checker)
            if question_key(copy_.node["parent_id"]) == question_key(twin.container.node["id"]):
                if _marking_content(copy_.node) == _marking_content(twin.node):
                    drops.append(copy_)
                    continue
                conflicting = True
        offending.append(str(group[0].node["id"]))
    if offending:
        raise SchemeNormalizationError(
            "conflicting_duplicate" if conflicting else "id_collision", offending
        )
    for ref in drops:
        for index, node in enumerate(ref.holder):
            if node is ref.node:
                del ref.holder[index]
                break
    return len(drops)


def _id_parent(key: str) -> str | None:
    """The key a numbered id says it is a part of; ``None`` for a bare question number.

    ``17a_i`` is part of ``17a``, ``17a`` of ``17``, ``5a_i_a`` of ``5a_i``.
    """
    head, separator, _ = key.rpartition("_")
    if separator:
        return head
    lettered = _LETTERED.fullmatch(key)
    return lettered.group(1) if lettered else None


def _broken_hierarchy(refs: list[_Ref]) -> list[str]:
    """The ids of rows whose place in the tree is not the one their id gives them.

    A row sits under the row its id names (``17a_i`` under ``17a``), whether by nesting or by
    ``parent_id``; where both are given they must agree. The container must exist, so a part
    that skips its container, a question nested in the previous question, and a flat part with
    no row for its question are all broken. A numbered segment after the question number
    (``2b_i_1``) is a piece the paper does not print: CAIE and Pearson label parts with letters
    and roman numerals only. A row whose id is not a question number is not judged.
    """
    broken: list[str] = []
    for ref in refs:
        key = leaf_key(ref.node["id"])
        if not _NUMBERED_ID.fullmatch(key):
            continue
        placed: list[str] = []
        if ref.container is not None:
            placed.append(question_key(ref.container.node["id"]))
        if ref.node.get("parent_id"):
            placed.append(question_key(ref.node["parent_id"]))
        expected = _id_parent(key)
        numbered = any(segment.isdigit() for segment in key.split("_")[1:])
        if numbered or any(parent != expected for parent in placed) or (not placed and expected):
            broken.append(str(ref.node["id"]))
    return broken


def require_hierarchy(scheme: MarkScheme) -> MarkScheme:
    """``scheme``, or :class:`SchemeNormalizationError` (``broken_hierarchy``) for a broken tree.

    Run on a normalised candidate: the roman-group rename has already made ``1ii`` into ``1_ii``.
    """
    questions: list[JsonObject] = scheme.model_dump(mode="json")["questions"]
    if broken := _broken_hierarchy(_refs(questions)):
        raise SchemeNormalizationError("broken_hierarchy", broken)
    return scheme


def _dangling(refs: list[_Ref]) -> set[str]:
    """Parent keys that rows name and no row has."""
    keys = {question_key(ref.node["id"]) for ref in refs}
    return {question_key(ref.node["parent_id"]) for ref in refs if ref.node.get("parent_id")} - keys


def normalize_scheme_detailed(scheme: MarkScheme) -> NormalizationResult:
    """:func:`normalize_scheme` with the counts of what it changed.

    Raises :class:`SchemeNormalizationError` for a candidate that cannot be normalised safely. The
    input is not modified. Idempotent. A ``parent_id`` that pointed nowhere before the transform may
    still point nowhere afterwards (the model wrote it, and this stage does not repair or reject
    it); the transform itself must not create a new one.
    """
    document = require_answer_text(without_untrusted_fields(scheme)).model_dump(mode="json")
    questions: list[JsonObject] = document["questions"]
    dangling_before = _dangling(_refs(questions))
    renamed, key_map = _canonicalise_ids(questions)
    dropped = _drop_duplicates(questions)
    allowed = {key_map.get(key, key) for key in dangling_before}
    created = _dangling(_refs(questions)) - allowed
    if created:
        raise SchemeNormalizationError("dangling_reference", sorted(created))
    try:
        normalized = MarkScheme.model_validate(document)
    except ValidationError as exc:
        raise SchemeNormalizationError("invalid_after_transform") from exc
    return NormalizationResult(scheme=normalized, renamed=renamed, dropped_duplicates=dropped)


def normalize_scheme(scheme: MarkScheme) -> MarkScheme:
    """The candidate with grouped roman ids canonicalised and identical flat copies dropped.

    See the module docstring; raises :class:`SchemeNormalizationError` to reject a candidate.
    """
    return normalize_scheme_detailed(scheme).scheme


# ---------------------------------------------------------------- printed maximum

_MAXIMUM_MARK = re.compile(r"Maximum\s+Mark\s*:?\s*(\d+)", re.IGNORECASE)


def printed_maximum_from_text(cover_text: str) -> int | None:
    """The printed ``Maximum Mark`` in extracted cover text, or ``None`` when absent or in conflict.

    Two different numbers (a cover and a footer disagreeing, say) are no printed maximum at all: the
    total check must not trust either. Zero is not a maximum.
    """
    found = {int(value) for value in _MAXIMUM_MARK.findall(cover_text)}
    if len(found) != 1:
        return None
    (value,) = found
    return value if value > 0 else None


# ---------------------------------------------------------------- the verifier

#: The measured verifier prompts (haiku-iter ``scripts/hiter.py`` ``verify_pass``, text only).
VERIFIER_SYSTEM_PROMPT = (
    "You check a parsed CAIE IGCSE mark scheme against its source text. Answer with JSON only."
)


def verifier_user_prompt(leaves: Mapping[str, int], printed_total: int) -> str:
    """The verifier's user text: the printed maximum, the leaf total and the table of leaf marks."""
    total = sum(leaves.values())
    table = "\n".join(f"{key}={marks}" for key, marks in leaves.items())
    return (
        "A parser extracted this mark scheme into the leaf totals below. "
        f"The paper's printed maximum mark is {printed_total}, "
        f"but the leaf totals sum to {total} (difference {total - printed_total:+d}).\n\n"
        "Re-read the Marks column in the source pages. "
        "List ONLY the leaves whose marks value is wrong "
        "(use the exact leaf id from the table) with the correct marks. "
        'Reply with JSON only: {"corrections":[{"id":"9b","marks":4}]}\n\nLeaf table:\n' + table
    )


class VerificationOutcome(StrEnum):
    """How the leaf total compares with the printed maximum."""

    MATCH = "match"
    MISMATCH = "mismatch"
    #: No trustworthy printed maximum: nothing to compare with (``total_unavailable`` telemetry).
    TOTAL_UNAVAILABLE = "total_unavailable"


@dataclass(frozen=True)
class LeafSuggestion:
    """One leaf the verifier says is wrong. A flag for review, never a correction to apply.

    ``id`` is the leaf key the verifier's table used (:func:`leaf_key`).
    """

    id: str
    marks: int
    current_marks: int


@dataclass(frozen=True)
class VerificationReport:
    """The typed diagnostic of a total check.

    ``suggestions`` is ``None`` when there is no usable verifier answer (not asked, failed, or the
    reply was invalid), and an empty tuple when the verifier answered that nothing is wrong: the two
    are different facts. The report holds no scheme and has no operation that applies a suggestion.
    """

    outcome: VerificationOutcome
    printed_total: int | None
    computed_total: int
    suggestions: tuple[LeafSuggestion, ...] | None = None

    @property
    def fails_closed(self) -> bool:
        """A known mismatch: the readable parse failure, before any grading or cache write."""
        return self.outcome is VerificationOutcome.MISMATCH

    @property
    def suspect_ids(self) -> tuple[str, ...] | None:
        """The leaves the verifier flagged; ``None`` when it gave no usable answer."""
        if self.suggestions is None:
            return None
        return tuple(suggestion.id for suggestion in self.suggestions)

    def with_suggestions(
        self, suggestions: tuple[LeafSuggestion, ...] | None
    ) -> VerificationReport:
        """A copy of this report carrying ``suggestions``."""
        return replace(self, suggestions=suggestions)


def parse_verifier_reply(text: str, leaves: Mapping[str, int]) -> tuple[LeafSuggestion, ...] | None:
    """The verifier's suggestions, checked against the scheme's own leaves; ``None`` when unusable.

    Unusable is: no JSON object, no ``corrections`` list, or any entry that is not an object with a
    string ``id`` naming a known leaf (by :func:`leaf_key`, once) and a whole, non-negative
    ``marks``. One bad entry voids the reply: a half-valid diagnostic is not trusted. ``()`` is a
    valid answer.
    """
    found = re.search(r"\{.*\}", text, re.DOTALL)
    if found is None:
        return None
    try:
        data = json.loads(found.group(0))
    except (ValueError, RecursionError):
        return None
    corrections = data.get("corrections") if isinstance(data, dict) else None
    if not isinstance(corrections, list):
        return None
    suggestions: list[LeafSuggestion] = []
    seen: set[str] = set()
    for entry in corrections:
        if not isinstance(entry, dict):
            return None
        raw_id, marks = entry.get("id"), entry.get("marks")
        if (
            not isinstance(raw_id, str)
            or isinstance(marks, bool)
            or not isinstance(marks, int)
            or marks < 0
        ):
            return None
        key = leaf_key(raw_id)
        if key not in leaves or key in seen:
            return None
        seen.add(key)
        suggestions.append(LeafSuggestion(id=key, marks=marks, current_marks=leaves[key]))
    return tuple(suggestions)


def diagnose_totals(
    scheme: MarkScheme, printed_total: int | None, verifier_reply: str | None = None
) -> VerificationReport:
    """Compare the scheme's leaf total with ``printed_total`` and record the verifier's flags.

    ``verifier_reply`` is the text of the (optional) verifier call. The scheme is only read.
    """
    leaves = leaf_marks(scheme)
    computed = sum(leaves.values())
    if printed_total is None:
        outcome = VerificationOutcome.TOTAL_UNAVAILABLE
    elif computed == printed_total:
        outcome = VerificationOutcome.MATCH
    else:
        outcome = VerificationOutcome.MISMATCH
    suggestions = None if verifier_reply is None else parse_verifier_reply(verifier_reply, leaves)
    return VerificationReport(
        outcome=outcome,
        printed_total=printed_total,
        computed_total=computed,
        suggestions=suggestions,
    )
