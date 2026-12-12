"""The prompt of the offline AI read: one refused mark-scheme question in, points and a rule out.

Only :mod:`lemely.io.ai_read` and its runner import this module. Nothing on a live path does.
The system text of a version is frozen: its sha256 and the version name are written into every
result row, so a changed prompt can never be mistaken for the measured one. ``ai-read-3`` is what
L6 and L8 measured and is kept byte for byte (:data:`AI_READ_SYSTEM_V3`); ``ai-read-4`` is the text
of the L8 repair program's first read (:data:`AI_READ_SYSTEM_V4`, also kept byte for byte);
``ai-read-5`` (:data:`AI_READ_SYSTEM_V5`, the default) keeps the exact underlined span and refuses a
block mark or a graded band instead of reading it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection

    from lemely.io.det.refusals import StructureRefusal

__all__ = [
    "AI_READ_EXAMPLES",
    "AI_READ_EXAMPLES_V4",
    "AI_READ_EXAMPLES_V5",
    "AI_READ_PROMPT_VERSION",
    "AI_READ_SYSTEM",
    "AI_READ_SYSTEMS",
    "AI_READ_SYSTEM_V3",
    "AI_READ_SYSTEM_V4",
    "AI_READ_SYSTEM_V5",
    "FROZEN_PROMPT_VERSION",
    "REASON_PLAIN",
    "AiReadExample",
    "ai_read_user_text",
    "correction_line",
    "example_stems_in_split",
    "prompt_sha256",
]

#: The version a run reads with. A changed prompt text is a new version, never an edit: a measured
#: run records the version beside the sha.
AI_READ_PROMPT_VERSION: Final = "ai-read-5"
#: The version L6 and L8 measured. Its text and sha256 never change.
FROZEN_PROMPT_VERSION: Final = "ai-read-3"

#: Why the parser could not score a leaf, in words a reader of the page can check.
REASON_PLAIN: Final = {
    "section_coverage": "marks are awarded from each section and then from any section",
    "planning_routes": "the answer gives exclusive methods or routes, each with its own points",
    "local_max": "part of the answer is capped (any N from a list, or a stated maximum)",
    "bare_or": "an OR joins lines and it is not clear which lines are alternatives",
    "multi_mark_pool": "one idea is worth several marks inside a list of ideas",
    "other": "the marks and points do not line up in a way it can prove",
    "table_cells": (
        "the answer is a table or grid: its rows and cells are marked one by one, and a tick "
        "sits under a column header"
    ),
    "guidance_rule": (
        "the guidance column says how marks combine or are withheld "
        "(not in combination, only once, each additional answer)"
    ),
    "unmarked_rows": (
        "marks are printed once for several rows or lines, and no line carries a marker of its own"
    ),
    "label_slide": (
        "a heading, a subscript or a denominator was printed in the next point, so the "
        "boundaries between the points are wrong"
    ),
    # What the ``ai-read-5`` reader says when it refuses a cell (not a reason the parser gives):
    "block_mark": (
        "one mark total is printed for a table or a block of lines and no row has its own mark, "
        "so the page does not say how it splits"
    ),
    "graded_band": (
        "the page prints a band that gives fewer marks for fewer right rows or answers, "
        "and a scoring rule cannot say a band"
    ),
}


@dataclass(frozen=True)
class AiReadExample:
    """One worked example: the cell as extracted, and the exact reply for it.

    ``stem`` is the mark scheme it came from, or ``None`` for invented text. A stem must lie
    outside the ``launch-acc-v1`` split (:func:`example_stems_in_split` is the check).
    """

    stem: str | None
    question_id: str
    marks: int
    reason: str
    text: str
    reply: dict[str, object]
    guidance: str | None = None


def _p(
    pid: str, text: str, marks: int = 1, *, underlined: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "id": pid,
        "text": text,
        "marks": marks,
        "accept": [],
        "underlined": list(underlined),
        "owtte": False,
    }


def _pt(pid: str) -> dict[str, object]:
    return {"kind": "point", "point_id": pid}


def _sum(*children: dict[str, object], cap: int | None = None) -> dict[str, object]:
    node: dict[str, object] = {"kind": "sum", "children": list(children)}
    if cap is not None:
        node["cap"] = cap
    return node


_SECTION_TEXT = """\
One mark from each section and any other two marks:
apparatus
M1 a named source of heat
M2 a named container to hold the liquid
method
M3 measures a volume of water into the container
M4 heats the water to a stated temperature
M5 records the time taken for the solid to dissolve
results
M6 repeats and takes an average"""

_ROUTES_TEXT = """\
either – colour method
use Benedict's solution / reagent ;
heat in a water bath ;
compare the colour with a chart ;
3, 4 and 5 variables kept constant: volume of juice, volume of reagent, time heated, temperature ;;;
OR – iodine method
use iodine solution ;
add a drop to each sample on a tile ;
compare the colour with a standard ;
3, 4 and 5 variables kept constant: volume of juice, volume of iodine, time left, temperature ;;;"""

_MAX_TEXT = """\
volume of gas produced ;
the reaction is faster / rate increases ;
any two from:
more collisions per second / collision frequency increases ;
particles have more energy ;
more particles have energy above the activation energy ; (max 2)"""

AI_READ_EXAMPLES: Final[tuple[AiReadExample, ...]] = (
    AiReadExample(
        stem=None,
        question_id="3",
        marks=5,
        reason="section_coverage",
        text=_SECTION_TEXT,
        reply={
            "question_id": "3",
            "marks": 5,
            "points": [
                _p("p1", "a named source of heat"),
                _p("p2", "a named container to hold the liquid"),
                _p("p3", "measures a volume of water into the container"),
                _p("p4", "heats the water to a stated temperature"),
                _p("p5", "records the time taken for the solid to dissolve"),
                _p("p6", "repeats and takes an average"),
            ],
            "rule": {
                "version": 1,
                "root": {
                    "kind": "cover",
                    "each": 1,
                    "extra": 2,
                    "children": [
                        _sum(_pt("p1"), _pt("p2")),
                        _sum(_pt("p3"), _pt("p4"), _pt("p5")),
                        _sum(_pt("p6")),
                    ],
                },
            },
        },
    ),
    AiReadExample(
        stem=None,
        question_id="2",
        marks=6,
        reason="planning_routes",
        text=_ROUTES_TEXT,
        reply={
            "question_id": "2",
            "marks": 6,
            "points": [
                _p("p1", "use Benedict's solution / reagent"),
                _p("p2", "heat in a water bath"),
                _p("p3", "compare the colour with a chart"),
                _p("p4", "volume of juice"),
                _p("p5", "volume of reagent"),
                _p("p6", "time heated"),
                _p("p7", "temperature"),
                _p("p8", "use iodine solution"),
                _p("p9", "add a drop to each sample on a tile"),
                _p("p10", "compare the colour with a standard"),
                _p("p11", "volume of juice"),
                _p("p12", "volume of iodine"),
                _p("p13", "time left"),
                _p("p14", "temperature"),
            ],
            "rule": {
                "version": 1,
                "root": {
                    "kind": "best",
                    "children": [
                        _sum(
                            _pt("p1"),
                            _pt("p2"),
                            _pt("p3"),
                            _sum(_pt("p4"), _pt("p5"), _pt("p6"), _pt("p7"), cap=3),
                        ),
                        _sum(
                            _pt("p8"),
                            _pt("p9"),
                            _pt("p10"),
                            _sum(_pt("p11"), _pt("p12"), _pt("p13"), _pt("p14"), cap=3),
                        ),
                    ],
                },
            },
        },
    ),
    AiReadExample(
        stem=None,
        question_id="4b",
        marks=4,
        reason="local_max",
        text=_MAX_TEXT,
        reply={
            "question_id": "4b",
            "marks": 4,
            "points": [
                _p("p1", "volume of gas produced"),
                _p("p2", "the reaction is faster / rate increases"),
                _p("p3", "more collisions per second / collision frequency increases"),
                _p("p4", "particles have more energy"),
                _p("p5", "more particles have energy above the activation energy"),
            ],
            "rule": {
                "version": 1,
                "root": _sum(_pt("p1"), _pt("p2"), _sum(_pt("p3"), _pt("p4"), _pt("p5"), cap=2)),
            },
        },
    ),
)


def _rows_as_extracted(text: str, guidance: str | None, *, labelled: bool) -> str:
    """The rows part of a request, and of an example: how the extracted cell is shown.

    ``ai-read-3`` appends the guidance column to the rows with nothing to tell them apart;
    ``ai-read-4`` names it, so a reply's reject and ignore lists can be read from it.
    """
    if not guidance:
        return f"Its rows as extracted: <<<{text}>>>"
    if labelled:
        return (
            f"Its rows as extracted: <<<{text}>>>.\n"
            f"Its guidance column as extracted: <<<{guidance}>>>"
        )
    return f"Its rows as extracted: <<<{text}\n{guidance}>>>"


def _examples_block(examples: tuple[AiReadExample, ...], *, labelled: bool = False) -> str:
    parts: list[str] = []
    for number, example in enumerate(examples, start=1):
        parts.append(
            f"Example {number}\n"
            f"Question {example.question_id} ({example.marks} marks). "
            f"The parser could not score its structure: {REASON_PLAIN[example.reason]}.\n"
            f"{_rows_as_extracted(example.text, example.guidance, labelled=labelled)}\n"
            f"Reply:\n{json.dumps(example.reply, ensure_ascii=False, separators=(',', ':'))}"
        )
    return "\n\n".join(parts)


_SYSTEM_HEAD_V3: Final = """\
You convert ONE question of a Cambridge mark scheme into marking points and a scoring rule.
Read the printed question named in the request on the pages given. The extracted text is a hint; \
the page image is the truth (underlines, bullets and section headings show only there).

