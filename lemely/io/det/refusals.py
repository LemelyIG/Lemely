"""A leaf the deterministic parser refused for its structure, described for an offline read.

``parse_with_refusals`` (see :mod:`lemely.io.det.parser`) returns the parsed rest of a
scheme and one :class:`StructureRefusal` per refused leaf, so the offline AI read can read
only those leaves and splice them back. Nothing here is imported by a live upload path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.core.loose_schemas import QuestionType

# Why a leaf was refused. Each code names the scoring structure the leaf needs.
SECTION_COVERAGE: Final = "section_coverage"  # "one mark from each section and any other N"
PLANNING_ROUTES: Final = "planning_routes"  # exclusive methods or routes with their own points
LOCAL_MAX: Final = "local_max"  # a stated cap that is not the tariff, or an "any N from" pool
BARE_OR: Final = "bare_or"  # an OR with no provable pairing
MULTI_MARK_POOL: Final = "multi_mark_pool"  # a pool idea worth several marks
OTHER: Final = "other"
# The next four are raised only for a subject whose profile sets ``strict_science_shapes``
# (0610 and 5070): shapes the parser reads silently wrong rather than refusing.
TABLE_CELLS: Final = (
    "table_cells"  # an answer grid or tick table: the cell sits in a row and column
)
GUIDANCE_RULE: Final = "guidance_rule"  # printed guidance states a penalty or an exclusion
UNMARKED_ROWS: Final = "unmarked_rows"  # one tariff over several printed rows with no mark per row
LABEL_SLIDE: Final = "label_slide"  # a heading or label sits in the wrong idea
#: The codes only ``strict_science_shapes`` raises. A module that words each reason in plain
#: language (the AI read's ``REASON_PLAIN``) mirrors this set; add a code here and to
#: ``REFUSAL_REASONS`` together.
STRICT_SCIENCE_REASONS: Final = frozenset({TABLE_CELLS, GUIDANCE_RULE, UNMARKED_ROWS, LABEL_SLIDE})
REFUSAL_REASONS: Final = frozenset(
    {
        SECTION_COVERAGE,
        PLANNING_ROUTES,
        LOCAL_MAX,
        BARE_OR,
        MULTI_MARK_POOL,
        OTHER,
        TABLE_CELLS,
        GUIDANCE_RULE,
        UNMARKED_ROWS,
        LABEL_SLIDE,
    }
)

#: A line shorter than this says too little to place a leaf ("1", "A", ";;").
_MIN_LINE = 6


@dataclass(frozen=True)
class StructureRefusal:
    """One leaf left out of the parsed tree (its parent is kept).

    ``question_id`` is not unique within a scheme. A scheme that prints one label on two cells
    (5070_s19_ms_41 3a, 5070_w21_ms_22 9c) gives two refusals with the same id, and one that
    prints a Braille reprint beside the real leaf (5070_w25_ms_22 6a, 7b_ii) gives a refusal
    whose id is also a parsed leaf's. ``pages`` does not tell them apart. A reader that splices
    answers back keys a refusal by ``(question_id, its position among the refusals of that id)``,
    which is the order the cells are printed in, and never lets a refusal replace a parsed leaf.
    """

    question_id: str  # the leaf id exactly as det would emit it ("4", "1b", "2c_i")
    parent_id: str | None
    marks: int  # the tariff det read from the Marks column
    question_type: QuestionType
    text: str  # the answer cell text det assembled, before any splitting
    guidance: str | None
    reason: str  # one of REFUSAL_REASONS
    pages: tuple[int, ...] = ()  # 1-based pages the leaf's rows came from


def _squash(text: str) -> str:
    return " ".join(text.split())


def locate_pages(
    text: str, tables: Sequence[tuple[int, list[list[str | None]]]]
) -> tuple[int, ...]:
    """The 1-based pages a leaf's *text* was read from, ``()`` when none of it is found.

    The parser rewrites rows several times before the leaf is built, so the page is found
    again from the text. Each line of the text sits inside one table cell; the answer is the
    smallest run of consecutive pages that holds every line found anywhere (the earliest run
    when several tie). A generic line such as "any two from:" cannot pull the run away from
    the leaf, because the leaf's other lines keep it to one place.
    """
    lines = list(dict.fromkeys(line for line in map(_squash, text.splitlines()) if line))
    wanted = [line for line in lines if len(line) >= _MIN_LINE] or lines
    cells: dict[int, list[str]] = {}
    for page, table in tables:
        cells.setdefault(page, []).extend(_squash(cell) for row in table for cell in row if cell)
    holders = [
        pages
        for line in wanted
        if (pages := {page for page, found in cells.items() if any(line in c for c in found)})
    ]
    if not holders:
        return ()
    numbers = sorted(cells)
    best = (numbers[0], numbers[-1])  # every page holds every line found
    for first in numbers:
        for last in (n for n in numbers if n >= first):
            if all(any(first <= page <= last for page in pages) for pages in holders):
                if last - first < best[1] - best[0]:
                    best = (first, last)
                break
    return tuple(range(best[0], best[1] + 1))
