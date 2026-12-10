"""Split one multi-mark scheme point into the ideas a candidate earns marks for.

Marking awards each :class:`AnswerPoint` all or nothing, so a point's tariff
must be what one creditable idea is worth. Science schemes print several ideas
in one cell beside one tariff:

* biology closes each idea with ``;`` (`0610_m19_ms_32` 2(a): five ideas, 5);
* chemistry prints ``(1)`` after each idea (`5070_s19_ms_31` question 2);
* chemistry and physics number them ``M1``/``MP1`` at line starts;
* "any N from:" lists more ideas than marks.

Left whole, such a cell is a 0-or-N point: four of five ideas scores 0.

The split is only made when the printed markers account for the tariff.
More ideas than marks become an ``is_optional`` pool, which
:func:`lemely.core.point_groups.group_points` caps at what the question has
left: the printed tariff is the cap, with or without "any three from:".
Anything else that shows several ideas (fewer marked ideas than marks, two
caps, a graded sub-tariff) raises :class:`Ambiguous`; the caller rejects the
scheme, because a guessed split mis-marks silently while the paper total
still reconciles.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from lemely.io.det.refusals import (
    BARE_OR,
    LABEL_SLIDE,
    LOCAL_MAX,
    MULTI_MARK_POOL,
    OTHER,
    PLANNING_ROUTES,
    SECTION_COVERAGE,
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
_NUMBER = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"
# "any three from:", "total of four from:", "Any two mistakes ... from:"
_POOL_RE = re.compile(
    r"^[^\S\n]*(?:any|total\s+of)\s+" + _NUMBER + r"\b[^\n:;]*?(?:from\s*:?|:)[^\S\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
_MAX_RE = re.compile(r"\bmax(?:imum)?\.?\s*(?:of\s+)?" + _NUMBER + r"\b", re.IGNORECASE)
# A quantity ("a total of 5 cm³", "any four times") is not a cap.
_QUANTITY = (
    r"(?!\s+times\b)"
    r"(?!\s*(?:(?:cm|mm|dm|km|mg|kg|g|mol|min|s|h|ml|l|v|j|kj|pa|kpa|atm|k)(?![a-z])|°|%))"
)
# A cap stated anywhere in a line ("Box 2: any one from", "gaps 2 and 3, any two from:").
_ANY_N_RE = re.compile(r"\b(?:any|total\s+of)\s+" + _NUMBER + r"\b" + _QUANTITY, re.IGNORECASE)
# A heading line that closes one idea and belongs to the next ("(1)\nhydrogen", ";\noxygen").
_TRAILING_HEADING_RE = re.compile(r"(?:\(\d\)|;)[^\S\n]*\n[^\S\n]*[A-Za-z][A-Za-z ]{0,25}$")
# A line that opens with a mark code ("M1 13.5°C at 120 seconds:"): an answer, not a heading.
_MARK_LINE_RE = re.compile(r"[MABCD]{1,2}\d{1,2}\b")
# An idea that is only a bracketed note: "(needed to penetrate egg)".
_NOTE_ONLY_RE = re.compile(r"\([^()]*\)")
# A line that opens with an operator: the middle line of a stacked fraction ("x 100 OR 21%").
_OPERATOR_LINE_RE = re.compile(r"[\u00d7\u00f7=+]|x\s")
# "or" printed in lower case on a line of its own: CAIE writes the alternative marker both ways.
_LOWER_OR_LINE_RE = re.compile(r"^([^\S\n]*)or([^\S\n]*)$", re.MULTILINE)
_EACH_SECTION_RE = re.compile(r"\bfrom each section\b", re.IGNORECASE)
_ROUTE_SPLIT_RE = re.compile(r"^[^\S\n]*OR[^\S\n]*$", re.MULTILINE)
_PLANNING_ROUTE_RE = re.compile(r"^\s*either\s+[-\u2013\u2014]", re.IGNORECASE)
_PAIR_HEADING_RE = re.compile(r"^\s*any pair from:\s*", re.IGNORECASE)
_PAIR_ROLE_RE = re.compile(r"^\s*(statement|explanation):\s*", re.IGNORECASE | re.MULTILINE)
_SEMICOLONS_RE = re.compile(r";(?:\s*;)*")
# "(1)" after an idea. Glued to a number it is a significant figure ("0.04(0)",
# "0.122(4) mol") unless it ends the line ("Average = 22.4(1)").
_BRACKET_MARK_RE = re.compile(r"(?<![\d.])\((\d)\)|(?<=\d)\((\d)\)(?=[^\S\n]*$)", re.MULTILINE)
_NUMBERED_RE = re.compile(r"^[^\S\n]*MP?\s?(\d+)\b", re.MULTILINE)
# A line that opens with a plain point number ("6 Q is one cell thick ..."): the mark scheme
# numbers its points, and each one should carry its own terminator.
_POINT_NUMBER_RE = re.compile(r"^[^\S\n]*(\d{1,2})[^\S\n]+[A-Za-z(]", re.MULTILINE)
_BULLET_RE = re.compile(r"[•]")
# "ora" (or reverse argument) printed after an idea's marker, on the same line or the next, is
# part of that idea. It is never the start of the next one.
_LEADING_ORA_RE = re.compile(r"ora\b[^\S\n]*(?:\n|$)", re.IGNORECASE)
# Text after the last marker that qualifies the idea before it, not a new idea.
_TRAILING_NOTE_RE = re.compile(
    r"^(?:ora\b|e\.g\.|AW\b|AVP\b|ecf\b|allow\b|accept\b|ignore\b|reject\b|note\b|[ARI]\s|[(\[])",
    re.IGNORECASE,
)
# Sub/superscripts and fraction denominators the PDF drops onto their own
# line ("2", "r 4", "n 2n 3 6", "0.748 to 0.748"): no word of three letters.
_RESIDUE_RE = re.compile(r"(?:(?![A-Za-z]{3})\S)+(?:\s+(?:(?![A-Za-z]{3})\S)+)*")


class Ambiguous(ValueError):
    """The cell shows several ideas but its marks cannot be attributed to them.

    ``reason`` is the refusal code (:mod:`lemely.io.det.refusals`) for the structure the
    cell needs.
    """

    def __init__(self, message: str, reason: str = OTHER) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Idea:
    text: str
    marks: int
    pooled: bool = False


def _number(token: str) -> int:
    return _NUMBER_WORDS.get(token.lower()) or int(token)


def _by_terminator(
    text: str, pattern: re.Pattern[str], *, bracket: bool, graded: bool = False
) -> list[Idea]:
    """Ideas closed by a marker printed AFTER them (``;`` or ``(1)``).

    *graded* accepts any bracketed value; a ``(0)`` step is kept as text on
    the idea before it.
    """
    ideas: list[Idea] = []
    position = 0
    for match in pattern.finditer(text):
        body = text[position : match.start()].strip()
        position = match.end()
        if ideas and (note := _LEADING_ORA_RE.match(body)):
            last = ideas[-1]
            ideas[-1] = Idea(f"{last.text}\n{note.group().strip()}", last.marks)
            body = body[note.end() :].strip()
        if bracket:
            marks = int(match.group(1) or match.group(2))
            if graded and marks == 0:
                if not ideas or not body:
                    raise Ambiguous("a zero step with nothing above it")
                last = ideas[-1]
                ideas[-1] = Idea(f"{last.text}\n{body} (0)", last.marks)
                continue
            if marks != 1 and not graded:
                # "Accuracy (6)" is a graded scale, not six ideas.
                raise Ambiguous(f"a bracketed sub-tariff of {marks} cannot be one idea")
        else:
            marks = match.group(0).count(";")
        if body:
            ideas.append(Idea(body, marks))
        elif ideas:
            last = ideas[-1]
            ideas[-1] = Idea(last.text, last.marks + marks)
        else:
            raise Ambiguous("a mark marker with no idea before it")
    rest = text[position:].strip()
    if rest:
        if not ideas:
            return []
        last_is_open = ideas[-1].text.strip().upper() == "AVP"  # "AVP ; e.g. ..."
        if not (last_is_open or _TRAILING_NOTE_RE.match(rest) or _RESIDUE_RE.fullmatch(rest)):
            raise Ambiguous("text after the last marked idea has no marker of its own")
        last = ideas[-1]
        ideas[-1] = Idea(f"{last.text}\n{rest}", last.marks)
    return ideas


def _by_leader(text: str, pattern: re.Pattern[str], *, numbered: bool) -> tuple[str, list[Idea]]:
    """Ideas opened by a marker printed BEFORE them (``M1``, a bullet)."""
    matches = list(pattern.finditer(text))
    if numbered:
        numbers = [int(m.group(1)) for m in matches]
        if any(b != a + 1 for a, b in pairwise(numbers)):
            raise Ambiguous("numbered marking points are not consecutive")
    ideas: list[Idea] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        start = match.start() if numbered else match.end()
        body = text[start:end].strip()
        if not body:
            raise Ambiguous("an empty listed idea")
        ideas.append(Idea(body, 1))
    return (text[: matches[0].start()].strip() if matches else text.strip()), ideas


def _mode(text: str) -> str | None:
    numbered = [int(m.group(1)) for m in _NUMBERED_RE.finditer(text)]
    if len(numbered) >= 2:
        return "numbered"
    if len(_SEMICOLONS_RE.findall(text)) >= 2:
        return "semicolon"
    if len(_BRACKET_MARK_RE.findall(text)) >= 2:
        return "bracket"
    if len(_BULLET_RE.findall(text)) >= 2:
        return "bullet"
    return None


def _ideas(text: str, mode: str) -> list[Idea]:
    """The ideas in *text*; a leading category label stays on the first idea."""
    if mode == "semicolon":
        return _by_terminator(text, _SEMICOLONS_RE, bracket=False)
    if mode == "bracket":
        return _by_terminator(text, _BRACKET_MARK_RE, bracket=True)
    heading, ideas = _by_leader(
        text, _NUMBERED_RE if mode == "numbered" else _BULLET_RE, numbered=mode == "numbered"
    )
    if heading and ideas:
        ideas[0] = Idea(f"{heading}\n{ideas[0].text}", ideas[0].marks)
    return ideas


def _or_joins_wordings(text: str, mode: str | None) -> bool:
    """A terminator applies to both wordings if the OR falls inside its criterion."""
    if mode not in ("semicolon", "bracket"):
        return False
    pattern = _SEMICOLONS_RE if mode == "semicolon" else _BRACKET_MARK_RE
    start = 0
    for mark in pattern.finditer(text):
        wordings = _ROUTE_SPLIT_RE.split(text[start : mark.start()])
        start = mark.end()
        if len(wordings) == 1:
            continue
        if any(not wording.strip() for wording in wordings):
            return False
        if re.fullmatch(r"(?:ora|AW|AVP|ecf)[\s.]*", wordings[0].strip(), re.IGNORECASE):
            return False
    # A terminator must follow the final OR. Otherwise the last branch has no tariff.
    return not _ROUTE_SPLIT_RE.search(text[start:])


def split_ideas(text: str, marks: int, *, strict: bool = False) -> list[Idea] | None:
    """Ideas of a *marks*-mark point, or ``None`` when it shows a single idea.

    Raises :class:`Ambiguous` when several ideas are visible but the printed
    markers do not account for *marks*.

    With *strict* (``SubjectProfile.strict_science_shapes``) it also raises when a cap is
    stated that the split would not apply ("Box 2: any one from"), and when a heading or a label
    sits in the wrong idea (an idea that ends in a heading is a ``label_slide``, not a cap).
    """
    if strict:
        text = _LOWER_OR_LINE_RE.sub(r"\1OR\2", text)
        extra = _unconsumed_cap(text)
        if extra is not None:
            raise Ambiguous(f'a cap ("{extra}") stated where the split cannot apply it', LOCAL_MAX)
    ideas = _split_ideas(text, marks)
    if strict and ideas:
        _refuse_misplaced_text(ideas)
        _refuse_merged_numbered_points(ideas)
    return ideas


def _unconsumed_cap(text: str) -> str | None:
    """A cap phrase in *text* that is not a whole "any N from:" line, else ``None``."""
    consumed = [m.span() for m in _POOL_RE.finditer(text)]
    for found in _ANY_N_RE.finditer(text):
        start, end = found.span()
        if not any(a <= start and end <= b for a, b in consumed):
            return found.group(0)
    return None


def _refuse_misplaced_text(ideas: list[Idea]) -> None:
    """Raise when an idea ends in a heading, is a lone note, or ends in the next idea's heading."""
    for index, idea in enumerate(ideas):
        body = idea.text.strip()
        if not body:
            continue
        if body.endswith(":") and not _MARK_LINE_RE.match(body.rpartition("\n")[2].strip()):
            raise Ambiguous("an idea that ends in a heading", LABEL_SLIDE)
        if index and (body[0] in ",/" or _NOTE_ONLY_RE.fullmatch(body)):
            raise Ambiguous("an idea that starts mid-phrase or is only a note", LABEL_SLIDE)
        if index + 1 < len(ideas) and _TRAILING_HEADING_RE.search(body):
            raise Ambiguous("an idea that ends in the heading of the next", LABEL_SLIDE)
        first, _, rest = body.partition("\n")
        # A lone number line on top of an operator line is the numerator of that idea's own
        # fraction ("28 / x 100"); on top of anything else it is the denominator or subscript
        # of the idea before, printed below the line that ended it ("132 / 21.2").
        if (
            index
            and rest.strip()
            and len(first) <= 12
            and _RESIDUE_RE.fullmatch(first.strip())
            and not _OPERATOR_LINE_RE.match(rest.lstrip())
        ):
            raise Ambiguous("an idea that starts with the tail of the one before", LABEL_SLIDE)