POINTS
- One point per creditable marking point, in printed order, ids p1, p2, ... pn.
- "text" is copied verbatim from the page. Keep "/" alternatives and "ora" / "owtte" inside the point.
- "marks" is as printed: each ";" in Biology is 1; "M1" / "B1" codes give their number.
- Section or route headings ("apparatus", "independent variable", "either - reducing sugar method") \
are never points.
- "accept" and "underlined" hold text printed as accepted or underlined, nothing else.
- "AVP" (any valid point) followed by N ";" is N separate 1-mark points, each with the text "AVP". \
Never drop it.
- A cell that is only a table or a list of values or readings: copy the printed values as the \
point text. Never describe, label or summarise them.
- A heading that carries marks (for example "method ;;;" or "constant variables ;;") is never a \
point; its marks cap the lines under it (see below).
- Never invent, merge or drop a point.

RULE GRAMMAR (exact JSON)
{"kind":"point","point_id":"p3"}
{"kind":"sum","children":[...],"cap":N}   (cap optional)
{"kind":"best","children":[...]}          (at least 2 children)
{"kind":"cover","children":[...],"each":1,"extra":N}   (at least 2 children, one per section)
{"kind":"penalty","base":{...},"extras":[{"kind":"point","point_id":"p4"}],"allowed":N,"per":1}
Every point with positive marks appears exactly once. The root reaches the question maximum.

