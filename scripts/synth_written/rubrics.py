"""Load a paper's authored rubrics and check them against its parsed scheme (plan task T4).

A rubric file is ``rubric_data/<stem>.yaml``: ``paper_id`` and ``leaves``, each leaf an
:class:`award.Rubric` without its ``parsed_scheme`` (the loader injects that from the corpus).
:func:`check_paper` reports every problem it finds, so an author fixes them in one pass; an
authored rubric that checks clean is the only input the truth rows are computed from.

Run ``python -m scripts.synth_written.rubrics check <stem>...`` (or ``all``) to check files.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from scripts.synth_written import award, schemes

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

DATA_DIR = Path(__file__).resolve().parent / "rubric_data"
SCHEME_DIR = Path(__file__).resolve().parents[2] / "corpus" / "mark-schemes"

ANSWER_TYPES = frozenset(
    {
        "numeric_unit",  # a number with a unit (Physics calculation)
        "numeric",  # a number, no unit (Maths value, count, angle written as a number)
        "algebra",  # an expression, equation or inequality
        "short_text",  # a word, phrase or single fact
        "text",  # a sentence or more: explain, describe, suggest
        "drawing",  # a line drawing on a diagram, construction, tree diagram
        "graph",  # plotting, a line or curve on a grid, a gradient read from a graph
        "chart",  # a histogram, bar chart or pie chart
        "table",  # filling a table
        "mixed",  # more than one of the above in one leaf
    }
)

# Measures the renderer reports (diagrams, graphs, curves, charts, tables); a drawing, graph,
# chart or table criterion may only use these, so every criterion can be drawn right or wrong.
MEASURES = frozenset(
    {
        "angle_to_surface_deg",
        "start_offset_mm",
        "miss_mm",
        "count",
        "max_gap_error_deg",
        "inward_fraction",
        "fill_x",
        "fill_y",
        "nice",
        "bad_points",
        "max_offset_squares",
        "balance_difference",
        "width_mm",
        "segments",
        "origin_distance_squares",
        "gradient",
        "span_fraction",
        "labels_drawn",
        "max_deviation_squares",
        "gradient_error",
        "touch_offset_squares",
        "bad_bars",
        "max_edge_error_squares",
        "max_height_error_squares",
        "bad_dividers",
        "max_angle_error_deg",
        "cells_written",
        "inconsistent_entries",
        "max_centre_offset_x",
        "max_centre_offset_y",
        "centre_offset_x",
        "centre_offset_y",
        "inside",
    }
)

# Units a student may spell more than one way: the rubric must say how, so the renderer can.
UNITS_WITH_SPELLINGS = frozenset(
    {
        "\N{DEGREE SIGN}",
        "%",
        "cm",
        "m",
        "mm",
        "km",
        "s",
        "min",
        "h",
        "g",
        "kg",
        "N",
        "J",
        "kJ",
        "W",
        "kW",
        "V",
        "A",
        "Hz",
        "Pa",
        "\N{DEGREE SIGN}C",
        "K",
        "cm\N{SUPERSCRIPT TWO}",
        "cm\N{SUPERSCRIPT THREE}",
        "m\N{SUPERSCRIPT TWO}",
        "m\N{SUPERSCRIPT THREE}",
        "m/s",
        "m/s\N{SUPERSCRIPT TWO}",
        "kg/m\N{SUPERSCRIPT THREE}",
        "g/cm\N{SUPERSCRIPT THREE}",
        "rad",
    }
)

_FILE_KEYS = frozenset({"paper_id", "leaves"})
_CLEAN_CANNOT_BE_PROVED = ("lacks", "is false", "cannot be verified")


class RubricError(ValueError):
    """A paper's rubric file has problems; the message lists every one."""


def _reason(error: ValidationError) -> str:
    parts = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"])
        text = str(item["msg"]).removeprefix("Value error, ")
        parts.append(f"{where}: {text}" if where else text)
    return "; ".join(parts)


def _parsed_block(leaf: schemes.ParsedLeaf) -> dict[str, Any]:
    return {
        "marks": leaf.marks,
        "answer_points": [award.AnswerPoint.model_validate(p) for p in leaf.points],
    }


def _read(stem: str, data_dir: Path) -> tuple[dict[str, Any] | None, list[str]]:
    path = data_dir / f"{stem}.yaml"
    if not path.exists():
        return None, [f"{stem}: no rubric file at {path}"]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        return None, [f"{stem}: the rubric file is not valid YAML: {error}"]
    if not isinstance(data, dict) or not isinstance(data.get("leaves"), list):
        return None, [f"{stem}: the rubric file needs paper_id and a list of leaves"]
    problems = []
    if set(data) - _FILE_KEYS:
        problems.append(f"{stem}: unknown top-level keys {sorted(set(data) - _FILE_KEYS)}")
    if data.get("paper_id") != stem:
        problems.append(f"{stem}: paper_id is {data.get('paper_id')!r}, expected {stem!r}")
    return data, problems