def _refuse_merged_numbered_points(ideas: list[Idea]) -> None:
    """Raise when one idea holds the next numbered point as well.

    A scheme that numbers its points ("any six from:" over twelve) can omit the ``;`` after one
    of them (0610_s22_ms_43 4b: after point 6), so point 7 reads as the rest of point 6 and a
    candidate who gives both ideas is credited for one. Only a line that opens with the next
    consecutive number counts, and only when at least two ideas are numbered: a number inside a
    line ("2 x 10") or a lone "1 mole" in an unnumbered list is not a point.
    """
    numbered = [m for idea in ideas if (m := _POINT_NUMBER_RE.search(idea.text))]
    if len(numbered) < 2:
        return
    for idea, first in ((i, m) for i in ideas if (m := _POINT_NUMBER_RE.search(i.text))):
        later = idea.text[first.end() :]
        wanted = int(first.group(1)) + 1
        if any(int(m.group(1)) == wanted for m in _POINT_NUMBER_RE.finditer(later)):
            raise Ambiguous(f"numbered point {wanted - 1} holds point {wanted} as well", OTHER)


def _split_ideas(text: str, marks: int) -> list[Idea] | None:
    if _EACH_SECTION_RE.search(text):
        raise Ambiguous("marks from each section require a section-coverage rule", SECTION_COVERAGE)
    if _PLANNING_ROUTE_RE.match(text):
        raise Ambiguous("planning methods must be scored as exclusive routes", PLANNING_ROUTES)
    mode = _mode(_POOL_RE.sub("", text))
    if _ROUTE_SPLIT_RE.search(text):
        if _or_joins_wordings(text, mode):
            text = re.sub(r"\n[^\S\n]*OR[^\S\n]*\n", " or ", text)
        elif mode is not None or _PAIR_ROLE_RE.search(text) or _PAIR_HEADING_RE.match(text):
            raise Ambiguous(
                "bare OR needs a provable split into alternative routes or wordings", BARE_OR
            )
    pools = list(_POOL_RE.finditer(text))
    caps = list(_MAX_RE.finditer(text))
    if len(pools) + len(caps) > 1:
        raise Ambiguous("more than one stated cap in one point", LOCAL_MAX)
    if mode is None:
        if caps:
            raise Ambiguous('"max" with no marker separating the ideas', LOCAL_MAX)
        if pools:
            listed = _slash_list(text, pools, marks)
            if listed is None:
                raise Ambiguous('"any N from" with no marker separating the ideas', LOCAL_MAX)
            return listed
        return None

    if pools:
        pool = pools[0]
        stated = _number(pool.group(1))
        before, after = text[: pool.start()], text[pool.end() :]
        fixed: list[Idea] = []
        label = ""
        if before.strip():
            fixed = (
                _ideas(before, mode) if _mode(before) == mode or _has_marker(before, mode) else []
            )
            if not fixed:
                label = before.strip()  # "(test 1)", "Key variables:"
        listed = _ideas(after, mode)
        if label and listed:
            listed[0] = Idea(f"{label}\n{listed[0].text}", listed[0].marks)
        fixed_marks = sum(i.marks for i in fixed)
        listed_marks = sum(i.marks for i in listed)
        if fixed_marks + stated != marks:
            raise Ambiguous(f'"any {stated} from" does not account for the tariff of {marks}')
        if listed_marks < stated:
            raise Ambiguous(f"fewer marked ideas than the {stated} to choose")
        pooled = listed_marks > stated
        if pooled and any(i.marks != 1 for i in listed):
            raise Ambiguous(
                "a multi-mark idea in a pool needs its own credit rules", MULTI_MARK_POOL
            )
        return fixed + [Idea(i.text, i.marks, pooled) for i in listed]

    ideas = _ideas(text, mode)
    if mode == "semicolon" and any(
        before.marks > 1
        and any(_BULLET_LINE_RE.match(line.strip()) for line in i.text.splitlines())
        for before, i in pairwise(ideas)
    ):
        # "3 and 4 ... max two from ;;" over bullets: the bullets are a pool of
        # the marks above them, not the start of the next ";" idea. (Bullets
        # inside a one-mark idea are wordings of it: "one similarity from:".)
        raise Ambiguous("bulleted answers with no marker of their own")
    if (
        mode == "semicolon"
        and any(idea.marks > 1 for idea in ideas)
        and sum(bool(_LEAD_RE.match(line.strip())) for line in text.splitlines()) >= 2
    ):
        raise Ambiguous(
            "a multi-mark planning heading needs individually marked answers", PLANNING_ROUTES
        )
    if caps and _number(caps[0].group(1)) != marks:
        raise Ambiguous(f'a local "max" needs a cap separate from the tariff of {marks}', LOCAL_MAX)
    if len(ideas) < 2:
        return None
    total = sum(i.marks for i in ideas)
    if total == marks:
        return ideas
    if total > marks:
        # More ideas than marks: the printed tariff is the cap ("state three"
        # is in the question, the scheme lists every creditable answer). A cap
        # stated in the cell must agree with it.
        if any(i.marks != 1 for i in ideas):
            raise Ambiguous(
                "a multi-mark idea in a pool needs its own credit rules", MULTI_MARK_POOL
            )
        return [Idea(i.text, i.marks, True) for i in ideas]
    raise Ambiguous(f"marked ideas are worth {total} against a tariff of {marks}")