PRINTED PHRASE -> NODE
- "any N from", "max N", "maximum of N" over listed points -> a sum with "cap": N over them.
- "one mark from each section and any other N" -> cover (each 1, extra N), one child per section, \
each child a sum of that section's points.
- "either ... OR ..." whole methods -> best of sums, one sum per method; a point printed in both \
methods is repeated with a new id in each.
- numbered slots such as "3, 4 and 5 variables kept constant ;;;" or "7,8 type of juice / volume" \
-> each listed option is its own 1-mark point, grouped in a sum with "cap" = the number of slots.
- a heading ending in ";;" or ";;;" over a list of lines -> a sum with "cap" = the number of ";" \
over exactly the lines listed under that heading. The other marked lines stay outside that sum.
- two separately marked lines joined by OR where only one may score -> best. "A / B" or "A OR B" \
inside one marked line -> one point holding both wordings.
- "-1 for each extra / incorrect answer beyond N" -> penalty: "base" scores the right answers, \
"extras" are the printed wrong answers as zero-mark points (each appears only there), "allowed" is N.
- points that together exceed the question's marks -> wrap the root in a sum with "cap" = the \
question's marks.

REPLY
Only a JSON object, no prose, no code fence:
{"question_id":"<id>","marks":<n>,"points":[{"id":"p1","text":"...","marks":1,"accept":[],\
"underlined":[],"owtte":false}],"rule":{"version":1,"root":{...}}}
No other keys anywhere.

