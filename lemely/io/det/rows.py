"""Theory row state machine: builds nested ``Question`` objects from table rows.

Accuracy fixes compared to the original monolithic implementation:

1. **Mark-type notation** — uses ``parse_marks_cell`` so "B1"/"C1"/"A1" cells
   are correctly read as integer marks with ``math_mark_type`` populated.

2. **EITHER/OR sticky branching** — once a standalone OR row is seen, ALL
   subsequent answer points in the same question are tagged ``is_alternative=True``
   (not just the next one).  ``flush()`` sums only the primary (non-alternative)
   branch for the question's ``marks`` field, which keeps pydantic's
   ``validate_mark_point_sum`` happy.

3. **Zero Q-number guard** — Q-cells whose leading digit is ``0`` are rejected
   (no CAIE question is numbered 0), preventing truth-table values from being
   parsed as question numbers.

4. **Structural EITHER marker** — "EITHER" appearing as the answer on a Q-number
   row is treated as a structural bracket (signals q_row_had_answer so flush()
   recounts marks from the primary branch) but is NOT added as an AnswerPoint.

5. **math_mark_type** — propagated onto every AnswerPoint when the marks cell
   carries a type letter, improving transparency.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import structlog

from lemely.core.loose_schemas import AnswerPoint, MathMarkType, Question, QuestionType
from lemely.core.scoring_rules import ScoringRule, attainable, validate_scoring_rule
from lemely.io.det import routes as _routes
from lemely.io.det.ideas import (
    Ambiguous,
    split_ideas,
    split_ladders,
    split_numbered_sections,
    split_plan,
    split_routes,
    split_sections,
)
from lemely.io.det.marks import extract_trailing_mark_code, parse_marks_cell
from lemely.io.det.refusals import (
    GUIDANCE_RULE,
    LOCAL_MAX,
    OTHER,
    PLANNING_ROUTES,
    TABLE_CELLS,
    UNMARKED_ROWS,
    StructureRefusal,
)
from lemely.io.det.tables import strip_trailing_mark_marker
from lemely.runtime.errors import ParseError, SchemeStructureRefused

if TYPE_CHECKING:
    from collections.abc import Mapping

    from lemely.io.det.columns import ColumnLayout

log = structlog.get_logger(__name__)

# Question-number column patterns (split-row / legacy format)
_LEVEL_2_RE = re.compile(r"^\([a-z]\)$")  # "(a)", "(b)"
_LEVEL_3_RE = re.compile(r"^\([ivx]+\)$")  # "(i)", "(ii)", "(iv)"

# Compound Q-number: digit prefix + zero or more parenthesised sub-parts
# Matches "1", "1(a)", "2(a)(i)", "1(g)(ii)" but rejects leading-zero (e.g. "0")
_COMPOUND_Q_RE = re.compile(r"^([1-9]\d*)((?:\([a-z]+\))*)$")

# ParseError triggers
_LEVEL_DESCRIPTOR_Q_RE = re.compile(r"^[Ll]evel\s+\d+$")
_BAND_LANGUAGE_RE = re.compile(r"descriptors|marks\s+available|AO\d", re.IGNORECASE)
_INDICATIVE_CONTENT_RE = re.compile(r"indicative\s+content", re.IGNORECASE)

#: Ends the answer cell of a row whose answer spans several printed columns (an answer grid) or
#: that continues an embedded answer table. STX and ETX never occur in extracted text and, unlike
#: the other control characters, are not whitespace, so no ``strip`` in between removes them.
#: Only ``strict_science_shapes`` subjects add it, and ``build_questions`` strips it again.
GRID_MARK = "\x02GRID\x03"

# A tick, a cross, or a glyph the font map could not read, inside answer text (class C1).
_TICK_GLYPH_RE = re.compile("[\u2713\u2714\u2717\u2718\u03a0\u039f\u03a1\ue000-\uf8ff\ufffd]")
# Guidance that states a penalty or an exclusion; det never emits those nodes (class C5).
_GUIDANCE_RULE_RE = re.compile(
    r"\beach\s+additional\b|\bnot\s+(?:awarded\s+)?in\s+combination\b|\bonly\s+once\b"
    r"|\bno\s+more\s+than\b",
    re.IGNORECASE,
)
# A line that is only a sub/superscript or a stray number, not a printed row (class C7).
_LONE_NUMBER_LINE_RE = re.compile(r"[\d\s+\-\u2013\u2212^()]{1,3}")


def make_id(labels: list[str]) -> str:
    """Build a hierarchical question ID from the raw label stack.

    Examples::

        ["1"]               → "1"
        ["1", "(a)"]        → "1a"
        ["1", "(a)", "(i)"] → "1a_i"
    """
    result = ""
    for i, lbl in enumerate(labels):
        raw = re.sub(r"[()]", "", lbl)
        if i == 0:
            result = raw
        elif i == 1:
            result += raw
        else:
            result += "_" + raw
    return result


def decompose_compound_q(q_cell: str) -> list[str] | None:
    """Parse a compound Q-number into its component labels.

    Returns ``None`` for cells that don't match (no digit prefix, starts
    with 0, or purely parenthesised labels like "(a)").

    Examples::

        "1"        → ["1"]
        "1(a)"     → ["1", "(a)"]
        "2(a)(i)"  → ["2", "(a)", "(i)"]
        "0"        → None  (zero is never a valid CAIE Q-number)
        "(a)"      → None  (no digit prefix — handled by level patterns)
    """
    m = _COMPOUND_Q_RE.match(q_cell)
    if not m:
        return None
    parts: list[str] = [m.group(1)]
    for sub in re.findall(r"\([a-z]+\)", m.group(2)):
        parts.append(sub)
    return parts


# #112 — CAIE's alternative-branch markers, as they actually reach the parser.
#
# The detector this replaces fired only when the answer cell EQUALLED "OR"/
# "EITHER", or STARTED with the marker plus a SPACE. pdfplumber returns the
# marker and the following working in ONE cell separated by a NEWLINE, so
# neither branch matched and mutually exclusive routes were summed.
#
# The rule is "a line consisting solely of a marker", and the line-alone
# requirement is what makes it safe. CAIE also writes "accept either form" as an
# INLINE or — `0625_s22_ms_33` carries "4000 / 10 OR 4000 / 9.8" inside ONE mark
# point. Treating that as a branch marker would split a single point in half and
# drop half its text, trading an overcount for a silent loss.
_ALT_MARKER_LINE_RE = re.compile(
    r"^[ \t]*(OR|EITHER|ALTERNATIVELY|ALTERNATIVE)[ \t]*[:.]?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def split_on_alternative_marker(text: str) -> tuple[str, str, str] | None:
    """Split an answer cell on a line that is solely an alternative marker.

    Returns ``(before, after, MARKER)`` or ``None`` when there is no such line.

    ``before`` is kept deliberately: when the marker sits mid-cell — an operator
    fragment from the previous row precedes it, as in `0606_s23_ms_12` leaf 33b —
    that text belongs to the PRIMARY branch. Discarding it would trade #112's
    overcount for an undercount, which is not an improvement.

    ``EITHER`` opens the FIRST route, not the alternative; ``OR`` and
    ``ALTERNATIVE`` open the second. The caller uses the returned marker to tell
    them apart.
    """
    m = _ALT_MARKER_LINE_RE.search(text)
    if m is None:
        return None
    return text[: m.start()].strip(), text[m.end() :].strip(), m.group(1).upper()


def _prune_phantom_leaves(
    questions: list[Question], keep: frozenset[str] = frozenset()
) -> list[Question]:
    """Drop TOP-LEVEL leaf questions carrying neither marks nor answer points (#110).

    A data-table line beginning with a number — a stem-and-leaf row, a frequency
    table, a list of readings — is decomposed as a new **top-level** question.
    #136 mechanism (C) already stops those rows minting a mark, which leaves
    them as empty shells: no marks, no points, and an id that collides with the
    real question of the same number, silently collapsing two leaves into one
    under DA6's ``(paper_id, question_id)`` identity.

    **This is not deduping and not renumbering**, both of which would invent
    question identity rather than read it (see the #110 note in the main loop).
    It removes nodes with no content: a leaf with no marks and no points
    contributes nothing to any total, cannot be matched against a candidate's
    answer, and cannot be marked.

    Deliberately narrow in two ways, both learned from a test that caught the
    wider rule doing harm:

    * **Top level only.** A labelled sub-part like ``1(b)`` is structure the
      paper printed, and is kept even when empty. Only a bare top-level number
      can be the data-table artefact this targets.
    * **Both conditions required.** A question whose tariff was read off the
      page is real even if its answer text failed to parse; dropping it would
      silently shrink the paper.

    A question named in *keep* stays: it is the parent of a leaf that was refused and
    left out, and the leaf is spliced back under it.
    """
    return [
        q for q in questions if q.id in keep or q.parts or (q.marks or 0) or (q.answer_points or [])
    ]


def split_multi_idea_points(
    question: Question,
    points: list[AnswerPoint],
    folded: set[int],
    *,
    sections: bool = False,
    keep_whole: bool = False,
    strict: bool = False,
) -> list[AnswerPoint]:
    """Replace each multi-idea point with one point per creditable idea.

    A point is awarded all or nothing, so "oxygen ; energy ; muscle ; lactic
    acid ; carbon dioxide ;" beside a 5 must be five 1-mark points
    (`0610_m19_ms_32` 2(a)), and "any three from:" over five ideas must be a
    pool of five ``is_optional`` 1-mark points. The pool's cap is not stored
    here: :func:`lemely.core.point_groups.group_points` derives it as what the
    question's tariff has left after its independent points, which is exactly
    the pool's stated N when the leaf holds one pool and no alternatives. Any
    other shape cannot be capped correctly by that rule, so it is rejected.

    Only bare integer tariffs are split. A mark code ("B2", "M1") already
    names one creditable step. *folded* holds the indexes of points that
    absorbed unmarked rows; one of those that cannot be split is a
    whole-answer tariff with no way to attribute it, and is rejected too.

    With *sections*, a leaf whose only point cannot be split that way but is
    a cell of capped sections, graded ladders or a numbered planning scheme
    gets its ideas as points and a ``scoring_rule`` (see
    :func:`_split_sectioned_point`). A cell that splits plainly carries no rule.

    With *keep_whole*, a point that cannot be split stays one point of its tariff, and so does
    every point of a leaf whose pools cannot be capped together, instead of refusing the leaf
    (the way the published 0580 and 0625 schemes read; see ``SubjectProfile``).

    With *strict* (``strict_science_shapes``), a bare multi-mark point over as many printed rows
    as marks and no marker per row is refused as ``unmarked_rows``, a refusal in place of the
    ParseError of a tariff over several rows, and :func:`split_ideas` also refuses the shapes it
    would otherwise split wrong (a cap stated twice, a heading read as an idea).
    """
    out: list[AnswerPoint] = []
    pools = 0
    for index, point in enumerate(points):
        ideas = None
        splittable = (
            point.marks > 1
            and point.math_mark_type is None
            and not point.marks_defaulted
            and not point.is_alternative
        )
        if splittable:
            try:
                ideas = split_ideas(point.point, point.marks, strict=strict)
            except Ambiguous as exc:
                if sections and len(points) == 1:
                    sectioned = _split_sectioned_point(question, point)
                    if sectioned is not None:
                        return sectioned
                if not keep_whole:
                    raise SchemeStructureRefused(
                        f"Question {question.id}: a {point.marks}-mark point lists several "
                        f"creditable ideas that cannot be marked separately ({exc})",
                        reason=exc.reason,
                    ) from exc
        if ideas is None:
            if index in folded:
                if strict:
                    raise SchemeStructureRefused(
                        f"Question {question.id}: a {point.marks}-mark tariff covers several "
                        "rows with no mark printed beside any idea",
                        reason=UNMARKED_ROWS,
                    )
                raise ParseError(
                    f"Question {question.id}: a {point.marks}-mark tariff covers several "
                    "rows with no mark printed beside any idea"
                )
            if strict and splittable and _printed_rows(point.point) >= point.marks:
                raise SchemeStructureRefused(
                    f"Question {question.id}: a {point.marks}-mark point over "
                    f"{_printed_rows(point.point)} printed rows with no mark beside any row",
                    reason=UNMARKED_ROWS,
                )
            out.append(point)
            continue
        pools += any(idea.pooled for idea in ideas)
        out.extend(
            point.model_copy(
                update={"point": idea.text, "marks": idea.marks, "is_optional": idea.pooled}
            )
            for idea in ideas
        )
    if pools:
        printed = sum(p.marks for p in points if not p.is_alternative)
        if (
            pools > 1
            or any(p.is_alternative for p in points)
            or (question.marks or printed) != printed
        ):
            if not keep_whole:
                raise SchemeStructureRefused(
                    f'Question {question.id}: an "any N from" pool beside another pool, an '
                    "alternative or an unmatched tariff cannot be capped correctly",
                    reason=LOCAL_MAX,
                )
            out = list(points)
    return [p.model_copy(update={"id": f"p{n}"}) for n, p in enumerate(out, start=1)]


# Printed in bold or underline as scheme notation, not as words the answer must contain.
_EMPHASIS_NOTATION = frozenset(
    {"and", "or", "ora", "aw", "avp", "ecf", "owtte", "cao", "not", "ignore", "reject", "allow"}
)


def _is_required_word(run: str) -> bool:
    """True when an emphasised run is a word; a label ("M1", "E", "3") or notation ("OR") is not."""
    letters = sum(c.isalpha() for c in run)
    return letters >= 3 and run.strip().lower() not in _EMPHASIS_NOTATION


def _starts_a_word(text: str, run: str) -> bool:
    """True when *run* occurs in *text* at the start of a word ("ate" is not in "nitrate")."""
    return re.search(rf"(?<!\w){re.escape(run)}", text) is not None


def _with_required_words(points: list[AnswerPoint]) -> list[AnswerPoint]:
    """*points* with the emphasised runs of their own row as ``underlined_required``.

    A point is first built holding every run its row printed (``make_point``); the points one
    row was split into share that list. A run is kept only where it starts a word, and only in the
    one point of its row that holds it: the extraction cannot say which of two ideas an
    underline was printed in, and a word the answer is not required to contain under-credits.
    """
    groups: dict[int, list[int]] = {}
    for index, point in enumerate(points):
        if point.underlined_required:
            groups.setdefault(id(point.underlined_required), []).append(index)
    words: dict[int, list[str]] = {index: [] for group in groups.values() for index in group}
    for group in groups.values():
        for run in dict.fromkeys(points[group[0]].underlined_required):
            holders = [i for i in group if _starts_a_word(points[i].point, run)]
            if len(holders) == 1 and _is_required_word(run):
                words[holders[0]].append(run)
    return [
        point.model_copy(update={"underlined_required": words[index]}) if index in words else point
        for index, point in enumerate(points)
    ]


def _refuse_unreadable_shapes(leaf: Question, points: list[AnswerPoint], *, grid: bool) -> None:
    """Refuse a leaf whose cells sit in a grid or carry a tick (classes C1 and C2)."""
    if grid:
        raise SchemeStructureRefused(
            f"Question {leaf.id}: the answer is a grid whose cells sit in rows and columns",
            reason=TABLE_CELLS,
        )
    if any(_TICK_GLYPH_RE.search(p.point) for p in points):
        raise SchemeStructureRefused(
            f"Question {leaf.id}: the answer holds a tick, a cross or a glyph read from a table",
            reason=TABLE_CELLS,
        )


def _refuse_empty_points(leaf: Question) -> None:
    """Refuse a leaf with a point that has no letter or digit: there is nothing to mark against.

    A labelled diagram prints one ";" per mark and nothing else (`0610_s25_ms_32` 5a ";;;" beside
    "one mark for each correct label"); the point could never match an answer.
    """
    if any(not any(ch.isalnum() for ch in p.point) for p in leaf.answer_points):
        raise SchemeStructureRefused(
            f"Question {leaf.id}: a point holds no letter or digit, only its mark separators",
            reason=OTHER,
        )


def _refuse_unencodable_guidance(leaf: Question, points: list[AnswerPoint]) -> None:
    """Refuse a leaf whose points or guidance state a penalty or an exclusion (class C5).

    The parser never emits a penalty or an exclusion node, so the statement would be text only.
    A "no more than" is left alone when the leaf has a rule: that is how a cap reads.
    """
    text = "\n".join([*(p.point for p in points), leaf.notes or ""])
    for found in _GUIDANCE_RULE_RE.finditer(text):
        if leaf.scoring_rule is not None and found.group(0).lower().startswith("no more"):
            continue
        raise SchemeStructureRefused(
            f'Question {leaf.id}: the guidance states a penalty or exclusion ("{found.group(0)}")',
            reason=GUIDANCE_RULE,
        )


def _is_row_label(cell: str) -> bool:
    """A word label printed in the question column of a continuation row ("Test 1")."""
    return len(cell) <= 60 and cell[:1].isalpha() and sum(c.isalpha() for c in cell) >= 3


def _printed_rows(text: str) -> int:
    """How many printed rows or lines *text* holds, not counting a stray sub/superscript line."""
    return sum(
        1
        for line in text.splitlines()
        if line.strip() and not _LONE_NUMBER_LINE_RE.fullmatch(line.strip())
    )


def _split_sectioned_point(question: Question, point: AnswerPoint) -> list[AnswerPoint] | None:
    """Points and rule for capped sections, whole routes or graded ladders, else ``None``."""
    if (
        point.marks < 2
        or point.math_mark_type is not None
        or point.marks_defaulted
        or point.is_alternative
    ):
        return None
    out: list[AnswerPoint] = []

    def node(text: str, marks: int) -> dict[str, object]:
        point_id = f"p{len(out) + 1}"
        update = {"id": point_id, "point": text, "marks": marks, "is_optional": False}
        out.append(point.model_copy(update=update))
        return {"kind": "point", "point_id": point_id}

    children: list[dict[str, object]] = []
    root: dict[str, object]
    sections = (
        split_plan(point.point, point.marks)
        or split_sections(point.point, point.marks)
        or split_numbered_sections(point.point, point.marks)
    )
    routes = None if sections else split_routes(point.point, point.marks)
    if sections is not None:
        for cap, ideas in sections:
            nodes = [node(idea.text, idea.marks) for idea in ideas]
            if cap is None:
                children.extend(nodes)
            else:
                children.append({"kind": "sum", "cap": cap, "children": nodes})
        root = {"kind": "sum", "cap": point.marks, "children": children}
    elif routes is not None:
        root = {
            "kind": "best",
            "children": [
                {"kind": "sum", "children": [node(i.text, i.marks) for i in route]}
                for route in routes
            ],
        }
    else:
        ladders = split_ladders(point.point, point.marks)
        if ladders is None:
            return None
        for unit in ladders:
            nodes = [node(idea.text, idea.marks) for idea in unit]
            children.append(nodes[0] if len(nodes) == 1 else {"kind": "best", "children": nodes})
        root = children[0] if len(children) == 1 else {"kind": "sum", "children": children}
    rule = ScoringRule.model_validate({"version": 1, "root": root})
    point_marks = {p.id: p.marks for p in out}
    try:
        validate_scoring_rule(rule, point_marks, maximum_marks=point.marks)
    except ValueError as exc:
        raise SchemeStructureRefused(
            f"Question {question.id}: capped sections or graded steps cannot be scored ({exc})",
            reason=OTHER,
        ) from exc
    question.scoring_rule = rule
    return out


def build_questions(
    rows: list[list[str | None]],
    layout: ColumnLayout,
    max_mark: int = 40,
    header_keywords: frozenset[str] | None = None,
    marks_column_known: bool = False,
    emit_scoring_rules: bool = False,
    refusals: list[StructureRefusal] | None = None,
    keep_multi_idea_points_whole: bool = False,
    strict_shapes: bool = False,
    strip_mark_markers: bool = False,
    emphasis: Mapping[str, tuple[str, ...]] | None = None,
) -> list[Question]:
    """Row-by-row state machine that builds nested :class:`Question` objects.

    This is the core theory-paper parser.  See module docstring for a summary
    of accuracy improvements over the previous implementation.

    Args:
        rows: Merged table rows (after header filtering and grid rejection).
        layout: Column indices from :func:`~lemely.io.det.columns.detect_columns`.
        max_mark: Upper bound for ``parse_marks_cell``; avoids false positives.
        header_keywords: Optional extra set of words to filter remaining header
            rows inline (in addition to the pre-filtering already done upstream).
        marks_column_known: True when every row's marks cell was located from
            the table's printed header. A question row printing a bare
            multi-mark total ("21", not "B1") then states the tariff for the
            WHOLE answer, so an unmarked text row below it continues the
            previous point instead of minting a 1-mark point. `5070_s19_ms_31`
            question 2 prints 21 beside its first row and nothing beside the
            next four; minting 1 for each parsed the paper to 45 against 40.

            The joined text is then split back into the ideas it prints a
            mark for (:func:`split_multi_idea_points`), because a point is
            awarded all or nothing; a joined point that cannot be split
            rejects the scheme.

            Narrow on purpose. Where marks are printed row by row (a 1-mark
            first row, or a mark code), an unmarked row is a dropped cell and
            the 1-mark default stays: `0625_s20_ms_52` question 4 lists seven
            numbered points and the last one's cell is empty.
        emit_scoring_rules: Give a leaf whose points are not additive (a
            compensation ladder, an alternative route) an explicit
            ``scoring_rule``; see :mod:`lemely.io.det.routes`. Off, such a
            leaf is parsed as before.
        refusals: Collects a leaf refused for its structure instead of raising
            :class:`~lemely.runtime.errors.SchemeStructureRefused`. The leaf is left
            out of the tree (its parent stays) and described once here; the rest of
            its rows are read as its text, never as questions. ``None`` raises.
        keep_multi_idea_points_whole: A multi-mark point that cannot be split into
            creditable ideas stays one point of its tariff instead of being refused
            (:func:`split_multi_idea_points`); set from the subject profile.
        strict_shapes: Refuse a leaf whose shape is read silently wrong (see
            ``SubjectProfile.strict_science_shapes``) and read the guidance printed beside
            every row of a leaf, not only beside its label.
        strip_mark_markers: Drop the "(n)" a scheme prints after the text of each mark
            (``SubjectProfile.strips_printed_mark_markers``; 5070 and 0620).
        emphasis: The underlined or bold runs printed in a cell, by the cell's text (0610 and
            5070): the runs that occur in a point's text become its ``underlined_required``.
    """
    _hkw = header_keywords or frozenset(
        {"question", "answer", "marks", "guidance", "notes", "input", "output"}
    )

    top_level: list[Question] = []
    stack: list[Question] = []
    labels: list[str] = []
    current_points: list[AnswerPoint] = []
    point_idx = 0
    q_row_had_answer = False  # True when the Q-number row itself carried answer text
    in_alt_branch = False  # True after a standalone OR until the next question
    whole_answer_tariff = False  # see ``marks_column_known``
    folded: set[int] = set()  # indexes of points that absorbed unmarked rows
    refused: dict[int, Question] = {}  # leaves left out of the tree (held so id() stays theirs)
    pending: dict[int, SchemeStructureRefused] = {}  # refused, rest of the leaf still being read
    # strict_shapes: a leaf that failed its checks, held until the next row says whether it is a
    # leaf or the stem of the parts that follow (see ``resolve_held``).
    held: tuple[Question, SchemeStructureRefused, list[AnswerPoint]] | None = None
    kept_roots: set[str] = set()  # top-level parents of the leaves left out
    kinds: list[str] = []  # per point: how its mark was printed (see routes)
    row_runs: tuple[str, ...] = ()  # emphasised runs of the row being read (``emphasis``)
    pending_grid = False  # the row being read is part of an answer grid (strict_shapes)
    leaf_grid = False  # a row of the open leaf is part of an answer grid (strict_shapes)
    route_starts: list[_routes.RouteStart] = []
    has_a_mark = False  # True once an A-type (final answer) point has been seen for
    # the current leaf question. Per CAIE's own Generic Marking Principles ("C mark:
    # Compensatory mark which may be scored when the final answer (A) mark for a
    # question has not been awarded" — see the M3 acronym table on the GMP pages),
    # a C-type mark that follows an A-type mark within the same leaf is an
    # alternative/partial-credit route to that SAME allocation, not an additional
    # one — it must never be summed with the A mark it compensates for.
    # Only an A mark worth MORE than one can hold compensation marks: after an
    # A1 the next C1 opens the next answer's working (`0625_m19_ms_42`
    # 1(b)(ii): C1 A1 C1 A1, printed [4]).

    q_col = layout.q_col
    answer_col_end = layout.answer_col_end
    guidance_col = layout.guidance_col
    marks_col = layout.marks_col

    # -----------------------------------------------------------------------
    # Inner helpers
    # -----------------------------------------------------------------------

    def flush() -> None:
        nonlocal point_idx, in_alt_branch, q_row_had_answer, has_a_mark, whole_answer_tariff
        nonlocal leaf_grid, held
        if stack and current_points:
            leaf = stack[-1]
            printed_points = list(current_points)
            failure = pending.pop(id(leaf), None)
            if failure is None:
                try:
                    settle(leaf, printed_points)
                except SchemeStructureRefused as exc:
                    if refusals is None and not strict_shapes:
                        raise
                    failure = exc
            if failure is not None:
                if strict_shapes:
                    held = (leaf, failure, printed_points)
                else:
                    refuse(leaf, failure, printed_points)
        current_points.clear()
        folded.clear()
        kinds.clear()
        route_starts.clear()
        point_idx = 0
        in_alt_branch = False
        q_row_had_answer = False
        has_a_mark = False
        whole_answer_tariff = False
        leaf_grid = False

    def settle(leaf: Question, printed_points: list[AnswerPoint]) -> None:
        """Give *leaf* its points, rule and tariff; raises when its structure is refused."""
        if strict_shapes:
            _refuse_unreadable_shapes(leaf, printed_points, grid=leaf_grid)
        if marks_column_known:
            current_points[:] = split_multi_idea_points(
                leaf,
                printed_points,
                folded,
                sections=emit_scoring_rules and not route_starts,
                keep_whole=keep_multi_idea_points_whole,
                strict=strict_shapes,
            )
        leaf.answer_points = list(current_points)
        ruled = (
            emit_scoring_rules
            and marks_column_known
            and apply_scoring_rule(leaf, len(printed_points))
        )
        current_points[:] = printed_points  # the tariff below is the printed one
        if not ruled:
            # A compensation ladder (A3 / C2 / C1) pays its best row, not the sum of its rows.
            levels = set(_routes.exclusive_ladder_rows(leaf.answer_points))
            if levels:
                leaf.answer_points = [
                    p.model_copy(update={"exclusive": True}) if i in levels else p
                    for i, p in enumerate(leaf.answer_points)
                ]
        if q_row_had_answer and not ruled:
            # Sum only the PRIMARY branch (non-alternative points).
            # This correctly handles EITHER/OR: the alternative branch is
            # excluded, so the question's marks reflect only one method.
            primary_total = sum(p.marks for p in current_points if p.marks and not p.is_alternative)
            if primary_total > 0:
                leaf.marks = primary_total
        if strict_shapes:
            _refuse_unencodable_guidance(leaf, printed_points)
        if strip_mark_markers:
            leaf.answer_points = [
                p.model_copy(update={"point": strip_trailing_mark_marker(p.point)})
                for p in leaf.answer_points
            ]
        if strict_shapes:
            _refuse_empty_points(leaf)
        if emphasis:
            leaf.answer_points = _with_required_words(leaf.answer_points)

    def refuse(leaf: Question, failure: SchemeStructureRefused, points: list[AnswerPoint]) -> None:
        """Leave *leaf* out of the tree and describe it in ``refusals`` (the first reason wins)."""
        if refusals is None or id(leaf) in refused:
            return
        refused[id(leaf)] = leaf
        if len(labels) > 1:
            kept_roots.add(make_id(labels[:1]))
        refusals.append(
            StructureRefusal(
                question_id=leaf.id,
                parent_id=leaf.parent_id,
                marks=leaf.marks or sum(p.marks for p in points if not p.is_alternative),
                question_type=leaf.type,
                text="\n".join(p.point for p in points),
                guidance=leaf.notes,
                reason=failure.reason,
            )
        )

    def resolve_held(*, parts_follow: bool) -> None:
        """Decide a held leaf (``strict_shapes``): a stem, or refused.

        The checks that refuse a leaf read its own rows, but a stem prints a preamble ("In parts
        (i)-(viii) ... penalise only once") that they read as a leaf. A refused stem would take its
        parts with it, so when parts follow a leaf that prints no mark at all it is a stem: the
        failure is dropped and its text kept as notes. A leaf that prints a mark is a real answer
        under a misprinted label (`0610_s19_ms_42` prints 4(a) for 4(a)(i)): it stays refused, and
        the parts that follow it are attached to the nearest question that was not refused.
        """
        nonlocal held
        if held is None:
            return
        leaf, failure, points = held
        held = None
        if parts_follow and all(p.marks_defaulted for p in points):
            notes = "\n".join(text for text in (*(p.point for p in points), leaf.notes) if text)
            leaf.answer_points = []
            leaf.scoring_rule = None
            leaf.marks = 0
            leaf.notes = notes or None
            return
        if refusals is None:
            raise failure
        refuse(leaf, failure, points)

    def apply_scoring_rule(question: Question, printed: int) -> bool:
        """Give *question* the rule its ladders and routes need; False when none."""
        points = question.answer_points
        headed = any(start.kind == "heading" for start in route_starts)
        try:
            if len(points) != printed:
                if headed:
                    raise _routes.UnprovenRouteError(
                        "an alternative route beside a point split into ideas"
                    )
                return False
            root = _routes.build_rule(points, kinds, route_starts)
            if root is None:
                return False
            rule = ScoringRule(version=1, root=root)
            point_marks = {point.id: point.marks for point in points}
            marks = attainable(rule.root, point_marks)
            if not q_row_had_answer and (question.marks or marks) != marks:
                raise _routes.UnprovenRouteError(
                    f"the routes reach {marks} against a printed {question.marks}"
                )
            validate_scoring_rule(rule, point_marks, maximum_marks=marks)
        except ValueError as exc:
            raise SchemeStructureRefused(
                f"Question {question.id}: an alternative route cannot be scored ({exc})",
                reason=PLANNING_ROUTES,
            ) from exc
        question.answer_points = [p.model_copy(update={"is_alternative": False}) for p in points]
        question.marks = marks
        question.scoring_rule = rule
        return True

    def note_route(kind: str, scope: tuple[str, int] | None = None) -> None:
        route_starts.append(_routes.RouteStart(len(current_points), kind, scope))

    def unwind_to(target_depth: int) -> None:
        while len(stack) > target_depth:
            if held is not None and held[0] is stack[-1]:
                resolve_held(parts_follow=False)  # before the pop: the refusal reads ``labels``
            popped = stack.pop()
            labels.pop()
            if id(popped) in refused:
                continue
            host = stack[-1] if stack else None
            if strict_shapes and host is not None and id(host) in refused:
                # Parts that follow a refused leaf are not lost with it.
                host = next((q for q in reversed(stack) if id(q) not in refused), None)
            if host is not None:
                host.parts.append(popped)
            else:
                top_level.append(popped)

    def push_question(
        comp: str, is_leaf: bool, marks_int: int | None, guidance_cell: str | None
    ) -> None:
        if held is not None:
            resolve_held(parts_follow=bool(stack) and held[0] is stack[-1])
        labels.append(comp)
        new_id = make_id(labels)
        parent_id = make_id(labels[:-1]) if len(labels) > 1 else None
        q = Question(
            id=new_id,
            parent_id=parent_id,
            marks=marks_int if (is_leaf and marks_int is not None) else 0,
            type=QuestionType.RECALL,
            notes=guidance_cell if is_leaf else None,
        )
        stack.append(q)
        if is_leaf:
            nonlocal whole_answer_tariff, leaf_grid
            whole_answer_tariff = marks_column_known and math_type is None and (marks_int or 0) > 1
            leaf_grid = pending_grid

    def make_point(
        text: str,
        marks_int: int | None,
        math_type: MathMarkType | None,
        is_alt: bool,
    ) -> AnswerPoint:
        nonlocal point_idx
        point_idx += 1
        if mark_is_alternative:
            kinds.append(_routes.BRACKETED)
        elif math_type == MathMarkType.C and has_a_mark:
            kinds.append(_routes.COMPENSATION)
        else:
            kinds.append(_routes.PLAIN)
        # #38 (M1.3): when `marks_int is None` the marks cell was absent or
        # unparseable and this 1-mark value is MINTED, not read. Record that.
        #
        # The default is right by luck for every single-mark code (B1/M1/A1/C1),
        # which is exactly why it went unnoticed for so long — see DA21, where
        # this same line silently cost `0625_s20_ms_31` 4 marks and
        # `0625_w21_ms_32` 4 more by turning `B4`/`B2`/`B3` into 1. Provenance
        # does not change the value; it makes the guess countable.
        return AnswerPoint(
            id=f"p{point_idx}",
            point=text,
            marks=marks_int if marks_int is not None else 1,
            marks_defaulted=marks_int is None,
            math_mark_type=math_type,
            is_alternative=is_alt,
            underlined_required=list(row_runs),  # the runs of this row, until ``settle``
        )

    def continue_previous_point(text: str, marks_int: int | None) -> bool:
        """Fold an unmarked text row into the open leaf; False when not applicable."""
        if not whole_answer_tariff or marks_int is not None or not stack or stack[-1].parts:
            return False
        if current_points:
            last = current_points[-1]
            current_points[-1] = last.model_copy(
                update={
                    "point": f"{last.point}\n{text}",
                    "underlined_required": [*last.underlined_required, *row_runs],
                }
            )
            folded.add(len(current_points) - 1)
            return True
        if not q_row_had_answer and (stack[-1].marks or 0) > 0:
            # The question row printed the tariff and no text: this row is the
            # answer that earns it. flush() keeps the printed tariff.
            nonlocal point_idx
            point_idx += 1
            current_points.append(
                AnswerPoint(
                    id=f"p{point_idx}",
                    point=text,
                    marks=stack[-1].marks,
                    underlined_required=list(row_runs),
                )
            )
            kinds.append(_routes.PLAIN)
            folded.add(len(current_points) - 1)
            return True
        return False

    def note_guidance(text: str | None) -> None:
        """Add the guidance printed beside a continuation row to the open leaf's notes."""
        if not text or not stack or stack[-1].parts:
            return
        leaf = stack[-1]
        if text in (leaf.notes or ""):
            return  # the same guidance reprinted across a page break
        leaf.notes = f"{leaf.notes}\n{text}" if leaf.notes else text

    # -----------------------------------------------------------------------
    # Main loop
    # -----------------------------------------------------------------------

    for row in rows:
        if not any((c or "").strip() for c in row):
            continue

        # --- Cell extraction ------------------------------------------------
        q_cell = ((row[q_col] if len(row) > q_col else None) or "").strip()

        answer_parts = [
            (row[ci] or "").strip()
            for ci in range(q_col + 1, min(answer_col_end, len(row)))
            if (row[ci] or "").strip()
        ]
        answer_cell = " ".join(answer_parts).strip()

        guidance_cell: str | None = None
        if guidance_col is not None and len(row) > guidance_col:
            guidance_cell = (row[guidance_col] or "").strip() or None

        pending_grid = False
        if strict_shapes:
            # A mark added by the parser to a row of an answer grid or an embedded table.
            pending_grid = (
                len(answer_parts) >= 2
                or GRID_MARK in answer_cell
                or GRID_MARK in (guidance_cell or "")
            )
            answer_parts = [part.replace(GRID_MARK, "").strip() for part in answer_parts]
            answer_cell = answer_cell.replace(GRID_MARK, "").strip()
            guidance_cell = (guidance_cell or "").replace(GRID_MARK, "").strip() or None

        if emphasis:
            row_runs = tuple(run for part in answer_parts for run in emphasis.get(part, ()))

        marks_raw = ((row[marks_col] if len(row) > marks_col else None) or "").strip()
        parsed_mark = parse_marks_cell(marks_raw, max_mark)
        marks_int: int | None = parsed_mark.value if parsed_mark is not None else None
        math_type: MathMarkType | None = (
            parsed_mark.math_mark_type if parsed_mark is not None else None
        )
        # #136 mechanism (D) / `mark_aggregation_overcount`: a PARENTHESISED
        # mark cell — "(A1)", "(M1)", "(3)" — is CAIE's notation for an
        # ALTERNATIVE route to the same allocation, printed under an
        # "Or"/"Alternative" heading. Summing it alongside the primary route
        # double-counts: `0606_s23_ms_12` parsed to 116 against a printed 80,
        # and its 23 bracketed rows total exactly 36.
        #
        # Routed through the SAME is_alternative machinery that already handles
        # standalone "OR"/"EITHER", so flush()'s primary-only sum excludes it
        # without a second aggregation rule to keep in step with the first.
        mark_is_alternative = parsed_mark is not None and parsed_mark.is_alternative

        # #136 mechanism (B) / DA21: in the 3-column geometry some papers use,
        # the marks column merges into the answer cell, so the code arrives as
        # trailing text ("...where lines cross B3") and the marks cell parses
        # empty. Left alone, make_point() below mints 1 — right by luck for
        # every single-mark code, and silently short by `value - 1` for every
        # multi-mark one.
        #
        # Only consulted when the marks COLUMN gave nothing: a real marks cell
        # is always authoritative. See extract_trailing_mark_code for why a
        # bare trailing integer is deliberately NOT recovered.
        if marks_int is None and answer_cell:
            recovered = extract_trailing_mark_code(answer_cell)
            if recovered is not None:
                answer_cell, leaked = recovered
                marks_int, math_type = leaked.value, leaked.math_mark_type

        # --- Skip remaining header rows (inline defence) --------------------
        cells_lower = {(c or "").strip().lower() for c in row}
        if cells_lower & _hkw and not q_cell:
            # Only skip if Q-cell is empty (a pure header row has no Q-number).
            continue

        # --- ParseError triggers --------------------------------------------
        if _LEVEL_DESCRIPTOR_Q_RE.match(q_cell) and _BAND_LANGUAGE_RE.search(answer_cell):
            raise ParseError(
                f"Level-descriptor row ('{q_cell}'): document uses levels-based "
                "marking — fall back to Gemini parser"
            )
        if _INDICATIVE_CONTENT_RE.search(answer_cell):
            raise ParseError("Indicative-content section detected: fall back to Gemini parser")

        # #136 mechanism (C) / DA21, and the only one of the three that
        # OVERcounts: papers embed data tables — stem-and-leaf, frequency
        # tables, lists of readings — inside a question's rows. pdfplumber
        # emits each line as a row with numeric text and no marks cell, and
        # make_point() then minted 1 mark per line. `0580_s23_ms_22` parsed to
        # 73 against a printed 70 entirely this way.
        #
        # Narrow on purpose: BOTH an unparseable marks cell AND text with no
        # alphabetic content. A numeric answer that carries its own marks cell
        # is untouched. Where it does fire the mark was MINTED, not read, so
        # declining to guess understates rather than inventing — the safe
        # direction, and the same one mechanism (A)'s no-preceding-point case
        # takes.
        # Narrowed after measuring: firing on a LABELLED sub-part row ate a
        # real answer. `0625_s20_ms_61` 1(a) answers "0.025, 0.037, 0.050,
        # 0.063, 0.075" — numeric, no marks cell, and entirely genuine. A row
        # that opens a labelled part like "1(a)" is an answer row; a data-table
        # line is either unlabelled or carries a bare number the compound
        # decomposer mistakes for a new top-level question (which is #110's
        # defect, and the reason those rows reach here at all).
        if marks_int is None and answer_cell and not any(ch.isalpha() for ch in answer_cell):
            q_components = decompose_compound_q(q_cell)
            if q_components is None or len(q_components) == 1:
                answer_cell = ""

        # A C mark is only ever compensation for the open leaf's answer mark, so
        # that leaf's label reprinted beside one (on the next page, as
        # `0625_s26_ms_42` 11(c)(ii) and 6(a) do) continues the answer.
        compensating = math_type == MathMarkType.C and has_a_mark and bool(labels)
        if compensating and decompose_compound_q(q_cell) == labels:
            q_cell = ""

        # --- Determine if this row starts a new question --------------------
        components = decompose_compound_q(q_cell)

        if components is not None:
            # #110 mechanism 1: CAIE reprints the question number at the top of
            # each continuation page, and the parser opened a FRESH question
            # each time. `0606_w23_ms_13` opens question `10` four times that
            # way, and since leaf identity is (paper_id, question_id) per DA6,
            # the duplicates COLLAPSE two different questions into one leaf.
            # Measured: 34 of 477 schemes, 57 leaves lost — and 14 of those
            # schemes reconcile exactly, so the mark-total gate cannot see it.
            #
            # Narrow on purpose: only a bare re-declaration of the question that
            # is CURRENTLY open counts as a continuation. Going back to an
            # earlier number is the OTHER mechanism (a stray non-question table
            # whose first column holds small integers) and must not be folded in
            # silently — that would be inventing question identity rather than
            # reading it. It stays distinct so the reconcile check can flag it.
            #
            # A compound label is a continuation only when it names the open
            # LEAF and prints no mark (`0580_s22_ms_41` 5(b)(ii): the rest of
            # its Partial Marks text on the next page). With a mark of its own
            # it is a second question under a misprinted label
            # (`0625_s20_ms_61` 3(b)(iii)) and stays a duplicate for reconcile.
            reprinted_leaf = len(components) > 1 and components == labels and marks_int is None
            if reprinted_leaf or (len(components) == 1 and labels and components[0] == labels[0]):
                if strict_shapes:
                    leaf_grid = leaf_grid or pending_grid
                    note_guidance(guidance_cell)
                if answer_cell and continue_previous_point(answer_cell, marks_int):
                    continue
                if answer_cell:
                    current_points.append(
                        make_point(answer_cell, marks_int, math_type, mark_is_alternative)
                    )
                    q_row_had_answer = True
                    if math_type == MathMarkType.A:
                        has_a_mark = (marks_int or 0) > 1
                continue

            flush()
            in_alt_branch = False

            # Find the common prefix between the new component path and the
            # current label stack to determine the unwind depth.
            common_len = 0
            for k, comp in enumerate(components[:-1]):
                if k < len(labels) and labels[k] == comp:
                    common_len = k + 1
                else:
                    break

            unwind_to(common_len)

            for k, comp in enumerate(components):
                if k < common_len:
                    continue
                is_leaf = k == len(components) - 1
                push_question(
                    comp, is_leaf, None if mark_is_alternative else marks_int, guidance_cell
                )

            upper = answer_cell.upper()
            if re.match(r"EITHER\b", upper):
                note_route("either")
            if answer_cell and upper not in ("EITHER", "OR"):
                # Real answer on the Q row — add as a point.
                current_points.append(
                    make_point(answer_cell, marks_int, math_type, mark_is_alternative)
                )
                q_row_had_answer = True
                if math_type == MathMarkType.A:
                    has_a_mark = (marks_int or 0) > 1
            elif upper in ("EITHER", "OR"):
                # Structural bracket: signals q_row_had_answer (so flush()
                # recounts from primary branch) but produces no AnswerPoint.
                q_row_had_answer = True

        elif _LEVEL_3_RE.match(q_cell):
            # Roman-numeral level — check before _LEVEL_2_RE because (i) also
            # matches _LEVEL_2_RE (single lowercase letter).
            flush()
            in_alt_branch = False
            unwind_to(2)
            push_question(q_cell, True, None if mark_is_alternative else marks_int, guidance_cell)
            if answer_cell:
                current_points.append(
                    make_point(answer_cell, marks_int, math_type, mark_is_alternative)
                )
                q_row_had_answer = True
                if math_type == MathMarkType.A:
                    has_a_mark = (marks_int or 0) > 1

        elif _LEVEL_2_RE.match(q_cell):
            flush()
            in_alt_branch = False
            unwind_to(1)
            push_question(q_cell, True, None if mark_is_alternative else marks_int, guidance_cell)
            if answer_cell:
                current_points.append(
                    make_point(answer_cell, marks_int, math_type, mark_is_alternative)
                )
                q_row_had_answer = True
                if math_type == MathMarkType.A:
                    has_a_mark = (marks_int or 0) > 1

        else:
            # Continuation row — add an AnswerPoint to the deepest question.
            sticky_reset = False
            if strict_shapes:
                leaf_grid = leaf_grid or pending_grid
                note_guidance(guidance_cell)
                if answer_cell and stack and not stack[-1].parts and _is_row_label(q_cell):
                    # "Test 1" printed in the question column beside the answer it labels.
                    answer_cell = f"{q_cell}: {answer_cell}"
                    leaf_grid = True

            # #136 mechanism (A) / DA21: a row carrying a real mark but no
            # answer text. pdfplumber merges some layouts (matching tables,
            # multi-line lists) wholly into the FIRST cell and leaves the
            # remaining rows holding nothing but their mark codes —
            # `0625_w21_ms_32` 6(a) prints 4 marks and parsed as 1 this way.
            # The blank-row guard below fired before the marks column was
            # consulted, so those marks were discarded silently.
            #
            # The marks are merged into the preceding point rather than
            # becoming textless points of their own: the text that earns them
            # is in that merged cell, and an AnswerPoint with no text cannot be
            # matched against a candidate's answer, so it would be unmarkable.
            if (
                not answer_cell
                and marks_int is not None
                and not mark_is_alternative
                and current_points
            ):
                last = current_points[-1]
                current_points[-1] = last.model_copy(
                    update={"marks": (last.marks or 0) + marks_int}
                )
                q_row_had_answer = True
                continue

            # A marks-only row with NO preceding point, in a table whose Marks
            # column was located from its printed header: the answer is a
            # drawing, so the question row and its continuation rows carry mark
            # codes and no text (`0625_s23_ms_33` 8(a): three "B1" rows beside
            # a ray diagram, printed 3). The marks are read off the printed
            # column, so they belong to the open leaf's tariff. Without a
            # printed header the column is inferred and the row stays dropped.
            if (
                marks_column_known
                and not answer_cell
                and marks_int is not None
                and not mark_is_alternative
                and not current_points
                and not q_row_had_answer
                and stack
                and not stack[-1].parts
            ):
                stack[-1].marks = (stack[-1].marks or 0) + marks_int
                continue

            if not answer_cell or not stack:
                continue

            upper = answer_cell.upper()

            # #112: a marker on a line of its own, which is how pdfplumber
            # actually delivers it. Handles all three sub-defects at once —
            # marker followed by a newline, "Alternative" in the vocabulary,
            # and a marker that is not at the cell start.
            if emit_scoring_rules:
                first_line, _, below = answer_cell.partition("\n")
                if _routes.is_route_heading(first_line):
                    try:
                        note_route("heading", _routes.heading_scope(first_line))
                    except _routes.UnprovenRouteError as exc:
                        failure = SchemeStructureRefused(
                            f"Question {stack[-1].id}: {exc}", reason=PLANNING_ROUTES
                        )
                        if refusals is None:
                            raise failure from exc
                        # The leaf is read whole: its rows to the next question are its text.
                        pending.setdefault(id(stack[-1]), failure)
                        current_points.append(
                            make_point(answer_cell, marks_int, math_type, mark_is_alternative)
                        )
                        continue
                    answer_cell = below.strip()
                    if not answer_cell:
                        continue
                    upper = answer_cell.upper()

            split = split_on_alternative_marker(answer_cell)
            compensatory = math_type == MathMarkType.C and has_a_mark
            marker_is_the_answer = (
                marks_int is not None
                and not mark_is_alternative
                and _ALT_MARKER_LINE_RE.fullmatch(answer_cell) is not None
            )
            if compensatory or marker_is_the_answer:
                # A compensation mark is one alternative point whatever "OR"
                # lines its cell holds (`0625_s23_ms_41` 1(a)(i)); and a cell
                # that is only "OR" beside a mark of its own is the answer, a
                # logic gate's name (`0625_s21_ms_43` 8(c)(i)).
                split = None
            if split is not None:
                before, after, marker = split
                # EITHER opens the FIRST route; OR / ALTERNATIVE open the
                # second. The Q-row branch already treated EITHER as
                # structural-not-alternative; this branch did the opposite, so
                # an "EITHER ... OR ..." pair scored NEITHER route as primary.
                if before:
                    # The cell-splitting decision (B15). A cell like
                    # "primary working / OR / alternative working" holds ONE
                    # mark awarded for EITHER route, so BOTH halves carry the
                    # row's mark and the alternative is excluded from the
                    # primary sum. That is not minting: it is one mark, two
                    # ways to earn it.
                    #
                    # Measured against the alternative design, where `before`
                    # was merged text-only into the preceding point: that
                    # removed more marks and reconciled WORSE (304 schemes
                    # exact against 329), so the fragment is usually this row's
                    # own primary form rather than the previous row's spill.
                    # `mark_is_alternative` must be honoured here too: a BRACKETED row
                    # (#136 mechanism D) is an alternative route whichever half of a
                    # split cell the text lands in. Omitting it counted the primary
                    # half of an already-alternative row and pushed 0606_s23_ms_12
                    # from an exact 80 to 82.
                    current_points.append(
                        make_point(
                            before, marks_int, math_type, in_alt_branch or mark_is_alternative
                        )
                    )
                    q_row_had_answer = True
                if marker == "EITHER":
                    note_route("either")
                elif not before:  # OR inside a cell is one mark, two wordings
                    note_route("or")
                # "criterion:\nEITHER: … OR: …" in one cell lists wordings of
                # that cell's one mark (`0625_m20_ms_52` 2(e)(i), paper [2]),
                # so the EITHER half is an alternative of the criterion.
                either_after_text = marker == "EITHER" and bool(before)
                in_alt_branch = marker != "EITHER" or either_after_text
                if not after:
                    continue
                answer_cell = after
                upper = answer_cell.upper()
                # NON-STICKY, chosen by measurement (see the run notes): the
                # marker governs its OWN point, not everything to the end of the
                # leaf. #112 names both readings and bounds them at 77 and 246
                # marks. Sticky removed 245 corpus-wide and cost 26 schemes their
                # reconciliation; non-sticky removed 58 and cost 8. Over-removal
                # turns this overcount into an undercount, which is the harder
                # error to notice, so the conservative reading is preferred.
                sticky_reset = marker != "EITHER" or either_after_text

            is_alt = in_alt_branch
            text = answer_cell

            # Inline "OR <text>" / "EITHER <text>"
            if upper.startswith("OR "):
                text = answer_cell[3:].strip()
                is_alt = True
            elif upper.startswith("EITHER "):
                text = answer_cell[7:].strip()
                is_alt = True
                note_route("either")

            # Compensatory C mark: per CAIE's own Generic Marking Principles, a
            # C-type mark is "scored when the final answer (A) mark for a
            # question has not been awarded" — i.e. it is an alternative,
            # partial-credit route to the SAME allocation as the A mark it
            # follows, not an additional mark on top of it. Detected
            # structurally (via math_mark_type), not by textual "OR"/"EITHER"
            # markers, since CAIE mark schemes list these compensatory rows
            # without any such keyword (e.g. "1(c)(ii) ... A3" followed by two
            # plain continuation rows marked "C1").
            if math_type == MathMarkType.C and has_a_mark:
                is_alt = True

            if not text:
                continue

            if not is_alt and split is None and continue_previous_point(text, marks_int):
                continue

            current_points.append(
                make_point(text, marks_int, math_type, is_alt or mark_is_alternative)
            )
            if sticky_reset:
                # Non-sticky reading: the marker governs its OWN point only.
                in_alt_branch = False
                sticky_reset = False
            if math_type == MathMarkType.A:
                has_a_mark = (marks_int or 0) > 1

    # Final flush and full unwind
    flush()
    unwind_to(0)

    top_level = _prune_phantom_leaves(top_level, frozenset(kept_roots))

    if not top_level and not refused:
        raise ParseError("Theory table contained no questions after parsing")

    return top_level