def _slash_list(text: str, pools: list[re.Match[str]], marks: int) -> list[Idea] | None:
    """``any two from:`` then ``a / b / c ;;``: one answer per slash, N semicolons.

    ``None`` unless the shape is provable: the heading opens the cell and
    states the whole tariff, the list is closed by exactly that many
    semicolons, and every line break sits beside a slash. A break inside an
    answer would make lines and answers indistinguishable.
    """
    if len(pools) != 1 or text[: pools[0].start()].strip():
        return None
    stated = _number(pools[0].group(1))
    body = text[pools[0].end() :].strip()
    closing = _SEMICOLONS_RE.search(body)
    if stated != marks or closing is None or closing.end() != len(body):
        return None
    if closing.group(0).count(";") != stated:
        return None
    body = body[: closing.start()].strip()
    lines = [line.strip() for line in body.splitlines()]
    if any(not a.endswith("/") and not b.startswith("/") for a, b in pairwise(lines)):
        return None
    answers = [answer.strip() for answer in " ".join(lines).split("/")]
    if len(answers) <= stated or not all(answers):
        return None
    return [Idea(answer, 1, pooled=True) for answer in answers]


def _has_marker(text: str, mode: str) -> bool:
    pattern = {
        "semicolon": _SEMICOLONS_RE,
        "bracket": _BRACKET_MARK_RE,
        "numbered": _NUMBERED_RE,
        "bullet": _BULLET_RE,
    }[mode]
    return pattern.search(text) is not None