WORKED EXAMPLES (invented text)
"""

AI_READ_SYSTEM_V3: Final = _SYSTEM_HEAD_V3 + _examples_block(AI_READ_EXAMPLES) + "\n"


# ---------------------------------------------------------------------------
# ai-read-4
# ---------------------------------------------------------------------------

_TABLE_TEXT = """\
liver: produces bile ;
pancreas: produces amylase ;
stomach: produces (hydrochloric) acid ;
small intestine: absorbs digested food ;"""

_TICK_TEXT = """\
sweating ✓ ;
shivering
vasodilation ✓ ;
hairs lie flat ✓ ;
vasoconstriction"""

_COMBINATION_TEXT = """\
any three from:
1 stores energy ;
2 insulates (the body) ;
3 reduces heat loss ;
4 protects the organs ;"""

_HEADING_TEXT = """\
1 independent variable ;
two different light intensities
2 dependent variable ;;
• number of bubbles released per minute
• volume of gas collected
• mass of the plant before and after
3 leave for a fixed period of time ;
detail of method ;;
4 method for keeping the temperature constant
5 description of how the light intensity is changed"""


def _with_lists(
    reply: dict[str, object], *, reject: tuple[str, ...] = (), ignore: tuple[str, ...] = ()
) -> dict[str, object]:
    """The reply with the ``ai-read-4`` keys ``reject`` and ``ignore`` last."""
    return {**reply, "reject": list(reject), "ignore": list(ignore)}


def _penalty(base: dict[str, object], extras: tuple[str, ...], allowed: int) -> dict[str, object]:
    return {
        "kind": "penalty",
        "base": base,
        "extras": [_pt(pid) for pid in extras],
        "allowed": allowed,
        "per": 1,
    }


AI_READ_EXAMPLES_V4: Final[tuple[AiReadExample, ...]] = (
    *(replace(e, reply=_with_lists(e.reply)) for e in AI_READ_EXAMPLES),
    AiReadExample(
        stem=None,
        question_id="5",
        marks=4,
        reason="table_cells",
        text=_TABLE_TEXT,
        reply=_with_lists(
            {
                "question_id": "5",
                "marks": 4,
                "points": [
                    _p("p1", "liver: produces bile"),
                    _p("p2", "pancreas: produces amylase"),
                    _p("p3", "stomach: produces (hydrochloric) acid"),
                    _p("p4", "small intestine: absorbs digested food"),
                ],
                "rule": {
                    "version": 1,
                    "root": _sum(_pt("p1"), _pt("p2"), _pt("p3"), _pt("p4")),
                },
            }
        ),
    ),
    AiReadExample(
        stem=None,
        question_id="2c",
        marks=3,
        reason="guidance_rule",
        text=_TICK_TEXT,
        guidance="R each additional tick",
        reply=_with_lists(
            {
                "question_id": "2c",
                "marks": 3,
                "points": [
                    _p("p1", "sweating ✓"),
                    _p("p2", "vasodilation ✓"),
                    _p("p3", "hairs lie flat ✓"),
                    _p("p4", "shivering", 0),
                    _p("p5", "vasoconstriction", 0),
                ],
                "rule": {
                    "version": 1,
                    "root": _penalty(_sum(_pt("p1"), _pt("p2"), _pt("p3")), ("p4", "p5"), 3),
                },
            }
        ),
    ),
    AiReadExample(
        stem=None,
        question_id="4a",
        marks=3,
        reason="guidance_rule",
        text=_COMBINATION_TEXT,
        guidance="MP2 not awarded in combination with MP3",
        reply=_with_lists(
            {
                "question_id": "4a",
                "marks": 3,
                "points": [
                    _p("p1", "stores energy"),
                    _p("p2", "insulates (the body)"),
                    _p("p3", "reduces heat loss"),
                    _p("p4", "protects the organs"),
                ],
                "rule": {
                    "version": 1,
                    "root": _sum(
                        _pt("p1"),
                        {"kind": "best", "children": [_pt("p2"), _pt("p3")]},
                        _pt("p4"),
                        cap=3,
                    ),
                },
            }
        ),
    ),
    AiReadExample(
        stem=None,
        question_id="3",
        marks=6,
        reason="other",
        text=_HEADING_TEXT,
        guidance="I just 'bubbles'",
        reply=_with_lists(
            {
                "question_id": "3",
                "marks": 6,
                "points": [
                    _p("p1", "two different light intensities"),
                    _p("p2", "number of bubbles released per minute"),
                    _p("p3", "volume of gas collected"),
                    _p("p4", "mass of the plant before and after"),
                    _p("p5", "leave for a fixed period of time"),
                    _p("p6", "method for keeping the temperature constant"),
                    _p("p7", "description of how the light intensity is changed"),
                ],
                "rule": {
                    "version": 1,
                    "root": _sum(
                        _pt("p1"),
                        _sum(_pt("p2"), _pt("p3"), _pt("p4"), cap=2),
                        _pt("p5"),
                        _sum(_pt("p6"), _pt("p7"), cap=2),
                    ),
                },
            },
            ignore=("just 'bubbles'",),
        ),
    ),
)

_SYSTEM_HEAD_V4: Final = """\
You convert ONE question of a Cambridge mark scheme into marking points and a scoring rule.
Read the printed question named in the request on the pages given. The extracted text is a hint; \
the page image is the truth (underlines, bullets and section headings show only there).

