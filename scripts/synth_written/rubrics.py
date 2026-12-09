"""Load a paper's authored rubrics and check them against its parsed scheme (plan task T4).

A rubric file is ``rubric_data/<stem>.yaml``: ``paper_id`` and ``leaves``, each leaf an
:class:`award.Rubric` without its ``parsed_scheme`` (the loader injects that from the corpus).
:func:`check_paper` reports every problem it finds, so an author fixes them in one pass; an
authored rubric that checks clean is the only input the truth rows are computed from.

Run ``python -m scripts.synth_written.rubrics check <stem>...`` (or ``all``) to check files.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import yaml
from pydantic import ValidationError

from scripts.synth_written import award, schemes

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

DATA_DIR = Path(__file__).resolve().parent / "rubric_data"
SCHEME_DIR = Path(__file__).resolve().parents[2] / "corpus" / "mark-schemes"

ANSWER_TYPES = frozenset(
    {
        "numeric_unit",  # a number with a unit (Physics calculation)
        "numeric",  # a number, no unit (Maths value, count, angle written as a number)
        "algebra",  # an expression, equation or inequality
        "equation",  # a chemical formula or equation (a point with ``chem``)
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
        "x_label_ok",
        "y_label_ok",
        "max_residual_squares",
        "rms_residual_squares",
        "max_gap_mm",
        "curvature_squares",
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
        "sf_min",
        "sf_max",
        "sf_spread",
        "dp_spread",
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
        "mol/dm\N{SUPERSCRIPT THREE}",
        "g/dm\N{SUPERSCRIPT THREE}",
        "dm\N{SUPERSCRIPT THREE}",
        "kJ/mol",
        "cm\N{SUPERSCRIPT THREE}/min",
        "mol",
        "rad",
    }
)

# What an unsupported stub's reason says is missing, as the capability it is counted under. Each
# keyword is a regular expression matched as a whole word, so Physics wording such as
# "transformer" or "rotating coil" is not read as a transformation. The first capability with a
# matching keyword wins, so list the more specific one first; a reason that matches none is
# counted as "other" so the report shows it needs a name.
CAPABILITY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "inequality_region": (r"inequalit(?:y|ies)",),
    "venn_shading": (r"venn",),
    "transformations": (r"(?:transformation|translation|reflection|rotation|enlargement)s?",),
    "sketch": (r"sketch(?:es|ing)?",),
    "table_follow_through": (r"follow[- ]through",),
}
# A capability named here only applies to papers of these syllabuses: "reflection" is a
# transformation on a Mathematics paper and a ray diagram on a Physics one.
CAPABILITY_SYLLABI: dict[str, tuple[str, ...]] = {"transformations": ("0580",)}
OTHER_CAPABILITY = "other"
_CAPABILITY_PATTERNS = {
    capability: re.compile(r"\b(?:" + "|".join(keywords) + r")\b")
    for capability, keywords in CAPABILITY_KEYWORDS.items()
}

_FILE_KEYS = frozenset({"paper_id", "leaves"})
_CLEAN_CANNOT_BE_PROVED = ("lacks", "is false", "cannot be verified")


class RubricError(ValueError):
    """A paper's rubric file has problems; the message lists every one."""


def capability_of(reason: str, paper_id: str | None = None) -> str:
    """The capability an unsupported stub's reason names, or ``other`` when it names none.

    Given the paper's stem, a capability tied to certain syllabuses is skipped on any other.
    """
    text = reason.lower()
    syllabus = paper_id.split("_", 1)[0] if paper_id else None
    for capability, pattern in _CAPABILITY_PATTERNS.items():
        only = CAPABILITY_SYLLABI.get(capability)
        if only and syllabus is not None and syllabus not in only:
            continue
        if pattern.search(text):
            return capability
    return OTHER_CAPABILITY


@dataclass(frozen=True)
class UnsupportedLeaf:
    """An excluded leaf retained for coverage accounting."""

    paper_id: str
    leaf_id: str
    tariff: int
    reason: str

    @property
    def capability(self) -> str:
        return capability_of(self.reason, self.paper_id)


@dataclass(frozen=True)
class CapabilityCoverage:
    """The leaves and marks that one missing capability keeps out of the truth rows."""

    capability: str
    leaves: int
    marks: int

    def share_of(self, total_marks: int) -> float:
        return self.marks / total_marks if total_marks else 0.0


@dataclass(frozen=True)
class Coverage:
    """Unsupported marks per capability over the papers that check clean.

    A paper that is missing or has problems is listed in ``skipped`` and left out of every total.
    """

    papers: tuple[str, ...]
    skipped: tuple[str, ...]
    total_marks: int
    unsupported_marks: int
    by_capability: tuple[CapabilityCoverage, ...]

    @property
    def unsupported_share(self) -> float:
        return self.unsupported_marks / self.total_marks if self.total_marks else 0.0