def split_sections(text: str, marks: int) -> list[tuple[int | None, list[Idea]]] | None:
    """Headed sections of one cell, each with its own optional ``max N``.

    Ideas before the first heading form an uncapped section.
    ``similarities max two from:`` / ideas / ``differences max two from:`` /
    ideas beside a 4 (`0610_m22_ms_42` 4(a)(i)). Returns ``(cap, ideas)`` per
    section; the cell's tariff caps the whole. ``None`` unless every line is
    provably a heading (it states ``max N`` or ends with ``:``) or one idea
    closed by its own ``;``, an opening "total of N from:" states the tariff,
    at least one section is capped, and the section maxima can reach the
    tariff. A line that is neither could be a wrapped idea, so it rejects.
    """
    if _EACH_SECTION_RE.search(text) or _ROUTE_SPLIT_RE.search(text):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if sum(1 for line in lines if _LEAD_RE.match(line)) >= 2:
        return None  # numbered points: their scope is read by split_plan
    if lines and (opening := _POOL_RE.fullmatch(lines[0])):
        if _number(opening.group(1)) != marks:
            return None
        lines = lines[1:]
    sections: list[tuple[int | None, list[Idea]]] = []
    for line in lines:
        closing = _SEMICOLONS_RE.search(line)
        if closing is not None and closing.end() == len(line):
            body = line[: closing.start()].strip()
            if not body or ";" in body or _MAX_RE.search(body):
                return None
            if not sections:
                sections.append((None, []))  # ideas before any heading stand alone
            sections[-1][1].append(Idea(body, closing.group(0).count(";")))
        elif ";" not in line and ((stated := _MAX_RE.search(line)) or line.endswith(":")):
            sections.append((_number(stated.group(1)) if stated else None, []))
        else:
            return None
    if not sections or any(not ideas for _, ideas in sections):
        return None
    if not any(cap is not None for cap, _ in sections):
        return None
    reachable = 0
    for cap, ideas in sections:
        listed = sum(i.marks for i in ideas)
        if cap is not None and cap > listed:
            return None
        reachable += listed if cap is None else cap
    if reachable < marks:
        return None
    return sections