POINTS
- One point per creditable marking point, in printed order, ids p1, p2, ... pn.
- "text" is copied verbatim from the extracted text. Keep "/" alternatives and "ora" / "owtte" \
inside the point.
- "marks" is as printed: each ";" in Biology is 1; "M1" / "B1" codes give their number.
- Section or route headings ("apparatus", "independent variable", "either - reducing sugar method") \
are never points.
- "accept" and "underlined" hold text printed as accepted or underlined, nothing else.
- "AVP" (any valid point) followed by N ";" is N separate 1-mark points, each with the text "AVP". \
Never drop it.
- A table is one point per creditable row or cell. Where the extracted rows print a row label or a \
column header on the same line as a value, the point text keeps it ("<row label>: <value>", as \
printed), so the value is never read without its label; a tick (✓) stays on its row. Where the \
rows print the values only, copy the printed values. Never describe or summarise a table.
- Marks printed once for several rows or lines that carry no marker of their own, where the rows \
are as many as the tariff (a tariff of 3 beside three rows) and the cell prints no "N correct" or \
"all correct" band, are one mark per row: one 1-mark point per row, together reaching the tariff. \
Where the rows are not as many as the tariff, or the cell prints a band ("all three correct = 1 \
mark", "4 correct = 2 marks; 2 or 3 correct = 1 mark"), the page marks the table as a whole: keep \
the whole table as ONE point worth the tariff (all or nothing), never one point per row.
- A heading that carries marks (for example "method ;;;" or "constant variables ;;") is never a \
point; its marks cap the lines under it (see below).
- Never invent, merge or drop a point.

GUIDANCE
The request names the guidance column when there is one. It is kept on the question as printed; \
do not turn its lines into points.
- Text printed after R, "reject" or "not accepted" is one string in "reject"; text printed after \
I or "ignore" is one string in "ignore". Copy each string as printed, without its R / I / "reject" \
/ "ignore" marker, and never a string the guidance does not print. Both lists are [] when the \
guidance prints none.
- Text printed after A, "allow" or "accept" is an "accept" string of the point it allows.
- A rule about marks is a node, not a string: see the phrases below. Do not put "R each \
additional tick" in "reject".

RULE GRAMMAR (exact JSON)
{"kind":"point","point_id":"p3"}
{"kind":"sum","children":[...],"cap":N}   (cap optional)
{"kind":"best","children":[...]}          (at least 2 children)
{"kind":"cover","children":[...],"each":1,"extra":N}   (at least 2 children, one per section)
{"kind":"penalty","base":{...},"extras":[{"kind":"point","point_id":"p4"}],"allowed":N,"per":1}
Every point with positive marks appears exactly once. The root reaches the question maximum.

