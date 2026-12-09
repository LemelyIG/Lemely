"""The prompt of the offline AI read: one refused mark-scheme question in, points and a rule out.

Only :mod:`lemely.io.ai_read` and its runner import this module. Nothing on a live path does.
The system text is frozen: its sha256 and :data:`AI_READ_PROMPT_VERSION` are written into every
result row, so a changed prompt can never be mistaken for the measured one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection

    from lemely.io.det.refusals import StructureRefusal

__all__ = [
    "AI_READ_EXAMPLES",
    "AI_READ_PROMPT_VERSION",
    "AI_READ_SYSTEM",
    "REASON_PLAIN",
    "AiReadExample",
    "ai_read_user_text",
    "correction_line",
    "example_stems_in_split",
    "prompt_sha256",
]

#: Bump with any change to :data:`AI_READ_SYSTEM`; a measured run records it beside the sha.
AI_READ_PROMPT_VERSION: Final = "ai-read-3"

#: Why the parser could not score a leaf, in words a reader of the page can check.
REASON_PLAIN: Final = {
    "section_coverage": "marks are awarded from each section and then from any section",
    "planning_routes": "the answer gives exclusive methods or routes, each with its own points",
    "local_max": "part of the answer is capped (any N from a list, or a stated maximum)",
    "bare_or": "an OR joins lines and it is not clear which lines are alternatives",
    "multi_mark_pool": "one idea is worth several marks inside a list of ideas",
    "other": "the marks and points do not line up in a way it can prove",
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


def _examples_block() -> str:
    parts: list[str] = []
    for number, example in enumerate(AI_READ_EXAMPLES, start=1):
        parts.append(
            f"Example {number}\n"
            f"Question {example.question_id} ({example.marks} marks). "
            f"The parser could not score its structure: {REASON_PLAIN[example.reason]}.\n"
            f"Its rows as extracted: <<<{example.text}>>>\n"
            f"Reply:\n{json.dumps(example.reply, ensure_ascii=False, separators=(',', ':'))}"
        )
    return "\n\n".join(parts)


_SYSTEM_HEAD: Final = """\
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

AI_READ_SYSTEM: Final = _SYSTEM_HEAD + _examples_block() + "\n"


def prompt_sha256() -> str:
    """The sha256 of :data:`AI_READ_SYSTEM`, hex."""
    return hashlib.sha256(AI_READ_SYSTEM.encode()).hexdigest()


def ai_read_user_text(refusal: StructureRefusal) -> str:
    """The request's user text for one refused leaf."""
    reason = REASON_PLAIN.get(refusal.reason, REASON_PLAIN["other"])
    rows = refusal.text if not refusal.guidance else f"{refusal.text}\n{refusal.guidance}"
    return (
        f"Question {refusal.question_id} ({refusal.marks} marks). "
        f"The parser could not score its structure: {reason}.\n"
        f"Its rows as extracted: <<<{rows}>>>.\n"
        f"Read the printed question {refusal.question_id} on the pages above and reply with the "
        "JSON object."
    )


def correction_line(first_error: str) -> str:
    """The line added to the request for the one corrective retry."""
    return f"Your last reply was not valid: {first_error}. Reply with the JSON object only."


def example_stems_in_split(split_stems: Collection[str]) -> list[str]:
    """The example stems that are inside the measured split (must be empty)."""
    return sorted(
        {e.stem for e in AI_READ_EXAMPLES if e.stem is not None and e.stem in set(split_stems)}
    )