def _leaf_problems(
    leaf: dict[str, Any],
    parsed_leaf: schemes.ParsedLeaf,
    earlier: Sequence[str],
    paper_leaves: Iterable[str],
) -> tuple[award.Rubric | None, list[str]]:
    name = parsed_leaf.id
    problems: list[str] = []
    if "parsed_scheme" in leaf:
        return None, [f"{name}: parsed_scheme is injected from the corpus, do not write it"]
    answer_type = leaf.get("answer_type")
    if answer_type is None:
        problems.append(f"{name}: answer_type is required (one of {sorted(ANSWER_TYPES)})")
    elif answer_type not in ANSWER_TYPES:
        problems.append(f"{name}: answer_type {answer_type!r} is not one of {sorted(ANSWER_TYPES)}")
    if leaf.get("tariff") != parsed_leaf.marks:
        problems.append(
            f"{name}: tariff {leaf.get('tariff')!r} differs from the parsed leaf's {parsed_leaf.marks}"
        )
    try:
        rubric = award.Rubric.model_validate({**leaf, "parsed_scheme": _parsed_block(parsed_leaf)})
    except ValidationError as error:
        return None, [*problems, f"{name}: {_reason(error)}"]
    problems += _fidelity_problems(leaf, rubric, name)
    problems += _content_problems(rubric, name, earlier, set(paper_leaves))
    return rubric, problems


def _fidelity_problems(leaf: dict[str, Any], rubric: award.Rubric, name: str) -> list[str]:
    if rubric.scheme_fidelity == "unverified":
        return [f"{name}: scheme_fidelity must be 'clean' or 'mismatch' (with a fidelity_note)"]
    if rubric.scheme_fidelity != "mismatch":
        return []
    try:
        award.Rubric.model_validate(
            {**leaf, "scheme_fidelity": "clean", "parsed_scheme": rubric.parsed_scheme}
        )
    except ValidationError as error:
        if any(phrase in _reason(error) for phrase in _CLEAN_CANNOT_BE_PROVED):
            return []
        return [f"{name}: clean fails for another reason: {_reason(error)}"]
    return [
        f"{name}: labelled mismatch, but the parsed scheme is consistent with the official "
        "points on every reachable award; label it clean"
    ]


def _content_problems(
    rubric: award.Rubric, name: str, earlier: Sequence[str], paper_leaves: set[str]
) -> list[str]:
    problems: list[str] = []
    for point in rubric.points:
        for criterion in point.criteria:
            if criterion.measure not in MEASURES:
                problems.append(
                    f"{name}: point {point.id} criterion measure {criterion.measure!r} is not "
                    "one the renderer reports"
                )
        unit = point.target.unit if point.target else None
        if unit in UNITS_WITH_SPELLINGS and point.target and not point.target.unit_aliases:
            problems.append(
                f"{name}: point {point.id} unit {unit!r} lists no unit_aliases "
                "(other ways a student writes it)"
            )
    if rubric.ft_from is not None:
        source = rubric.ft_from.leaf
        if source == name:
            problems.append(f"{name}: ft_from names its own leaf; a leaf cannot follow itself")
        elif source not in paper_leaves:
            problems.append(f"{name}: ft_from names leaf {source!r}, which is not in the paper")
        elif source not in earlier:
            problems.append(f"{name}: ft_from leaf {source!r} must be an earlier leaf of the paper")
    return problems


def _check(
    stem: str, data_dir: Path, scheme: schemes.ParsedScheme | None
) -> tuple[list[award.Rubric], list[str]]:
    data, problems = _read(stem, data_dir)
    if data is None:
        return [], problems
    parsed = scheme or schemes.load_scheme(SCHEME_DIR, stem)
    marked = [leaf for leaf in parsed.leaves if leaf.marks > 0]
    by_id = {leaf.id: leaf for leaf in marked}
    seen: list[str] = []
    rubrics: list[award.Rubric] = []
    for leaf in data["leaves"]:
        leaf_id = leaf.get("leaf_id") if isinstance(leaf, dict) else None
        if leaf_id in seen:
            problems.append(f"{leaf_id}: leaf appears twice")
            continue
        seen.append(str(leaf_id))
        if leaf_id not in by_id:
            problems.append(f"{leaf_id}: leaf is not in the parsed scheme")
            continue
        earlier = [item.id for item in marked[: marked.index(by_id[leaf_id])]]
        rubric, found = _leaf_problems(leaf, by_id[leaf_id], earlier, by_id)
        problems += found
        if rubric is not None:
            rubrics.append(rubric)
    problems += [
        f"{leaf.id}: no rubric for this parsed-scheme leaf"
        for leaf in marked
        if leaf.id not in seen
    ]
    position = {leaf.id: i for i, leaf in enumerate(marked)}
    rubrics.sort(key=lambda rubric: position[rubric.leaf_id])
    tariffs = [
        leaf["tariff"]
        for leaf in data["leaves"]
        if isinstance(leaf, dict) and isinstance(leaf.get("tariff"), int)
    ]
    if sum(tariffs) != parsed.maximum_mark:
        problems.append(
            f"{stem}: tariffs add to {sum(tariffs)}, but the paper total is {parsed.maximum_mark}"
        )
    return rubrics, problems


def check_paper(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[str]:
    """Every problem with ``stem``'s rubric file, as readable lines (empty means it checks clean)."""
    return _check(stem, data_dir or DATA_DIR, scheme)[1]


def load_rubrics(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[award.Rubric]:
    """The paper's rubrics in scheme order, each with its parsed scheme; refuses any problem."""
    rubrics, problems = _check(stem, data_dir or DATA_DIR, scheme)
    if problems:
        raise RubricError(f"{stem}: {len(problems)} problem(s)\n" + "\n".join(problems))
    return rubrics


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "check" or len(args) < 2:
        print("usage: python -m scripts.synth_written.rubrics check <stem>... | all")
        return 2
    stems = list(schemes.PAPERS) if args[1:] == ["all"] else args[1:]
    failed = 0
    for stem in stems:
        problems = check_paper(stem)
        print(f"{stem}: {'ok' if not problems else f'{len(problems)} problem(s)'}")
        for problem in problems:
            print(f"  {problem}")
        failed += bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