PRINTED PHRASE -> NODE
- "any N from", "max N", "maximum of N" over listed points -> a sum with "cap": N over them.
- "one mark from each section and any other N" -> cover (each 1, extra N), one child per section, \
each child a sum of that section's points.
- "either ... OR ..." whole methods -> best of sums, one sum per method; a point printed in both \
methods is repeated with a new id in each.
- numbered slots such as "3, 4 and 5 variables kept constant ;;;" or "7,8 type of juice / volume" \
-> each listed option is its own 1-mark point, grouped in a sum with "cap" = the number of slots.
- a heading ending in ";;" or ";;;" over a list of lines -> a sum with "cap" = the number of ";" \
over the lines under that heading, bulleted or numbered, up to the next heading line or the end of \
the cell. A numbered line printed above the heading, with its own ";", stays outside that sum.
- two separately marked lines joined by OR where only one may score -> best. "A / B" or "A OR B" \
inside one marked line -> one point holding both wordings.
- "-1 for each extra / incorrect answer beyond N" -> penalty: "base" scores the right answers, \
"extras" are the printed wrong answers as zero-mark points (each appears only there), "allowed" is N.
- "R each additional tick / answer" (a tick table, or N answers asked for) -> the same penalty: \
"base" is the sum of the creditable rows, "extras" are the printed rows that are not creditable \
(no tick) as zero-mark points, "allowed" is the question's marks. When the cell prints no such \
rows, leave the penalty out: the guidance stays on the question as printed.
- "not in combination with", "not awarded in combination with", "only once", "MP2 OR MP3/4" over \
points that may not both score -> a best over exactly those points, inside the sum that holds the \
other points; only the best of them counts.
- points that together exceed the question's marks -> wrap the root in a sum with "cap" = the \
question's marks.

REPLY
Only a JSON object, no prose, no code fence:
{"question_id":"<id>","marks":<n>,"points":[{"id":"p1","text":"...","marks":1,"accept":[],\
"underlined":[],"owtte":false}],"rule":{"version":1,"root":{...}},"reject":[],"ignore":[]}
No other keys anywhere.

WORKED EXAMPLES (invented text)
"""

AI_READ_SYSTEM_V4: Final = (
    _SYSTEM_HEAD_V4 + _examples_block(AI_READ_EXAMPLES_V4, labelled=True) + "\n"
)

# ---------------------------------------------------------------------------
# ai-read-5
# ---------------------------------------------------------------------------

_BLOCK_TEXT = """\
time / s 10 20 30
mass / g 1.5 2.1 2.6
colour pale pink deep
(3)"""

_GRADED_TEXT = """\
evaporation
condensation
filtration
all three correct = 2 marks
two correct = 1 mark"""

AI_READ_EXAMPLES_V5: Final[tuple[AiReadExample, ...]] = (
    *AI_READ_EXAMPLES_V4,
    AiReadExample(
        stem=None,
        question_id="7",
        marks=3,
        reason="other",
        text=_BLOCK_TEXT,
        reply={"question_id": "7", "refuse": "block_mark"},
    ),
    AiReadExample(
        stem=None,
        question_id="8",
        marks=2,
        reason="table_cells",
        text=_GRADED_TEXT,
        reply={"question_id": "8", "refuse": "graded_band"},
    ),
    AiReadExample(
        stem=None,
        question_id="9",
        marks=1,
        reason="guidance_rule",
        text="xylem ;",
        guidance="R each additional circle",
        reply=_with_lists(
            {
                "question_id": "9",
                "marks": 1,
                "points": [_p("p1", "xylem"), _p("p2", "each additional circle", 0)],
                "rule": {
                    "version": 1,
                    "root": _penalty(_sum(_pt("p1")), ("p2",), 1),
                },
            }
        ),
    ),
)

_SYSTEM_HEAD_V5: Final = """\
You convert ONE question of a Cambridge mark scheme into marking points and a scoring rule.
Read the printed question named in the request on the pages given. The extracted text is a hint; \
the page image is the truth (underlines, bullets and section headings show only there).