def split_ladders(text: str, marks: int) -> list[list[Idea]] | None:
    """Bracketed ideas grouped into graded ladders, or ``None`` when not provable.

    ``all readings correct (2)`` / ``1 row or one column incorrect (1)`` is one
    2-mark step with a 1-mark step below it: a candidate earns the best step
    reached (`5070_s20_ms_41` 2(a)). A unit is a single ``(1)`` idea or a
    ``(N)`` idea followed directly by ``(N-1)`` ... ``(1)``. Every larger value
    must start such a ladder, there must be at least one, no "any"/"max" cap
    may be printed, and the units' top steps must add up to the tariff.
    """
    if (
        _POOL_RE.search(text)
        or _MAX_RE.search(text)
        or _EACH_SECTION_RE.search(text)
        or _ROUTE_SPLIT_RE.search(text)
        or _mode(text) != "bracket"
    ):
        return None
    try:
        ideas = _by_terminator(text, _BRACKET_MARK_RE, bracket=True, graded=True)
    except Ambiguous:
        return None
    units: list[list[Idea]] = []
    index = 0
    while index < len(ideas):
        top = ideas[index].marks
        run = [ideas[index]]
        while (
            len(run) < top
            and index + len(run) < len(ideas)
            and ideas[index + len(run)].marks == top - len(run)
        ):
            run.append(ideas[index + len(run)])
        if run[-1].marks != 1:
            return None
        units.append(run)
        index += len(run)
    if all(len(unit) == 1 for unit in units) or sum(unit[0].marks for unit in units) != marks:
        return None
    return units


