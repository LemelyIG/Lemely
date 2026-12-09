"""Reading and repairing a fin4 mark-scheme reply, as pure functions.

Ported from the haiku-iter experiment (``scripts/hiter.py``: ``parse_obj``, ``junction_merge``,
``close_brackets``, ``coerce``, ``validate`` and the repair guard of ``run_paper``) with the plan's
tightening: structural repair never stands on its own, a patch may carry only the root it was asked
for, and nothing here sends a request. The guarded automaton in ``lemely.io.fin4_scheme_parser``
owns the calls, the budget and the six-call limit; it uses this API:

* :func:`check_reply` -- text to :class:`ReplyCheck`: try plain JSON, strip a fence, then (when
  ``structural``) the narrow structural repairs (``raw_decode``: first JSON value, ``junction``: the
  model closed the root early and kept writing questions, ``closed``: close what an unterminated
  reply left open). ``structural=False`` is the strict redo: plain or fenced JSON only. Known enum
  spellings and null point marks are coerced (null marks become 0 with ``marks_defaulted`` set).
  ``obj`` is the recovered object before coercion; ``scheme`` is the typed result or ``None`` with
  ``error``.
* :func:`failing_indexes`, :func:`apply_question_patch`, :func:`revalidate_object` -- the targeted
  retry of at most three failing top-level questions: which indices failed, merge one patch (a reply
  carrying exactly the requested root), typed revalidation after the merge. ``apply_question_patch``
  edits ``obj`` in place only when it returns ``True``; pass a copy.
* :func:`targeted_user_text`, :func:`correction_user_text` -- the measured wording of the two retry
  prompts, appended to the base user text.
* :func:`recovery_trusted`, :func:`strict_redo_reason` -- whether a repaired reply may be accepted,
  and whether it earns one strict redo.

A dropped row or an unknown printed maximum cannot justify accepting a repaired reply: a
``raw_decode``, ``junction`` or ``closed`` reply, or one with defaulted marks, is trusted only when
the printed maximum is known and the leaf total equals it. A clean reply with no discoverable
maximum keeps schema-only behaviour.

Not ported: the total-driven ``reemit`` pass (off in cfg_fin4) and ``apply_corrections`` (the
verifier is flag-only; see :mod:`lemely.io.scheme_parse_post`).
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from lemely.core.loose_schemas import MarkScheme
from lemely.io.scheme_parse_post import JsonObject, question_key

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = [
    "COVERAGE_FLOOR",
    "REPAIR_VERSION",
    "ReplyCheck",
    "apply_question_patch",
    "check_reply",
    "correction_user_text",
    "failing_indexes",
    "recovery_trusted",
    "revalidate_object",
    "strict_redo_reason",
    "targeted_user_text",
]

#: Joins the fin4 cache key: bump it whenever a repair, coercion or retry-prompt rule changes.
REPAIR_VERSION = "fin4-repair-1"

#: A reply whose leaf total is under this share of the printed maximum earns one strict redo.
COVERAGE_FLOOR = 0.8

_STRUCTURAL = frozenset({"raw_decode", "junction", "closed"})

#: The ``MathMarkType`` spellings a reply may use; anything else is coerced to a recognised token or
#: dropped.
_ENUM = frozenset(
    {
        "M",
        "A",
        "B",
        "C",
        "dep",
        "ft",
        "isw",
        "cao",
        "oe",
        "SC",
        "nfww",
        "soi",
        "ora",
        "bo",
        "allow",
        "AW",
        "MP",
    }
)
_ENUM_BY_LOWER = {name.lower(): name for name in _ENUM}

#: The validation error quoted back to the model is bounded (the measured wording had no bound).
_ERROR_LIMIT = 6000
_TARGETED_ERROR_LIMIT = 1500
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")

# The measured retry prompts (hiter.py ``correction_text`` and ``run_chunk.fix_one``), word for
# word.
_CORRECTION_HEAD = (
    "\n\nYour previous response failed validation for MarkScheme with the following error:\n"
)
_CORRECTION_TAIL = (
    "\n\nFix only the fields mentioned in the error above and return valid JSON "
    "matching the schema exactly. Do not change any other fields."
)
_TARGETED_HEAD = "\n\n### CORRECTION\nYour previous JSON was valid except for top-level question "
_TARGETED_MID = ", which failed validation:\n"
_TARGETED_TAIL = (
    "\n\nRe-emit ONLY that top-level question, complete and corrected, as JSON "
    '{"questions":[ ... ]} with the same schema as before. No other text, no code fences.'
)


@dataclass(frozen=True)
class ReplyCheck:
    """What :func:`check_reply` made of one reply.

    ``how`` is ``plain``, ``fence``, ``raw_decode``, ``junction``, ``closed`` or ``unrepairable``.
    ``structural`` is true for the last three of those that recovered something. ``coerced`` is true
    when an enum spelling or a null mark was changed; ``marks_defaulted`` only for the null marks.
    ``prose`` is a reply with no object in its first 300 characters (a refusal or chat), the one
    case worth an identical resend. ``obj`` is the recovered object as the model wrote it.
    """

    scheme: MarkScheme | None
    error: str | None
    how: str
    obj: JsonObject | None
    structural: bool
    coerced: bool
    marks_defaulted: bool
    prose: bool


# ---------------------------------------------------------------- structural repair


def _close_brackets(text: str) -> str:
    """``text`` with an open string and every open bracket closed."""
    stack: list[str] = []
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack:
            stack.pop()
    closed = text + ('"' if in_string else "")
    closed = re.sub(r"[,:]\s*$", "", closed)
    return closed + "".join(reversed(stack))


def _structure(text: str) -> Iterator[tuple[int, str, list[str]]]:
    """Walk ``text`` outside strings: yield (index, char, stack after) for each bracket."""
    stack: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack:
            stack.pop()
        else:
            continue
        yield index, char, list(stack)


def _junction_merge(first: str, rest: str) -> JsonObject | None:
    """The model closed the root early (a stray ``]`` or ``}``) and kept writing questions.

    Cut ``first`` back to its last point inside the questions array (stack ``['}', ']']`` right
    after a closed question), append ``rest``, drop unmatched closers and close what is open.
    """
    cut = None
    for index, char, after in _structure(first):
        if char == "}" and after == ["}", "]"]:
            cut = index + 1
    if cut is None:
        return None
    joined = first[:cut] + rest
    kept: list[str] = []
    stack: list[str] = []
    in_string = escaped = False
    for char in joined:
        if in_string:
            kept.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack:
                continue
            stack.pop()
        kept.append(char)
    merged = "".join(kept) + ('"' if in_string else "")
    merged = re.sub(r"[,:]\s*$", "", merged) + "".join(reversed(stack))
    try:
        value = json.loads(merged)
    except (ValueError, RecursionError):
        return None
    if isinstance(value, dict) and isinstance(value.get("questions"), list):
        return value
    return None


def _parse_object(text: str, structural: bool) -> tuple[object, str]:
    """``text`` as a JSON value, and how it was read (the ``how`` of :class:`ReplyCheck`)."""
    try:
        return json.loads(text), "plain"
    except (ValueError, RecursionError):
        pass
    stripped = text.strip()
    unfenced = _FENCE.sub("", stripped)
    if unfenced != stripped:
        try:
            return json.loads(unfenced), "fence"
        except (ValueError, RecursionError):
            pass
    if not structural:
        return None, "unrepairable"
    try:
        first, end = json.JSONDecoder().raw_decode(unfenced)
        rest = unfenced[end:].strip()
        if len(rest) > 8 and rest[0] in ",{[":
            merged = _junction_merge(unfenced[:end], rest)
            if merged is not None:
                return merged, "junction"
        return first, "raw_decode"
    except (ValueError, RecursionError):
        pass
    try:
        return json.loads(_close_brackets(unfenced)), "closed"
    except (ValueError, RecursionError):
        return None, "unrepairable"


# ---------------------------------------------------------------- coercion and validation


def _coerce(obj: object) -> tuple[bool, bool]:
    """Coerce ``obj`` in place and say what changed.

    An unknown ``math_mark_type`` becomes its first recognised token (else ``None``); a null point
    mark becomes 0 with ``marks_defaulted``. Returns (changed anything, defaulted a mark).
    Iterative.
    """
    changed = defaulted = False
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(item)
            continue
        if not isinstance(item, dict):
            continue
        for key, value in list(item.items()):
            if key == "math_mark_type" and isinstance(value, str) and value not in _ENUM:
                tokens = re.split(r"[\s,/]+", value.strip())
                item[key] = next(
                    (_ENUM_BY_LOWER[t.lower()] for t in tokens if t.lower() in _ENUM_BY_LOWER), None
                )
                changed = True
            else:
                stack.append(value)
        points = item.get("answer_points")
        if isinstance(points, list):
            for point in points:
                if isinstance(point, dict) and "marks" in point and point["marks"] is None:
                    point["marks"] = 0
                    point["marks_defaulted"] = True
                    changed = defaulted = True
    return changed, defaulted


def _validate(obj: object) -> tuple[MarkScheme | None, str | None, bool, bool]:
    """(typed scheme, error, coerced, marks_defaulted) of a copy of ``obj``; ``obj`` is kept."""
    changed = defaulted = False
    try:
        work = copy.deepcopy(obj)
        changed, defaulted = _coerce(work)
        return MarkScheme.model_validate(work), None, changed, defaulted
    except RecursionError:
        return None, "reply is nested too deeply", changed, defaulted
    except Exception as exc:
        return None, str(exc), changed, defaulted


def revalidate_object(obj: object) -> tuple[MarkScheme | None, str | None]:
    """Typed revalidation of a (patched) object: coerce a copy, then validate.

    Returns ``(scheme, None)`` or ``(None, error)``.
    """
    scheme, error, _, _ = _validate(obj)
    return scheme, error


def _is_prose(text: str) -> bool:
    return "{" not in text[:300]


def check_reply(text: str, *, structural: bool = True) -> ReplyCheck:
    """Read one reply: parse (with the repairs ``structural`` allows), coerce, validate.

    See the module docstring for the fields. Never raises for model output.
    """
    obj, how = _parse_object(text, structural)
    if obj is None:
        try:
            MarkScheme.model_validate_json(text)
            reason = "bad json"
        except Exception as exc:
            reason = str(exc)
        return ReplyCheck(None, reason, how, None, False, False, False, _is_prose(text))
    is_structural = how in _STRUCTURAL
    if not isinstance(obj, dict):
        return ReplyCheck(
            None,
            "reply is not a JSON object",
            how,
            None,
            is_structural,
            False,
            False,
            _is_prose(text),
        )
    scheme, error, coerced, defaulted = _validate(obj)
    return ReplyCheck(scheme, error, how, obj, is_structural, coerced, defaulted, False)


# ---------------------------------------------------------------- targeted retry


def failing_indexes(error: str | None) -> list[int]:
    """The top-level question indices a validation error names, ascending."""
    return sorted(
        {int(found) for found in re.findall(r"^questions\.(\d+)", error or "", re.MULTILINE)}
    )


def apply_question_patch(obj: JsonObject, index: int, patch_text: str) -> bool:
    """Replace ``obj["questions"][index]`` with the patch's root; ``True`` when it was merged.

    The patch must be plain or fenced JSON, ``{"questions": [root]}`` or ``[root]``, carrying
    exactly one root whose id is the requested question's (compared by :func:`question_key`).
    Anything else (prose, a cut-off reply, several roots, another id) is refused and ``obj`` is left
    as it was. Typed revalidation, and the duplicate rule, run on the merged object afterwards.
    """
    questions = obj.get("questions")
    if not isinstance(questions, list) or not 0 <= index < len(questions):
        return False
    target = questions[index]
    if not isinstance(target, dict) or not isinstance(target.get("id"), str):
        return False
    parsed, _ = _parse_object(patch_text, structural=False)
    roots = parsed.get("questions") if isinstance(parsed, dict) else parsed
    if not isinstance(roots, list) or len(roots) != 1 or not isinstance(roots[0], dict):
        return False
    root = roots[0]
    if not isinstance(root.get("id"), str) or question_key(root["id"]) != question_key(
        target["id"]
    ):
        return False
    questions[index] = root
    return True


def targeted_user_text(base_user: str, qid: str, error: str, index: int) -> str:
    """The user text asking to re-emit only top-level question ``index`` (id ``qid``).

    The error is cut to the lines about that question's own index (plus its indented detail lines).
    """
    own = re.compile(rf"questions\.{index}(?!\d)")
    lines = [
        line for line in error.splitlines() if not line.startswith("questions.") or own.match(line)
    ]
    detail = "\n".join(lines)[:_TARGETED_ERROR_LIMIT]
    return f"{base_user}{_TARGETED_HEAD}{qid!r}{_TARGETED_MID}{detail}{_TARGETED_TAIL}"


def correction_user_text(base_user: str, error: str) -> str:
    """The user text for the one full schema correction: the validation error, then the rule."""
    return f"{base_user}{_CORRECTION_HEAD}{error[:_ERROR_LIMIT]}{_CORRECTION_TAIL}"


# ---------------------------------------------------------------- acceptance of a repaired reply


def recovery_trusted(check: ReplyCheck, *, printed_maximum: int | None, total: int) -> bool:
    """Whether the reply may be accepted as it stands.

    A clean reply (plain or fenced, nothing defaulted) always may; the caller still applies the
    known total mismatch rule. A reply that needed ``raw_decode``, ``junction`` or ``closed``
    repair, or whose null marks were defaulted, may only when the printed maximum is known and
    ``total`` equals it: with rows possibly dropped, an unknown maximum cannot vouch for it.
    """
    if not (check.structural or check.marks_defaulted):
        return True
    return printed_maximum is not None and total == printed_maximum


def strict_redo_reason(
    check: ReplyCheck, *, printed_maximum: int | None, total: int
) -> Literal["repair", "coverage"] | None:
    """Why this reply earns one strict redo (``structural=False``), or ``None``.

    ``repair``: it was repaired and cannot be trusted (:func:`recovery_trusted`). ``coverage``: its
    leaf total is under :data:`COVERAGE_FLOOR` of the printed maximum, repaired or not. The caller
    keeps the redo only when it lands strictly closer to the printed maximum.
    """
    if check.scheme is None:
        return None
    if not recovery_trusted(check, printed_maximum=printed_maximum, total=total):
        return "repair"
    if printed_maximum is not None and total < COVERAGE_FLOOR * printed_maximum:
        return "coverage"
    return None