POINTS
- One point per creditable marking point, in printed order, ids p1, p2, ... pn.
- "text" is copied verbatim from the extracted text. Keep "/" alternatives and "ora" / "owtte" \
inside the point.
- "marks" is as printed: each ";" in Biology is 1; "M1" / "B1" codes give their number.
- Section or route headings ("apparatus", "independent variable", "either - reducing sugar method") \
are never points.
- "accept" holds text printed as accepted. "underlined" holds the exact span the page underlines, as \
printed: when only the stem of a word is underlined (the page underlines "decompos" in \
"decomposition"), "underlined" holds that stem ("decompos"), never the whole word. Never extend a \
partly underlined word to the whole word, and never underline more than the page does.
- "AVP" (any valid point) followed by N ";" is N separate 1-mark points, each with the text "AVP". \
Never drop it.
- A table is one point per creditable row or cell. Where the extracted rows print a row label or a \
column header on the same line as a value, the point text keeps it ("<row label>: <value>", as \
printed), so the value is never read without its label; a tick (✓) stays on its row. Where the \
rows print the values only, copy the printed values. Never describe or summarise a table.
- Marks printed once for several rows or lines that carry no marker of their own, where the extracted \
rows print no "(N)" line of that total and the rows are as many as the tariff (a tariff of 3 beside \
three rows), are one mark per row: one 1-mark point per row, together reaching the tariff. Where the \
rows are not as many as the tariff, or the cell prints a band that gives the whole tariff only when \
every row is right ("all three correct = 1 mark"), keep the whole table as ONE point worth the \
tariff. A graded band, and one total printed as a lone "(N)" line under rows that carry no mark of \
their own, are never read: see REFUSE.
- A heading that carries marks (for example "method ;;;" or "constant variables ;;") is never a \
point; its marks cap the lines under it (see below).
- Never invent, merge or drop a point.

GUIDANCE
The request names the guidance column when there is one. It is kept on the question as printed; \
do not turn its lines into points.
- Text printed after R, "reject" or "not accepted" is one string in "reject"; text printed after \
I or "ignore" is one string in "ignore". Copy each string as printed, without its R / I / "reject" \
/ "ignore" marker, and never a string the guidance does not print. Both lists are [] when the \
guidance prints none.
- Text printed after A, "allow" or "accept" is an "accept" string of the point it allows.
- A rule about marks is a node, not a string: see the phrases below. Do not put "R each \
additional tick" in "reject".

RULE GRAMMAR (exact JSON)
{"kind":"point","point_id":"p3"}
{"kind":"sum","children":[...],"cap":N}   (cap optional)
{"kind":"best","children":[...]}          (at least 2 children)
{"kind":"cover","children":[...],"each":1,"extra":N}   (at least 2 children, one per section)
{"kind":"penalty","base":{...},"extras":[{"kind":"point","point_id":"p4"}],"allowed":N,"per":1}
Every point with positive marks appears exactly once. The root reaches the question maximum.

PRINTED PHRASE -> NODE
- "any N from", "max N", "maximum of N" over listed points -> a sum with "cap": N over them.
- "one mark from each section and any other N" -> cover (each 1, extra N), one child per section, \
each child a sum of that section's points.
- "either ... OR ..." whole methods -> best of sums, one sum per method; a point printed in both \
methods is repeated with a new id in each.
- numbered slots such as "3, 4 and 5 variables kept constant ;;;" or "7,8 type of juice / volume" \
-> each listed option is its own 1-mark point, grouped in a sum with "cap" = the number of slots.
- a heading ending in ";;" or ";;;" over a list of lines -> a sum with "cap" = the number of ";" \
over the lines under that heading, bulleted or numbered, up to the next heading line or the end of \
the cell. A numbered line printed above the heading, with its own ";", stays outside that sum.
- two separately marked lines joined by OR where only one may score -> best. "A / B" or "A OR B" \
inside one marked line -> one point holding both wordings.
- "-1 for each extra / incorrect answer beyond N" -> penalty: "base" scores the right answers, \
"extras" are the printed wrong answers as zero-mark points (each appears only there), "allowed" is N.
- "R each additional tick / circle / line / letter / answer" (a tick table, a pick, or N answers \
asked for) -> the same penalty: "base" is the sum of the creditable rows, "extras" are the printed \
rows that are not creditable (no tick) as zero-mark points, "allowed" is the question's marks. \
When the cell prints no such rows (the scheme lists only the right answers), still write the \
penalty: its only extra is ONE zero-mark point whose text is the printed guidance wording, for \
example "each additional circle", and "allowed" is the question's marks. Never leave the penalty \
out of a cell that prints "R each additional ...": a flat sum would give a student's extra answer \
a mark the scheme takes away.
- "not in combination with", "not awarded in combination with", "only once", "MP2 OR MP3/4" over \
points that may not both score -> a best over exactly those points, inside the sum that holds the \
other points; only the best of them counts.
- points that together exceed the question's marks -> wrap the root in a sum with "cap" = the \
question's marks.