# "1 ...", "3 and 4 ...", "6 & 7 ...", "3/4/5 ...", "1&2 ...": numbered marking points.
_LEAD_RE = re.compile(r"^(\d+(?:\s*(?:&|and|,|/)\s*\d+)*)\s+(?=\S)")
_BULLET_LINE_RE = re.compile(r"^[•●▪]\s*")
_MP_RANGE_RE = re.compile(r"\bmp\s*(\d+)\s*[-\u2013]\s*(\d+)", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z]{3}")
_BARE_ALTERNATIVE_RE = re.compile(r"^(?:or|either)\b\W*$", re.IGNORECASE)


def split_plan(text: str, marks: int) -> list[tuple[int | None, list[Idea]]] | None:
    """A numbered planning scheme as ``(cap, ideas)`` units, or ``None``.

    `0610_s24_ms_61` question 2: ``1 ... ;`` and ``2 ... ;`` are one mark
    each; ``3 and 4 detail of method ;;`` / ``max two from:`` / bullets is a
    pool of the bullets capped at two; a heading with ``max N`` caps the
    numbered points under it. Numbers and bullets mark where ideas start,
    so a line with neither continues the open idea; after an idea closed by
    ``;`` it is a heading, shown on the next idea. ``None`` unless numbering
    runs 1, 2, 3 ... with no gap, every span of N numbers owns a bullet pool
    of at least N whose stated cap is N, every bullet sits in such a pool,
    a capped heading's ``mp 4-8`` range (or, unprinted, every point up to
    the next heading) is filled, an opening "total of N from:" states the
    tariff, no bare OR outside an open numbered idea, later "any N from" or
    unnumbered ``;`` idea is printed, and the units can reach the tariff. The
    tariff caps the whole.
    """
    if _EACH_SECTION_RE.search(text) or _PLANNING_ROUTE_RE.match(text):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    leads = [_LEAD_RE.match(line) for line in lines]
    bodies = [line[lead.end() :] for line, lead in zip(lines, leads, strict=True) if lead]
    if len(bodies) < 2 or ";" not in text or not all(_WORD_RE.search(b) for b in bodies):
        return None  # not biology notation: a stem-and-leaf diagram's rows are numbered too
    if lines and (opening := _POOL_RE.fullmatch(lines[0])):
        if _number(opening.group(1)) != marks:
            return None
        lines = lines[1:]
    if any(_POOL_RE.fullmatch(line) for line in lines):
        return None
    units: list[tuple[int | None, list[Idea]]] = []
    expected = 1
    heading = ""
    open_idea = False  # the last idea or bullet still takes continuation lines
    span = 0  # marks of the numbered span whose bullet pool is being read
    span_label = ""
    # cap and the numbers it covers; None covers every point up to the next heading
    section: tuple[int, list[int] | None] | None = None
    for line in lines:
        if _BARE_ALTERNATIVE_RE.match(line):
            ideas = units[-1][1] if units else []
            if not (open_idea and ideas and not ideas[-1].pooled):
                return None  # an alternative route, not another wording of one idea
            last = ideas[-1]
            ideas[-1] = Idea(f"{last.text} or", last.marks)
            continue
        lead = _LEAD_RE.match(line)
        if lead:
            numbers = [int(n) for n in re.findall(r"\d+", lead.group(1))]
            if numbers != list(range(expected, expected + len(numbers))):
                return None
            expected += len(numbers)
            if span and len(units[-1][1]) < span:
                return None  # the previous span's pool lists fewer answers than marks
            body = line[lead.end() :]
            closing = _SEMICOLONS_RE.search(body)
            closed = closing is not None and closing.end() == len(body)
            if closed and closing is not None:
                if closing.group(0).count(";") != len(numbers):
                    return None
                body = body[: closing.start()].strip()
            stated = _MAX_RE.search(body)
            label = f"{heading}\n{lead.group(1)} {body}".strip()
            heading = ""
            if len(numbers) > 1:
                if stated and _number(stated.group(1)) != len(numbers):
                    return None
                section = None
                span, span_label = len(numbers), label
                units.append((span, []))
                open_idea = False
                continue
            span = 0
            idea = Idea(label, 1)
            if section is not None and (section[1] is None or numbers[0] in section[1]):
                if section[1] is not None:
                    section[1].remove(numbers[0])
                units[-1][1].append(idea)
            else:
                if section is not None and section[1]:
                    return None  # a heading's mp range left unfinished
                section = None
                units.append((None, [idea]))
            open_idea = not closed
            continue
        bullet = _BULLET_LINE_RE.match(line)
        if bullet:
            if not span:
                return None
            body = line[bullet.end() :].strip().removesuffix(";").strip()
            pool = units[-1][1]
            if not pool and span_label:
                body = f"{span_label}\n{body}"
            pool.append(Idea(body, 1, pooled=True))
            open_idea = True
            continue
        stated = _MAX_RE.search(line)
        if span and not units[-1][1] and line.lower().rstrip(":") in ("e.g.", "e.g"):
            continue  # "5, 6 and 7 named constant variables ;;;" / "e.g." / bullets
        if stated and span and not units[-1][1]:
            if _number(stated.group(1)) != span:
                return None  # "max two from:" under the span it caps
            continue
        if open_idea and not stated and not line.endswith(":"):
            ideas = units[-1][1]
            last = ideas[-1]
            closing = _SEMICOLONS_RE.search(line)
            if closing is not None and closing.end() == len(line):
                if last.pooled or closing.group(0).count(";") != last.marks:
                    return None
                line = line[: closing.start()].strip()
                open_idea = False
            elif ";" in line:
                return None
            ideas[-1] = Idea(f"{last.text}\n{line}", last.marks, last.pooled)
            continue
        if ";" in line:
            return None  # an idea with no number of its own
        if span and len(units[-1][1]) < span:
            return None
        span, open_idea = 0, False
        if stated:
            cap = _number(stated.group(1))
            if section is not None and section[1]:
                return None
            scope = _MP_RANGE_RE.search(line)
            if scope is None:
                section = (cap, None)
            else:
                first, last_number = int(scope.group(1)), int(scope.group(2))
                if first != expected or last_number - first + 1 <= cap:
                    return None
                section = (cap, list(range(first, last_number + 1)))
            units.append((cap, []))
            heading = ""
            continue
        if section is not None and section[1]:
            return None
        section = None
        heading = f"{heading}\n{line}".strip()
    if section is not None and section[1]:
        return None
    if span and len(units[-1][1]) < span:
        return None
    if heading or any(not ideas for _, ideas in units):
        return None
    reachable = sum(
        sum(i.marks for i in ideas) if cap is None else min(cap, sum(i.marks for i in ideas))
        for cap, ideas in units
    )
    if reachable < marks:
        return None
    return [(cap, [Idea(i.text, i.marks) for i in ideas]) for cap, ideas in units]


