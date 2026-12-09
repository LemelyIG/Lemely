#!/usr/bin/env python3
"""Mechanical defect scan over mark-scheme JSON files (L8 repair gate, plan section 3.1).

Usage::

    python scripts/scheme_defect_scan.py PATH [PATH ...]            # every *.json under a directory
    python scripts/scheme_defect_scan.py PATH --pdf-dir DIR         # also the PDF-side rules
    python scripts/scheme_defect_scan.py PATH --pdf-dir DIR --require-pdf   # missing PDF: exit 2
    python scripts/scheme_defect_scan.py PATH --json out.json       # machine-readable hits
    python scripts/scheme_defect_scan.py PATH --rules S2,S3,S6      # only these rules
    python scripts/scheme_defect_scan.py --list-rules

Prints one line per hit (``stem  question id  rule  detail``), then a summary. Exit codes: 0 clean,
1 hits left, 2 no verdict. The gate fails closed: it exits 2 when it checked nothing or could not
finish: no scheme found, a path or ``--pdf-dir`` that is missing, a JSON file, PDF or baseline that
cannot be read, a rule that crashes, a file with ``metadata`` but no question list, a scheme with no
leaves when S12 is off, a rule code it does not have (a typo in ``--rules``), ``--rules`` that ran
on no scheme, or with ``--require-pdf`` a scheme without its PDF. Any code other than 0 or 1 blocks.
The gate run is ``PATH --pdf-dir <staged PDFs> --require-pdf``: S1 is the only check for lost
Wingdings ticks, so a run without the PDFs is not the gate. A hit is a leaf a reader must look at,
not proof of a wrong scheme: a hit that is judged fine needs a recorded disposition (``--baseline``
takes those; S4 keeps one hit per point, so a baselined S4 point hides a second S4 shape on that
point until the first is repaired).

JSON-side rules (no PDF needed):

* ``S2 glyph``: a Greek capital that looks like a Latin letter or a misread tick (Pi, Omicron,
  Rho, ...), a private-use or replacement character, and, for 0610/5070, any
  Greek letter outside the whitelist; in a point's text or ``accept`` list, and in a leaf's
  ``notes``, ``marking_guidance`` and ``rejected_answers``.
* ``S3 empty_point``: a point with no content (``;`` or glyph noise only), or a table answer
  reduced to labels and a ``;`` run (``P Q R S T ;;;``).
* ``S4 residue``: a subscript or fraction denominator that spilled onto its own line (a point that
  starts with ``2 2`` or ``2``, an interior digits-only line after a formula, a line that is just
  ``4`` or ``2+`` after a line ending in an element symbol or a charge sign: ``NH +`` / ``4``) or
  ``x 1021`` / ``x 105`` (the superscript of a power of ten printed inline).
* ``S5 label_cluster``: two or more one- or two-character points in one leaf (a table that lost
  its row labels), or repeated point texts in one leaf.
* ``S6 stray_start``: a point that starts with ``,`` ``/`` or ``)``, a point that is only a heading
  (``gaps 2 and 3, any two from:``), a route ``or`` line kept inside a point, or a bare heading word
  that ends a point and belongs to the ``M3`` point after it (``M2 relights (1)``, ``hydrogen``).
* ``S7 cap_unconsumed``: ``any N from`` / ``max N`` / ``total of N`` in a point's text that neither
  the point's own marks (a non-optional point worth N), a ``scoring_rule`` cap, ``select_count``
  nor a single flat pool of N carries; the same phrase in the leaf's ``notes`` or
  ``marking_guidance`` when N is below the leaf's marks and no cap or ``select_count`` is N.
* ``S8 guidance_no_rule``: ``R each additional`` / ``not in combination`` / ``only once`` /
  ``no more than`` in text or notes with no penalty or cover node in the leaf's rule.
* ``S11 unmarked_rows``: a multi-mark single point whose cell prints at least as many rows as
  marks but fewer per-row markers.
* ``S12 structure``: a scheme with no questions, duplicate question ids, a zero-mark leaf, leaf
  marks that do not add up to ``maximum_mark`` (``paper_selection`` honoured), a rule that cannot
  reach the leaf marks.
* ``S12b empty_leaf``: a leaf with no answer points, level descriptors or other criteria.
* ``C11 inline_mark``: an inline ``(n)`` mark count left in point text.

PDF-side rules (``--pdf-dir``, needs ``pdfplumber``):

* ``S1 pua_glyph``: a private-use glyph from a non-Symbol font (Wingdings / Wingdings 2 ticks and
  crosses) on a PDF page, with fewer tick or cross characters in the JSON than the PDF holds.
* ``S12 cover_max``: the cover page ``Maximum Mark`` differs from the JSON ``maximum_mark``.
* ``S10 general_box``: the PDF prints ``general points`` / ``general guidance`` and no question
  in the JSON carries any ``marking_guidance``.

Rules that only make sense for the 0610/5070 profiles (``S4``, ``S5``, ``S7``, ``S11``, ``S12b``,
``C11``) are skipped for other subjects unless ``--all-subjects`` is given: 0580/0625 schemes
legitimately hold single multi-mark points and detached subscripts the marker already copes with.

The PDFs are opened with ``pdfplumber`` directly, without the ``lemely.io.pdf_prescan`` limits: this
is an operator tool for the digest-checked CAIE PDFs of the corpus, not a reader of uploads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

#: Subject codes whose parser profile is the launch (0610 / 5070) one.
LAUNCH_SUBJECTS = frozenset({"0610", "5070"})
#: Greek letters 0610 / 5070 schemes may use: Delta, delta (delta+ / delta-), mu, lambda, alpha,
#: beta, gamma, theta, pi (pi bonds) and Omega (ohm).
GREEK_WHITELIST = frozenset("\u0394\u03b4\u03bc\u03bb\u03b1\u03b2\u03b3\u03b8\u03c0\u03a9")
#: Greek capitals that read as a Latin letter or are the misread of a tick (Wingdings 0xF050 = Pi).
_CONFUSABLE_GREEK = frozenset(
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a0\u03a1\u03a4\u03a5\u03a7\u03bf"
)

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_NUM = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"
_ANY_FROM_RE = re.compile(
    r"\bany\s+" + _NUM + r"\b(?:\s+\w+){0,2}?\s*(?:from|of)\b|\bany\s+" + _NUM + r"\s*:",
    re.IGNORECASE,
)
_MAX_RE = re.compile(r"\bmax(?:imum)?\.?\s*(?:of\s+)?" + _NUM + r"\b", re.IGNORECASE)
_TOTAL_OF_RE = re.compile(r"\btotal\s+of\s+" + _NUM + r"\b", re.IGNORECASE)
_GUIDANCE_RE = re.compile(
    r"\b(?:R\s+each\s+additional|each\s+additional|not\s+(?:awarded\s+)?in\s+combination|only\s+once|no\s+more\s+than\s+(?:\w+\s+){0,2}(?:marks?|ticks?|lines?|boxes|responses))\b",
    re.IGNORECASE,
)
# "(1)" after an idea; glued to a number it is a significant figure ("0.122(4)") unless it ends
# the line.
_BRACKET_MARK_RE = re.compile(r"(?<![\d.])\((\d)\)|(?<=\d)\((\d)\)(?=[^\S\n]*$)", re.MULTILINE)
# "x 1021" and "x 105": the exponent of a power of ten printed inline ("x 100", "x 1000" are not).
_EXPONENT_FLAT_RE = re.compile(r"\u00d7\s*10(?:[2-9]|[1-3]\d)\b")
_DIGITS_LINE_RE = re.compile(r"[\d ]+")
_SUBSCRIPT_LINE_RE = re.compile(r"\d(?:\s+\d{1,2})+")
# A subscript or a charge alone on its line ("4", "2+") ...
_LONE_DIGIT_LINE_RE = re.compile(r"\d[+\u2212\u2013]?")
# ... after a line that ends in an element symbol or a charge sign ("NH +", "CH / AVP ;"). The
# trailing ';' and inline "(n)" mark of the line are not part of the formula.
_LINE_TAIL_RE = re.compile(r"(?:[\s;]|\(\d\))+$")
# (a lone "p" before the H is pH, not a formula)
_FORMULA_END_RE = re.compile(r"(?:(?<!\bp)[A-Z][a-z]?|[+\u2212\u2013])$")
_NOISE_RE = re.compile("[\\s;.,:\u03a0\u2713\u2717\u00d7\u2013_-]+")
_LABELLED_RE = re.compile(r"^\s*[\w ./()+-]{1,40}:\s*\S")
# A "best" node takes the better child and takes nothing off for extras, so it does not consume
# "R each additional" and friends.
_RULE_KINDS_FOR_GUIDANCE = frozenset({"penalty", "cover"})
_TICK_CROSS = "\u2713\u2717\u2714\u2718"

#: Wingdings and friends: the fonts CAIE prints ticks and crosses in.
_NON_SYMBOL_PUA_FONTS = ("wingdings", "zapf", "dingbat", "webdings")


@dataclass(frozen=True, order=True)
class Hit:
    """One thing a reader has to look at."""

    stem: str
    qid: str
    rule: str
    detail: str

    @property
    def key(self) -> str:
        """The baseline key, ``stem:qid:rule:digest``.

        The digest of the detail (point id and text, or the numbers a scheme-level hit quotes)
        ties a disposition to the hit it was written for, so a later hit in the same leaf or
        scheme is not hidden by it.
        """
        digest = hashlib.sha1(self.detail.encode("utf-8"), usedforsecurity=False).hexdigest()
        return f"{self.stem}:{self.qid}:{self.rule}:{digest[:8]}"


@dataclass(frozen=True)
class Scheme:
    stem: str
    data: dict[str, Any]

    @property
    def subject(self) -> str:
        return str(self.data.get("metadata", {}).get("subject_code", ""))

    def questions(self) -> Iterator[dict[str, Any]]:
        yield from _walk(self.data.get("questions") or [])

    def leaves(self) -> Iterator[dict[str, Any]]:
        for question in self.questions():
            if not question.get("parts"):
                yield question


def _walk(questions: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for question in questions:
        yield question
        yield from _walk(question.get("parts") or [])


def _points(question: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (question.get("answer_points") or []) if isinstance(p, dict)]


def _text(point: dict[str, Any]) -> str:
    return str(point.get("point") or "")


def _rule_nodes(question: dict[str, Any]) -> Iterator[dict[str, Any]]:
    rule = question.get("scoring_rule")
    stack = [rule["root"]] if isinstance(rule, dict) and isinstance(rule.get("root"), dict) else []
    while stack:
        node = stack.pop()
        yield node
        stack.extend(c for c in node.get("children") or [] if isinstance(c, dict))
        if isinstance(node.get("base"), dict):
            stack.append(node["base"])


def _number(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token.lower()]


# ---------------------------------------------------------------- JSON-side rules


def _bad_glyphs(text: str, whitelist: frozenset[str] | None) -> list[str]:
    found: list[str] = []
    for char in text:
        code = ord(char)
        private = 0xE000 <= code <= 0xF8FF or code == 0xFFFD
        greek = 0x370 <= code <= 0x3FF or 0x1F00 <= code <= 0x1FFF
        if (
            private
            or char in _CONFUSABLE_GREEK
            or (greek and whitelist is not None and char not in whitelist)
        ) and char not in found:
            found.append(char)
    return found


def rule_glyph(scheme: Scheme) -> Iterator[tuple[str, str]]:
    whitelist = GREEK_WHITELIST if scheme.subject in LAUNCH_SUBJECTS else None
    for leaf in scheme.leaves():
        side = {
            "notes": [str(leaf.get("notes") or "")],
            "marking_guidance": [str(leaf.get("marking_guidance") or "")],
            "rejected_answers": [str(r) for r in leaf.get("rejected_answers") or []],
        }
        for name, strings in side.items():
            glyphs = [g for s in strings for g in _bad_glyphs(s, whitelist)]
            if glyphs:
                shown = " ".join(f"U+{ord(g):04X}" for g in dict.fromkeys(glyphs))
                yield leaf["id"], f"{name}: glyph {shown}"
        for point in _points(leaf):
            strings = [_text(point), *map(str, point.get("accept") or [])]
            glyphs = [g for s in strings for g in _bad_glyphs(s, whitelist)]
            if glyphs:
                shown = " ".join(f"U+{ord(g):04X}" for g in dict.fromkeys(glyphs))
                yield leaf["id"], f"{point.get('id')}: glyph {shown} in {_text(point)[:60]!r}"


def rule_empty_point(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        for point in _points(leaf):
            text = _text(point)
            if not _NOISE_RE.sub("", text):
                yield leaf["id"], f"{point.get('id')}: no content, only {text.strip()[:20]!r}"
                continue
            lines = [line.strip(" ;") for line in text.split("\n")]
            lines = [line for line in lines if line]
            tiny = [line for line in lines if len(line) <= 2]
            if re.search(r";\s*;", text) and len(tiny) >= 3 and 2 * len(tiny) >= len(lines):
                yield (
                    leaf["id"],
                    f"{point.get('id')}: table reduced to labels {tiny[:6]} and a ';' run",
                )


def _lone_subscript(lines: list[str]) -> str:
    """The first line that is only a digit after a line ending in an element or charge, with it."""
    for before, line in pairwise(lines):
        if _LONE_DIGIT_LINE_RE.fullmatch(line.strip()):
            tail = _LINE_TAIL_RE.sub("", before.strip())
            if _FORMULA_END_RE.search(tail):
                return f"{line.strip()!r} after {tail[-20:]!r}"
    return ""


def rule_residue(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        points = _points(leaf)
        for index, point in enumerate(points):
            text = _text(point)
            lines = [line for line in text.split("\n") if line.strip()]
            if index > 0 and len(lines) >= 2 and _DIGITS_LINE_RE.fullmatch(lines[0]):
                yield leaf["id"], f"{point.get('id')}: starts with detached digits {lines[0]!r}"
                continue
            interior = [
                line
                for i, line in enumerate(lines)
                if i > 0 and _SUBSCRIPT_LINE_RE.fullmatch(line.strip())
            ]
            if interior:
                yield leaf["id"], f"{point.get('id')}: detached subscript line {interior[0]!r}"
                continue
            if lone := _lone_subscript(lines):
                yield leaf["id"], f"{point.get('id')}: lone digit line, {lone}"
                continue
            if _EXPONENT_FLAT_RE.search(text):
                yield (
                    leaf["id"],
                    f"{point.get('id')}: power of ten without superscript in {text[:50]!r}",
                )


def rule_label_cluster(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        points = [p for p in _points(leaf) if not p.get("avp")]
        texts = [_text(p) for p in points]
        short = [t for t in texts if 0 < len(re.sub(r"[\s;]", "", t)) <= 2]
        if len(short) >= 2 and not any(_LABELLED_RE.match(t) for t in texts):
            yield (
                leaf["id"],
                f"{len(short)} one/two-character points {short[:5]}: table labels lost?",
            )
        normal = [re.sub(r"[\s;().]+", " ", t.lower()).strip() for t in texts]
        repeated = [t for t, n in Counter(normal).items() if n > 1 and t and t != "avp"]
        if repeated:
            yield leaf["id"], f"repeated point text {repeated[0][:50]!r}"


def rule_stray_start(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        points = _points(leaf)
        for index, point in enumerate(points):
            text = _text(point).strip()
            lines = [line.strip() for line in text.split("\n") if line.strip()]
            following = _text(points[index + 1]).strip() if index + 1 < len(points) else ""
            if re.match(r"[,/)]", text):
                yield leaf["id"], f"{point.get('id')}: starts with {text[0]!r}: {text[:50]!r}"
            elif re.fullmatch(r"[^\n]*\bfrom\s*:?\s*;*", text) and len(text) <= 80:
                yield leaf["id"], f"{point.get('id')}: heading only {text[:60]!r}"
            elif len(lines) > 1 and lines[0].lower() == "or":
                yield (
                    leaf["id"],
                    f"{point.get('id')}: route 'or' kept inside the point {lines[1][:40]!r}",
                )
            elif (
                len(lines) > 1
                and re.fullmatch(r"[a-z]{3,}", lines[-1])
                and re.match(r"M\d", following)
            ):
                yield (
                    leaf["id"],
                    f"{point.get('id')}: heading {lines[-1]!r} sits before {following[:2]}",
                )


def _cap_phrases(texts: Iterable[str]) -> list[int]:
    caps: list[int] = []
    for text in texts:
        for match in _ANY_FROM_RE.finditer(text):
            caps.append(_number(match.group(1) or match.group(2)))
        caps.extend(_number(m.group(1)) for m in _MAX_RE.finditer(text))
        caps.extend(_number(m.group(1)) for m in _TOTAL_OF_RE.finditer(text))
    return caps


def _guidance_sources(leaf: dict[str, Any]) -> list[str]:
    return [
        *(_text(p) for p in _points(leaf)),
        str(leaf.get("notes") or ""),
        str(leaf.get("marking_guidance") or ""),
    ]


def rule_cap_unconsumed(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        marks = int(leaf.get("marks") or 0)
        points = _points(leaf)
        phrased = [(p, _cap_phrases([_text(p)])) for p in points]
        phrased = [(p, ns) for p, ns in phrased if ns]
        # The same phrases in the notes and the marking guidance: "any two from" moved off the
        # header row, "no reference to particles = max 3".
        side_caps = {
            name: _cap_phrases([str(leaf.get(name) or "")])
            for name in ("notes", "marking_guidance")
        }
        if not phrased and not any(side_caps.values()):
            continue
        carried = {n.get("cap") for n in _rule_nodes(leaf) if n.get("cap")} | {
            leaf.get("select_count")
        }
        pool_cap = marks - sum(int(p.get("marks") or 0) for p in points if not p.get("is_optional"))
        pool_phrases = [(p, n) for p, ns in phrased if p.get("is_optional") for n in ns]
        has_pool = any(p.get("is_optional") for p in points)
        how = "scoring_rule" if leaf.get("scoring_rule") else "flat pool, no scoring_rule"
        loose: list[int] = []
        for point, ns in phrased:
            for n in ns:
                if n in carried:
                    continue
                if not point.get("is_optional") and int(point.get("marks") or 0) == n:
                    continue
                if point.get("is_optional") and len(pool_phrases) == 1 and n == pool_cap:
                    continue
                loose.append(n)
        if loose:
            yield (
                leaf["id"],
                f"cap phrase {loose} is carried by neither a point's marks nor a cap ({how})",
            )
        for name, caps in side_caps.items():
            # A phrase at or above the leaf's marks cannot bind; the flat pool of optional
            # points already stops at ``pool_cap``.
            unbound = [
                n
                for n in caps
                if n not in carried and n < marks and not (has_pool and n == pool_cap)
            ]
            if unbound:
                yield (
                    leaf["id"],
                    f"cap phrase {unbound} in {name} is carried by no cap or select_count ({how})",
                )


def rule_guidance_no_rule(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        found = [m.group(0) for s in _guidance_sources(leaf) for m in _GUIDANCE_RE.finditer(s)]
        if not found:
            continue
        kinds = {n.get("kind") for n in _rule_nodes(leaf)}
        if not (kinds & _RULE_KINDS_FOR_GUIDANCE) and not leaf.get("penalty_rules"):
            yield leaf["id"], f"{found[0]!r} in text or notes, no penalty/best/cover node"


def rule_unmarked_rows(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        points = _points(leaf)
        marks = int(leaf.get("marks") or 0)
        if marks < 2 or len(points) != 1 or leaf.get("level_descriptors"):
            continue
        text = _text(points[0])
        lines = [line for line in (ln.strip() for ln in text.split("\n")) if line.strip(" ;")]
        marked = [line for line in lines if line.endswith(";") or _BRACKET_MARK_RE.search(line)]
        if len(lines) >= marks and len(marked) < marks - 1:
            yield (
                leaf["id"],
                f"one {marks}-mark point, {len(lines)} printed lines, {len(marked)} row markers",
            )


def rule_inline_mark(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        for point in _points(leaf):
            text = _text(point)
            if match := _BRACKET_MARK_RE.search(text):
                yield leaf["id"], f"{point.get('id')}: inline {match.group(0)} in {text[:50]!r}"


def _rule_attainable(node: dict[str, Any], marks: dict[str, int]) -> int:
    kind = node.get("kind")
    if kind == "point":
        return marks.get(str(node.get("point_id")), 0)
    if kind == "penalty":
        return _rule_attainable(node["base"], marks)
    scores = [_rule_attainable(c, marks) for c in node.get("children") or []]
    if kind == "best":
        return max(scores, default=0)
    if kind == "cover":
        each = int(node.get("each") or 1)
        spare = sum(max(0, s - each) for s in scores)
        return sum(min(s, each) for s in scores) + min(int(node.get("extra") or 0), spare)
    total = sum(scores)
    cap = node.get("cap")
    return min(cap, total) if cap else total


def _available_marks(scheme: Scheme, tops: list[tuple[str, int]]) -> int:
    """Marks a candidate can earn.

    Every top-level question counts, and the best ``answer_count`` of each optional section.
    ``tops`` is a list, not a dict: a repeated id must not drop a question's marks from the
    total (the repeated id is its own hit); only ``paper_selection`` maps by id.
    """
    selection = scheme.data.get("paper_selection")
    by_id = dict(tops)
    total = sum(marks for _, marks in tops)
    for section in (selection or {}).get("optional_sections") or []:
        ids = [i for i in section.get("question_ids") or [] if i in by_id]
        best = sorted((by_id[i] for i in ids), reverse=True)[
            : int(section.get("answer_count") or 0)
        ]
        total += sum(best) - sum(by_id[i] for i in ids)
    return total


def rule_structure(scheme: Scheme) -> Iterator[tuple[str, str]]:
    ids = Counter(str(q.get("id")) for q in scheme.questions())
    for qid, count in ids.items():
        if count > 1:
            yield qid, f"question id used {count} times"
    leaves = list(scheme.leaves())
    if not leaves:
        # Nothing to mark against is the worst structure defect there is, and no leaf rule sees it.
        declared = scheme.data.get("metadata", {}).get("maximum_mark")
        yield "", f"scheme has no questions (maximum_mark is {declared})"
        return
    for leaf in leaves:
        marks = int(leaf.get("marks") or 0)
        if marks <= 0:
            yield leaf["id"], f"leaf carries {marks} marks"
        rule = leaf.get("scoring_rule")
        if isinstance(rule, dict) and isinstance(rule.get("root"), dict):
            point_marks = {str(p.get("id")): int(p.get("marks") or 0) for p in _points(leaf)}
            reach = _rule_attainable(rule["root"], point_marks)
            if reach < marks:
                yield leaf["id"], f"rule reaches {reach} of the leaf's {marks} marks"
    tops = [
        (
            str(q.get("id")),
            sum(int(leaf.get("marks") or 0) for leaf in _walk([q]) if not leaf.get("parts")),
        )
        for q in scheme.data.get("questions") or []
    ]
    declared = scheme.data.get("metadata", {}).get("maximum_mark")
    if tops and isinstance(declared, int):
        available = _available_marks(scheme, tops)
        if available != declared:
            yield "", f"leaf marks give {available}, metadata maximum_mark is {declared}"


_CONTENT_KEYS = (
    "answer_points",
    "mcq_answer",
    "level_descriptors",
    "indicative_content",
    "drawing_criteria",
    "plot_requirements",
    "reading_criteria",
    "writing_criteria",
)


def rule_empty_leaf(scheme: Scheme) -> Iterator[tuple[str, str]]:
    for leaf in scheme.leaves():
        if not any(leaf.get(key) for key in _CONTENT_KEYS):
            yield leaf["id"], "leaf has nothing to mark against"


@dataclass(frozen=True)
class Rule:
    code: str
    name: str
    check: Callable[[Scheme], Iterator[tuple[str, str]]]
    launch_only: bool = False

    @property
    def label(self) -> str:
        return f"{self.code} {self.name}"


RULES: tuple[Rule, ...] = (
    Rule("S2", "glyph", rule_glyph),
    Rule("S3", "empty_point", rule_empty_point),
    Rule("S4", "residue", rule_residue, launch_only=True),
    Rule("S5", "label_cluster", rule_label_cluster, launch_only=True),
    Rule("S6", "stray_start", rule_stray_start),
    Rule("S7", "cap_unconsumed", rule_cap_unconsumed, launch_only=True),
    Rule("S8", "guidance_no_rule", rule_guidance_no_rule),
    Rule("S11", "unmarked_rows", rule_unmarked_rows, launch_only=True),
    Rule("S12", "structure", rule_structure),
    Rule("S12b", "empty_leaf", rule_empty_leaf, launch_only=True),
    Rule("C11", "inline_mark", rule_inline_mark, launch_only=True),
)


def _rules_for(subject: str, rules: frozenset[str] | None, all_subjects: bool) -> list[Rule]:
    """The JSON-side rules that run on a scheme of this subject."""
    return [
        rule
        for rule in RULES
        if (rules is None or rule.code in rules)
        and not (rule.launch_only and not all_subjects and subject not in LAUNCH_SUBJECTS)
    ]


def scan_scheme(
    stem: str,
    data: dict[str, Any],
    *,
    rules: frozenset[str] | None = None,
    all_subjects: bool = False,
) -> list[Hit]:
    """Every JSON-side hit for one scheme, sorted."""
    scheme = Scheme(stem, data)
    hits: list[Hit] = []
    for rule in _rules_for(scheme.subject, rules, all_subjects):
        hits.extend(Hit(stem, qid, rule.label, detail) for qid, detail in rule.check(scheme))
    return sorted(hits)


# ---------------------------------------------------------------- PDF-side rules


def pua_glyph_pages(pages: Iterable[list[dict[str, Any]]]) -> dict[int, Counter[str]]:
    """Private-use glyphs from a non-Symbol font, per 1-based page: ``{page: {"Font U+F050": n}}``.

    ``pages`` is each page's pdfplumber ``chars``. The Symbol font also prints private-use
    code points, but the parser maps those; Wingdings, Wingdings 2 and ZapfDingbats are the
    ones it used to misread as Greek letters or drop.
    """
    found: dict[int, Counter[str]] = {}
    for number, chars in enumerate(pages, start=1):
        for char in chars:
            code = ord(str(char.get("text") or " ")[0])
            font = str(char.get("fontname") or "")
            blank = code == 0xF020  # the space of a symbol font
            if blank or not 0xE000 <= code <= 0xF8FF:
                continue
            if any(f in font.lower() for f in _NON_SYMBOL_PUA_FONTS):
                found.setdefault(number, Counter())[f"{font.split('+')[-1]} U+{code:04X}"] += 1
    return found


def _json_marks(data: dict[str, Any]) -> int:
    return sum(
        sum(_text(p).count(c) for c in _TICK_CROSS)
        for q in _walk(data.get("questions") or [])
        for p in _points(q)
    )


def scan_pdf(stem: str, data: dict[str, Any], pdf: Path) -> list[Hit]:
    """The PDF-side hits for one scheme (needs ``pdfplumber``)."""
    import pdfplumber  # only the PDF-side rules need it

    hits: list[Hit] = []
    with pdfplumber.open(pdf) as document:
        page_chars = [page.chars for page in document.pages]
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    glyphs = pua_glyph_pages(page_chars)
    total = sum(sum(c.values()) for c in glyphs.values())
    if total and _json_marks(data) < total:
        where = "; ".join(f"p{n}: {dict(c)}" for n, c in sorted(glyphs.items()))
        hits.append(
            Hit(
                stem,
                "",
                "S1 pua_glyph",
                f"{total} Wingdings-type glyphs in the PDF, {_json_marks(data)} tick/cross "
                f"marks in the JSON ({where})",
            )
        )
    cover = re.search(
        r"Maximum\s+Mark\s*:?\s*(\d+)", "\n".join(text.split("\n")[:60]), re.IGNORECASE
    )
    declared = data.get("metadata", {}).get("maximum_mark")
    if cover and isinstance(declared, int) and int(cover.group(1)) != declared:
        hits.append(
            Hit(
                stem,
                "",
                "S12 cover_max",
                f"PDF cover prints {cover.group(1)}, metadata maximum_mark is {declared}",
            )
        )
    box = re.search(r"general\s+(?:points|guidance)", text, re.IGNORECASE)
    if box and not any(q.get("marking_guidance") for q in _walk(data.get("questions") or [])):
        hits.append(
            Hit(
                stem,
                "",
                "S10 general_box",
                "PDF prints a general-guidance box, no leaf carries marking_guidance",
            )
        )
    return hits


# ---------------------------------------------------------------- driver


def _scheme_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        files.extend(sorted(path.rglob("*.json")) if path.is_dir() else [path])
    return files


def _load_baseline(path: Path | None) -> set[str]:
    if path is None:
        return set()
    keys = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(keys, list):
        raise TypeError("expected a JSON list of keys")
    return {str(k) for k in keys}


_PDF_LABELS = ("S1 pua_glyph", "S12 cover_max", "S10 general_box")


def _stale_baseline(
    baseline: set[str],
    hits: list[Hit],
    scanned: dict[str, str],
    wanted: frozenset[str] | None,
    *,
    with_pdf: bool,
    all_subjects: bool,
) -> list[str]:
    """Baseline entries for a scheme and a rule this run covered that no hit matches any more.

    ``scanned`` maps a scheme stem to its subject: a 0610/5070-only rule did not run on a 0580
    scheme without ``--all-subjects``, so a baseline built with it is not stale for that scheme.
    """
    labels = {r.label: r for r in RULES}
    live = {h.key for h in hits}
    stale = []
    for key in sorted(baseline - live):
        stem, _, rest = key.partition(":")
        label = rest.split(":")[1] if len(rest.split(":")) > 1 else ""
        if stem not in scanned or (wanted is not None and label.split()[0] not in wanted):
            continue
        if label in _PDF_LABELS:
            ran = with_pdf
        elif label in labels:
            rule = labels[label]
            ran = all_subjects or not rule.launch_only or scanned[stem] in LAUNCH_SUBJECTS
        else:
            ran = False
        if ran:
            stale.append(key)
    return stale


#: Rule codes only the PDF-side rules carry (``S12`` is both: a JSON check and ``cover_max``).
PDF_ONLY_CODES = ("S1", "S10")


def _parse_rules(raw: str | None) -> frozenset[str] | None:
    """``--rules`` as canonical codes; a stray space is dropped, a code that is not one raises."""
    if raw is None:
        return None
    known = {code.lower(): code for code in [*(r.code for r in RULES), *PDF_ONLY_CODES]}
    names = [name.strip() for name in raw.split(",") if name.strip()]
    listing = ", ".join(sorted(known.values()))
    if not names:
        raise ValueError(f"--rules names no rule (known: {listing})")
    unknown = [name for name in names if name.lower() not in known]
    if unknown:
        raise ValueError(f"unknown rule code(s) {', '.join(unknown)} (known: {listing})")
    return frozenset(known[name.lower()] for name in names)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("paths", nargs="*", type=Path, help="scheme JSON files or directories")
    parser.add_argument(
        "--pdf-dir", type=Path, help="directory of <stem>.pdf for the PDF-side rules"
    )
    parser.add_argument("--rules", help="comma-separated rule codes (default: every rule)")
    parser.add_argument(
        "--require-pdf",
        action="store_true",
        help="exit 2 when a scheme has no PDF in --pdf-dir (S1 is the only check for lost ticks)",
    )
    parser.add_argument(
        "--all-subjects", action="store_true", help="run 0610/5070-only rules on every subject"
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="JSON list of 'stem:qid:rule:digest' keys already dispositioned (--json has them)",
    )
    parser.add_argument("--json", dest="json_out", type=Path, help="write every hit as JSON here")
    parser.add_argument("--list-rules", action="store_true")
    args = parser.parse_args(argv)
    if args.list_rules:
        for rule in RULES:
            note = "  (0610/5070 only unless --all-subjects)" if rule.launch_only else ""
            print(f"{rule.label}{note}")
        print("S1 pua_glyph / S12 cover_max / S10 general_box  (--pdf-dir)")
        return 0
    if not args.paths:
        parser.error("give at least one scheme file or directory")
    try:
        wanted = _parse_rules(args.rules)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if wanted and wanted & set(PDF_ONLY_CODES) and args.pdf_dir is None:
        print(f"error: {sorted(wanted & set(PDF_ONLY_CODES))} need --pdf-dir", file=sys.stderr)
        return 2
    if args.require_pdf and args.pdf_dir is None:
        print("error: --require-pdf needs --pdf-dir", file=sys.stderr)
        return 2
    missing = [str(p) for p in args.paths if not p.exists()]
    if missing:
        print(f"error: path does not exist: {', '.join(missing)}", file=sys.stderr)
        return 2
    if args.pdf_dir is not None and not args.pdf_dir.is_dir():
        print(f"error: --pdf-dir is not a directory: {args.pdf_dir}", file=sys.stderr)
        return 2
    try:
        baseline = _load_baseline(args.baseline)
    except (OSError, ValueError, TypeError) as error:
        print(f"error: --baseline cannot be read: {error}", file=sys.stderr)
        return 2
    files = _scheme_files(args.paths)
    hits: list[Hit] = []
    leaves = 0
    skipped: list[str] = []
    no_pdf: list[str] = []
    scanned: dict[str, str] = {}
    errors: list[str] = []
    n_scanned = 0
    ran_rules = False
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:  # JSONDecodeError and UnicodeDecodeError
            errors.append(f"{file.name} cannot be read: {error}")
            continue
        has_questions = isinstance(data, dict) and isinstance(data.get("questions"), list)
        if not isinstance(data, dict) or not (has_questions or "metadata" in data):
            skipped.append(file.name)  # a manifest or another side file: no metadata, no questions
            continue
        if not has_questions:
            # A scheme that lost its question list is the defect, not a side file to skip.
            errors.append(f"{file.name} has metadata but no list of questions")
            continue
        try:
            scheme = Scheme(file.stem, data)
            count = sum(1 for _ in scheme.leaves())
            found = scan_scheme(file.stem, data, rules=wanted, all_subjects=args.all_subjects)
            pdf = args.pdf_dir / f"{file.stem}.pdf" if args.pdf_dir else None
            pdf_hits: list[Hit] = []
            if pdf is not None and pdf.exists():
                pdf_hits = [
                    h
                    for h in scan_pdf(file.stem, data, pdf)
                    if wanted is None or h.rule.split()[0] in wanted
                ]
        except Exception as error:  # a crash is exit 2, not a verdict (and not a traceback)
            errors.append(f"{file.name}: {type(error).__name__}: {error}")
            continue
        scanned[file.stem] = scheme.subject
        n_scanned += 1
        leaves += count
        if not count and wanted is not None and "S12" not in wanted:
            errors.append(f"{file.name} has no questions, and S12 (the rule that says so) is off")
        if _rules_for(scheme.subject, wanted, args.all_subjects):
            ran_rules = True
        if pdf is not None and not pdf.exists():
            no_pdf.append(file.stem)
        elif pdf is not None and (wanted is None or wanted & {*PDF_ONLY_CODES, "S12"}):
            ran_rules = True
        hits.extend([*found, *pdf_hits])
    if n_scanned and wanted is not None and not ran_rules:
        errors.append(
            f"--rules {','.join(sorted(wanted))} ran on no scheme "
            "(S4, S5, S7, S11, S12b and C11 are 0610/5070 only unless --all-subjects)"
        )
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if len(files) == len(skipped):
        print(
            f"error: no schemes found under {', '.join(map(str, args.paths))} "
            f"({len(skipped)} JSON files skipped as not schemes): nothing was checked",
            file=sys.stderr,
        )
        return 2
    open_hits = [h for h in hits if h.key not in baseline]
    stale = _stale_baseline(
        baseline,
        hits,
        scanned,
        wanted,
        with_pdf=args.pdf_dir is not None,
        all_subjects=args.all_subjects,
    )
    for hit in open_hits:
        print(f"{hit.stem}\t{hit.qid or '-'}\t{hit.rule}\t{hit.detail}")
    by_rule = Counter(h.rule for h in open_hits)
    if skipped:
        print(
            f"skipped {len(skipped)} JSON files that are not schemes: {skipped[:5]}",
            file=sys.stderr,
        )
    if stale:
        print(
            f"{len(stale)} stale baseline entries (nothing hits them any more): {stale[:10]}",
            file=sys.stderr,
        )
    if no_pdf:
        print(
            f"no PDF for {len(no_pdf)} schemes (PDF rules not run): {no_pdf[:5]}", file=sys.stderr
        )
        if args.require_pdf:
            print(
                "error: --require-pdf: the PDF-side rules were not run on all of them",
                file=sys.stderr,
            )
    print(
        f"scanned {n_scanned} schemes, {leaves} leaves: {len(open_hits)} hits "
        f"({len(hits) - len(open_hits)} baselined) in {len({h.stem for h in open_hits})} schemes; "
        + ", ".join(f"{rule} {n}" for rule, n in sorted(by_rule.items())),
        file=sys.stderr,
    )
    if args.json_out:
        rows = [{**asdict(h), "key": h.key, "baselined": h.key in baseline} for h in hits]
        args.json_out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    if errors or (no_pdf and args.require_pdf):
        return 2
    return 1 if open_hits else 0


if __name__ == "__main__":
    sys.exit(main())