class _Checked(NamedTuple):
    rubrics: list[award.Rubric]
    unsupported: list[UnsupportedLeaf]
    problems: list[str]
    maximum_mark: int | None


def _unsupported_problems(leaf: dict[str, Any], parsed: schemes.ParsedLeaf) -> list[str]:
    name = parsed.id
    problems = []
    keys = {"leaf_id", "tariff", "status", "reason"}
    if set(leaf) != keys:
        problems.append(f"{name}: unsupported stub must contain exactly {sorted(keys)}")
    if type(leaf.get("tariff")) is not int or leaf.get("tariff") != parsed.marks:
        problems.append(f"{name}: unsupported tariff must equal the parsed leaf's {parsed.marks}")
    reason = leaf.get("reason")
    if not isinstance(reason, str) or not reason.strip() or "\n" in reason or "\r" in reason:
        problems.append(f"{name}: unsupported reason must be a nonempty single line")
    return problems


def _reason(error: ValidationError) -> str:
    parts = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"])
        text = str(item["msg"]).removeprefix("Value error, ")
        parts.append(f"{where}: {text}" if where else text)
    return "; ".join(parts)


def _parsed_block(leaf: schemes.ParsedLeaf) -> dict[str, Any]:
    block: dict[str, Any] = {
        "marks": leaf.marks,
        "answer_points": [award.AnswerPoint.model_validate(p) for p in leaf.points],
    }
    if leaf.scoring_rule is not None:
        block["scoring_rule"] = leaf.scoring_rule
    return block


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
    stubs: frozenset[str],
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
            f"{name}: tariff {leaf.get('tariff')!r} differs from "
            f"the parsed leaf's {parsed_leaf.marks}"
        )
    try:
        rubric = award.Rubric.model_validate({**leaf, "parsed_scheme": _parsed_block(parsed_leaf)})
    except ValidationError as error:
        return None, [*problems, f"{name}: {_reason(error)}"]
    problems += _fidelity_problems(leaf, rubric, name)
    problems += _content_problems(rubric, name, earlier, set(paper_leaves), stubs)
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
    rubric: award.Rubric,
    name: str,
    earlier: Sequence[str],
    paper_leaves: set[str],
    stubs: frozenset[str],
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
        elif source in stubs:
            problems.append(
                f"{name}: ft_from leaf {source!r} is unsupported, so it has no answer to follow"
            )
    return problems


def _check(stem: str, data_dir: Path, scheme: schemes.ParsedScheme | None) -> _Checked:
    data, problems = _read(stem, data_dir)
    if data is None:
        return _Checked([], [], problems, None)
    parsed = scheme or schemes.load_scheme(SCHEME_DIR, stem)
    marked = [leaf for leaf in parsed.leaves if leaf.marks > 0]
    by_id = {leaf.id: leaf for leaf in marked}
    seen: list[str] = []
    rubrics: list[award.Rubric] = []
    unsupported: list[UnsupportedLeaf] = []
    stubs = frozenset(
        str(leaf.get("leaf_id"))
        for leaf in data["leaves"]
        if isinstance(leaf, dict) and leaf.get("status") == "unsupported"
    )
    for leaf in data["leaves"]:
        leaf_id = leaf.get("leaf_id") if isinstance(leaf, dict) else None
        if leaf_id in seen:
            problems.append(f"{leaf_id}: leaf appears twice")
            continue
        seen.append(str(leaf_id))
        if leaf_id not in by_id:
            problems.append(f"{leaf_id}: leaf is not in the parsed scheme")
            continue
        if leaf.get("status") == "unsupported":
            found = _unsupported_problems(leaf, by_id[leaf_id])
            problems += found
            if not found:
                unsupported.append(UnsupportedLeaf(stem, leaf_id, leaf["tariff"], leaf["reason"]))
            continue
        earlier = [item.id for item in marked[: marked.index(by_id[leaf_id])]]
        rubric, found = _leaf_problems(leaf, by_id[leaf_id], earlier, by_id, stubs)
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
    unsupported.sort(key=lambda leaf: position[leaf.leaf_id])
    tariffs = [
        leaf["tariff"]
        for leaf in data["leaves"]
        if isinstance(leaf, dict) and isinstance(leaf.get("tariff"), int)
    ]
    if sum(tariffs) != parsed.maximum_mark:
        problems.append(
            f"{stem}: tariffs add to {sum(tariffs)}, but the paper total is {parsed.maximum_mark}"
        )
    return _Checked(rubrics, unsupported, problems, parsed.maximum_mark)