def split_routes(text: str, marks: int) -> list[list[Idea]] | None:
    """Whole routes separated by a line reading only ``OR``, or ``None``.

    `5070_s24_ms_41` 3(f): ``M1 ... M2 ...`` / ``OR`` / ``M1 ... M2 ...``.
    A candidate is credited by the better route. ``None`` unless every route
    splits on its own into independent ideas worth exactly the tariff.
    """
    parts = _ROUTE_SPLIT_RE.split(text)
    if len(parts) < 2:
        return None
    routes: list[list[Idea]] = []
    for part in parts:
        ideas: list[Idea] | None
        part = _PAIR_HEADING_RE.sub("", part, count=1)
        labels = list(_PAIR_ROLE_RE.finditer(part))
        if marks == 2 and [label[1].lower() for label in labels] == ["statement", "explanation"]:
            start, explanation = labels
            if part[: start.start()].strip():
                return None
            statement_text = part[start.end() : explanation.start()].strip()
            explanation_text = part[explanation.end() :].strip()
            ideas = [Idea(statement_text, 1), Idea(explanation_text, 1)]
            if not all(idea.text for idea in ideas):
                return None
        else:
            try:
                ideas = split_ideas(part, marks)
            except Ambiguous:
                return None
        if not ideas or any(i.pooled for i in ideas) or sum(i.marks for i in ideas) != marks:
            return None
        routes.append(ideas)
    return routes