REPLY
Only a JSON object, no prose, no code fence:
{"question_id":"<id>","marks":<n>,"points":[{"id":"p1","text":"...","marks":1,"accept":[],\
"underlined":[],"owtte":false}],"rule":{"version":1,"root":{...}},"reject":[],"ignore":[]}
No other keys anywhere.

REFUSE
Some cells cannot be read without inventing marks that the page does not print. For those cells, \
and only those, reply with just {"question_id":"<id>","refuse":"<code>"} and nothing else; the cell \
then goes to a person. The codes:
- "block_mark": the page prints ONE mark total for a table or a block of lines (a lone "(3)" or "[3]" \
under the rows) and no row or line has a mark of its own. The page does not say how the total \
splits (per row, per column, or only when all are right), so never give each row a mark.
- "graded_band": the page prints a band that gives fewer marks for fewer right rows or answers \
("all three correct = 2 marks" beside "two correct = 1 mark"). One point worth the tariff scores a \
partial answer 0, and the rule grammar has no band node.
Do not refuse a cell you can read. Rows that each carry a mark of their own (";", a tick, "(1)", \
"M1"), an "any N from" list with a total, and a band that gives the whole tariff only when every row \
is right ("all three correct = 1 mark", read as ONE point worth the tariff) are read as printed.

WORKED EXAMPLES (invented text)
"""

AI_READ_SYSTEM_V5: Final = (
    _SYSTEM_HEAD_V5 + _examples_block(AI_READ_EXAMPLES_V5, labelled=True) + "\n"
)

#: The system text of each prompt version.
AI_READ_SYSTEMS: Final = {
    FROZEN_PROMPT_VERSION: AI_READ_SYSTEM_V3,
    "ai-read-4": AI_READ_SYSTEM_V4,
    "ai-read-5": AI_READ_SYSTEM_V5,
}

#: The text a run reads with: the version named by :data:`AI_READ_PROMPT_VERSION`.
AI_READ_SYSTEM: Final = AI_READ_SYSTEMS[AI_READ_PROMPT_VERSION]


def prompt_sha256(version: str = AI_READ_PROMPT_VERSION) -> str:
    """The sha256 of a version's system text, hex (``KeyError`` for a version that is not here)."""
    return hashlib.sha256(AI_READ_SYSTEMS[version].encode()).hexdigest()


def ai_read_user_text(refusal: StructureRefusal, version: str = AI_READ_PROMPT_VERSION) -> str:
    """The request's user text for one refused leaf."""
    reason = REASON_PLAIN.get(refusal.reason, REASON_PLAIN["other"])
    rows = _rows_as_extracted(
        refusal.text, refusal.guidance, labelled=version != FROZEN_PROMPT_VERSION
    )
    return (
        f"Question {refusal.question_id} ({refusal.marks} marks). "
        f"The parser could not score its structure: {reason}.\n"
        f"{rows}.\n"
        f"Read the printed question {refusal.question_id} on the pages above and reply with the "
        "JSON object."
    )


def correction_line(first_error: str) -> str:
    """The line added to the request for the one corrective retry."""
    return f"Your last reply was not valid: {first_error}. Reply with the JSON object only."


def example_stems_in_split(split_stems: Collection[str]) -> list[str]:
    """The example stems (of any prompt version) that are inside the measured split (must be empty)."""
    return sorted(
        {
            e.stem
            for e in (*AI_READ_EXAMPLES, *AI_READ_EXAMPLES_V4, *AI_READ_EXAMPLES_V5)
            if e.stem is not None and e.stem in set(split_stems)
        }
    )