def check_paper(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[str]:
    """Every problem with ``stem``'s rubric file as readable lines; empty means it checks clean."""
    return _check(stem, data_dir or DATA_DIR, scheme).problems


def _checked(
    stem: str, data_dir: Path | None, scheme: schemes.ParsedScheme | None
) -> tuple[list[award.Rubric], list[UnsupportedLeaf]]:
    checked = _check(stem, data_dir or DATA_DIR, scheme)
    if checked.problems:
        problems = checked.problems
        raise RubricError(f"{stem}: {len(problems)} problem(s)\n" + "\n".join(problems))
    return checked.rubrics, checked.unsupported


def load_rubrics(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[award.Rubric]:
    """The paper's supported rubrics in scheme order, each with its parsed scheme.

    Unsupported stubs are left out so no truth row can be built from them; refuses any problem.
    """
    return _checked(stem, data_dir, scheme)[0]


def unsupported_leaves(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[UnsupportedLeaf]:
    """The leaves excluded as unsupported, in scheme order, for coverage reporting."""
    return _checked(stem, data_dir, scheme)[1]


def _marks(count: int) -> str:
    return f"{count} mark{'s' if count != 1 else ''}"


def _percent(share: float) -> str:
    return f"{100 * share:.1f}%"


def _report_lines(stem: str, checked: _Checked) -> list[str]:
    problems = checked.problems
    lines = [f"{stem}: {'ok' if not problems else f'{len(problems)} problem(s)'}"]
    lines += [f"  {problem}" for problem in problems]
    lines += [
        f"  unsupported {leaf.leaf_id}: {_marks(leaf.tariff)} [{leaf.capability}] {leaf.reason}"
        for leaf in checked.unsupported
    ]
    return lines


def report_paper(
    stem: str, *, data_dir: Path | None = None, scheme: schemes.ParsedScheme | None = None
) -> list[str]:
    """The checker's lines for one paper: its status, every problem, then its unsupported stubs."""
    return _report_lines(stem, _check(stem, data_dir or DATA_DIR, scheme))


def _coverage_of(results: Sequence[tuple[str, _Checked]]) -> Coverage:
    counted = [(stem, checked) for stem, checked in results if not checked.problems]
    leaves: dict[str, list[UnsupportedLeaf]] = {}
    for _, checked in counted:
        for leaf in checked.unsupported:
            leaves.setdefault(leaf.capability, []).append(leaf)
    by_capability = sorted(
        (
            CapabilityCoverage(name, len(items), sum(leaf.tariff for leaf in items))
            for name, items in leaves.items()
        ),
        key=lambda item: (-item.marks, item.capability),
    )
    return Coverage(
        papers=tuple(stem for stem, _ in counted),
        skipped=tuple(stem for stem, checked in results if checked.problems),
        total_marks=sum(checked.maximum_mark or 0 for _, checked in counted),
        unsupported_marks=sum(item.marks for item in by_capability),
        by_capability=tuple(by_capability),
    )


def coverage(
    stems: Iterable[str],
    *,
    data_dir: Path | None = None,
    parsed: Mapping[str, schemes.ParsedScheme] | None = None,
) -> Coverage:
    """Unsupported leaves and marks per capability, and their share of the papers' total marks."""
    return _coverage_of(
        [
            (stem, _check(stem, data_dir or DATA_DIR, (parsed or {}).get(stem)))
            for stem in dict.fromkeys(stems)
        ]
    )


def format_coverage(report: Coverage) -> list[str]:
    """The coverage summary as the checker prints it."""
    lines = [
        f"coverage: {report.unsupported_marks} of {report.total_marks} marks unsupported "
        f"({_percent(report.unsupported_share)}) across {len(report.papers)} paper(s)"
    ]
    lines += [
        f"  {item.capability}: {item.leaves} {'leaf' if item.leaves == 1 else 'leaves'}, "
        f"{_marks(item.marks)} ({_percent(item.share_of(report.total_marks))})"
        for item in report.by_capability
    ]
    if report.skipped:
        lines.append("skipped, not counted: " + ", ".join(report.skipped))
    return lines


def main(
    argv: Sequence[str] | None = None,
    *,
    data_dir: Path | None = None,
    parsed: Mapping[str, schemes.ParsedScheme] | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else None
    if (command == "check" and len(args) < 2) or command not in {"check", "coverage"}:
        print(
            "usage: python -m scripts.synth_written.rubrics check <stem>... | all\n"
            "       python -m scripts.synth_written.rubrics coverage [<stem>... | all]"
        )
        return 2
    names = args[1:]
    stems = list(schemes.PAPERS) if names in ([], ["all"]) else list(dict.fromkeys(names))
    results = [
        (stem, _check(stem, data_dir or DATA_DIR, (parsed or {}).get(stem))) for stem in stems
    ]
    if command == "check":
        for stem, checked in results:
            print("\n".join(_report_lines(stem, checked)))
    print("\n".join(format_coverage(_coverage_of(results))))
    # Both commands fail when a paper is skipped: its marks are missing from the coverage figure.
    return 1 if any(checked.problems for _, checked in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