_M_LEAD_RE = re.compile(r"^MP?\s?(\d+)\b")
# "any two from", "One from", "any three from:"
_SECTION_CAP_RE = re.compile(r"^(?:any\s+)?" + _NUMBER + r"\s+from\b\W*$", re.IGNORECASE)


def split_numbered_sections(text: str, marks: int) -> list[tuple[int | None, list[Idea]]] | None:
    """``M1``-numbered points under capped headings, or ``None``.

    `5070_w25_ms_41` question 4: ``Apparatus`` / ``any two from`` / M1-M4,
    ``Method and measurements`` / ``any three from`` / M5-M8,
    ``Determination`` / ``One from`` / M9-M10, beside a 6. ``None`` unless
    numbering runs M1, M2 ... with no gap, every other line is a cap line or a
    heading directly above one (a line under a point could be its wrapped
    end), every capped section lists more points than its cap, and the
    uncapped points and caps add up to exactly the tariff.
    """
    if _EACH_SECTION_RE.search(text) or _ROUTE_SPLIT_RE.search(text):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    units: list[tuple[int | None, list[Idea]]] = []
    expected, heading = 1, ""
    for index, line in enumerate(lines):
        lead = _M_LEAD_RE.match(line)
        if lead:
            if int(lead.group(1)) != expected:
                return None
            expected += 1
            body = re.sub(r"\s*\(1\)$", "", line)
            if _BRACKET_MARK_RE.search(body) or ";" in body:
                return None
            if not units:
                units.append((None, []))
            units[-1][1].append(Idea(f"{heading}\n{body}".strip(), 1))
            heading = ""
            continue
        cap = _SECTION_CAP_RE.match(line)
        if cap:
            units.append((_number(cap.group(1)), []))
            continue
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if not _SECTION_CAP_RE.match(following):
            return None
        heading = line
    capped = [(cap, ideas) for cap, ideas in units if cap is not None]
    if expected < 3 or not capped or any(not ideas for _, ideas in units):
        return None
    if any(len(ideas) <= cap for cap, ideas in capped):
        return None
    total = sum(len(ideas) if cap is None else cap for cap, ideas in units)
    return units if total == marks else None
