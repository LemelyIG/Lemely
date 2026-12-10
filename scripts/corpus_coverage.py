#!/usr/bin/env python3
r"""Coverage check for the bundled corpus: every expected component has a QP and a scheme.

A *component* is one paper variant of one series, for example ``0580_s23_*_22``. The
expected set for a subject follows the series rules of decision 120: Feb/Mar has variant 2
only, May/June and Oct/Nov have variants 1 to 3, from the subject's first year (2019 unless
``lemely.core.coverage_window.FIRST_YEAR_BY_SUBJECT`` says otherwise: 2023 for 0610 and 5070;
``--from-year`` overrides it for every subject) through the newest published series.
Practical papers are left out by choosing the paper numbers (``-s 0625`` means papers 1 to 4;
``-s 5070:1,2`` names its own).

A component is covered when all of these hold:

* ``corpus/manifest.json`` lists ``<code>_<series>_ms_<pv>.json``, the file's SHA-256
  matches, it loads as a ``MarkScheme`` (the same ``load_manifest`` / ``read_scheme`` the
  mark-schemes automation uses), its metadata names the same subject, paper, variant,
  session and year as the filename, and its question ids form a hierarchy (every part's id
  extends its parent's by one piece, so no container is missing and no part is an unprinted
  numbered piece);
* ``corpus/question-papers/manifest.json`` has the question paper's PDF entry;
* ``lemely/data/question_paper_pages.json`` has the paper's page count.

A file that is genuinely unpublished is listed in an exceptions file, with the reason and
where it was looked for. An exception for a file that exists is itself an error, so a stale
entry cannot hide anything.

Exit status: 0 when every component is covered or excepted, 1 when any cell is red,
2 on a usage or input error.

Example::

    PYTHONPATH=. .venv/bin/python scripts/corpus_coverage.py \
        -s 0580 -s 0625 --through s26 --exceptions corpus/coverage-exceptions.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from lemely.core.coverage_window import first_year
from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.core.loose_schemas import MarkScheme, Question

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
DEFAULT_PAPERS: Final = (1, 2, 3, 4)
MONTH_LETTERS: Final = ("m", "s", "w")
SESSION_LABELS: Final = {"m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"}
MARCH_VARIANTS: Final = (2,)
MAIN_VARIANTS: Final = (1, 2, 3)


@dataclass(frozen=True)
class Component:
    """One paper variant of one series."""

    code: str
    series: str  # "s23": session letter plus two-digit year
    paper: int
    variant: int

    @property
    def pv(self) -> str:
        return f"{self.paper}{self.variant}"

    def stem(self, kind: str) -> str:
        return f"{self.code}_{self.series}_{kind}_{self.pv}"

    @property
    def ms_file(self) -> str:
        return f"{self.stem('ms')}.json"

    @property
    def qp_file(self) -> str:
        return f"{self.stem('qp')}.pdf"

    @property
    def session(self) -> str:
        return SESSION_LABELS[self.series[0]]

    @property
    def year(self) -> int:
        return 2000 + int(self.series[1:])


@dataclass(frozen=True)
class Cell:
    """The verdict for one component: empty ``problems`` means covered."""

    component: Component
    problems: tuple[str, ...]
    excepted: tuple[str, ...] = ()  # which of ``ms`` / ``qp`` an exception covers


def parse_subject(spec: str) -> tuple[str, tuple[int, ...]]:
    """``0580`` or ``5070:1,2`` into a code and its paper numbers."""
    code, _, papers = spec.partition(":")
    if len(code) != 4 or not code.isdigit():
        msg = f"subject must be a four-digit code, got {spec!r}"
        raise ValueError(msg)
    return code, tuple(int(p) for p in papers.split(",")) if papers else DEFAULT_PAPERS


def series_between(from_year: int, through: str) -> list[str]:
    """Series labels from January ``from_year`` up to and including ``through``."""
    last_year = int(through[1:])
    last_month = MONTH_LETTERS.index(through[0])
    out = []
    for yy in range(from_year % 100, last_year + 1):
        for k, letter in enumerate(MONTH_LETTERS):
            if yy == last_year and k > last_month:
                break
            out.append(f"{letter}{yy:02d}")
    return out


def expected_components(
    code: str,
    papers: Sequence[int],
    *,
    from_year: int | None = None,
    through: str,
    march_variants: Sequence[int] = MARCH_VARIANTS,
    main_variants: Sequence[int] = MAIN_VARIANTS,
) -> list[Component]:
    """The components a subject is expected to have; ``from_year`` defaults to its first year."""
    start = first_year(code) if from_year is None else from_year
    return [
        Component(code, series, paper, variant)
        for series in series_between(start, through)
        for paper in papers
        for variant in (march_variants if series[0] == "m" else main_variants)
    ]


def _scheme_problem(scheme: MarkScheme, c: Component) -> str | None:
    meta = scheme.metadata
    got = (
        meta.subject_code,
        meta.paper_number,
        meta.paper_variant,
        str(meta.session_month.value),
        meta.session_year,
    )
    want = (c.code, c.paper, c.variant, c.session, c.year)
    if got != want:
        return f"ms metadata {got} does not match the filename {want}"
    return None


# A CAIE question id is a bare number, then one lowercase piece per level: ``1`` -> ``1a`` ->
# ``1a_i`` -> ``1a_i_a``. Every committed scheme follows this, and the answer binders (label
# binder, label sequence) rely on it: a part whose id breaks it cannot be matched to the label
# the student's paper prints.
_LETTER_PIECE: Final = re.compile(r"_?[a-z]+")
_NUMBER_PIECE: Final = re.compile(r"_?\d+")
MAX_HIERARCHY_LISTED: Final = 3


def hierarchy_problems(questions: Sequence[Question]) -> list[str]:
    """Every part whose id does not follow from its parent's, one sentence each.

    Three faults, all seen in an LLM parse whose leaf totals were right:

    * the id does not extend its parent's (``3`` filed under ``2``, ``7b_i`` under ``7a``);
    * a container is missing (``17a_i`` directly under ``17`` with no ``17a``);
    * the part is an unprinted numbered piece (``2b_i_1`` and ``2b_i_2`` under ``2b_i``).

    A deliberate ``_cont`` row is a letter piece and passes.
    """
    found: list[str] = []
    stack = [(None, question) for question in reversed(questions)]
    while stack:
        parent, question = stack.pop()
        stack.extend((question, part) for part in reversed(question.parts))
        if parent is None:
            continue
        if not question.id.startswith(parent.id) or len(question.id) == len(parent.id):
            found.append(f"'{question.id}' under '{parent.id}' does not extend its id")
            continue
        piece = question.id[len(parent.id) :]
        if _LETTER_PIECE.fullmatch(piece):
            continue
        if _NUMBER_PIECE.fullmatch(piece):
            found.append(f"'{question.id}' under '{parent.id}' is an unprinted numbered piece")
        else:
            found.append(f"'{question.id}' under '{parent.id}' skips a container ('{piece}')")
    return found


def _hierarchy_summary(scheme: MarkScheme) -> str | None:
    found = hierarchy_problems(scheme.questions)
    if not found:
        return None
    listed = "; ".join(found[:MAX_HIERARCHY_LISTED])
    more = (
        f"; and {len(found) - MAX_HIERARCHY_LISTED} more"
        if len(found) > MAX_HIERARCHY_LISTED
        else ""
    )
    return f"ms hierarchy: {len(found)} bad part(s): {listed}{more}"


def check(
    components: Sequence[Component],
    corpus_dir: Path,
    pages_path: Path,
    exceptions: dict[str, str],
) -> tuple[list[Cell], list[str]]:
    """Return one cell per component plus errors about the exceptions list itself."""
    manifest = load_manifest(corpus_dir / "manifest.json")
    listed = set(manifest.names)
    qp_manifest = json.loads((corpus_dir / "question-papers" / "manifest.json").read_text())
    qp_files = {e["filename"] for e in qp_manifest["papers"] if e["kind"] == "qp"}
    pages = {
        (r["subject_code"], r["paper_number"], r["variant"], r["session"], r["year"])
        for r in json.loads(pages_path.read_text())["papers"]
    }
    cells: list[Cell] = []
    exception_errors: list[str] = []
    for c in components:
        problems: list[str] = []
        excepted: list[str] = []
        ms_stem, qp_stem = c.stem("ms"), c.stem("qp")
        if c.ms_file not in listed:
            problems.append("ms: not in corpus/manifest.json")
        else:
            try:
                scheme = read_scheme(manifest, c.ms_file)
                problem = _scheme_problem(scheme, c) or _hierarchy_summary(scheme)
            except (OSError, ValueError, ValidationError) as exc:
                problem = f"ms: unreadable ({str(exc).splitlines()[0][:80]})"
            if problem:
                problems.append(problem)
        if c.qp_file not in qp_files:
            problems.append("qp: not in corpus/question-papers/manifest.json")
        elif (c.code, c.paper, c.variant, c.session, c.year) not in pages:
            problems.append("qp: no page count in lemely/data/question_paper_pages.json")
        for stem, kind in ((ms_stem, "ms"), (qp_stem, "qp")):
            if stem not in exceptions:
                continue
            hits = [p for p in problems if p.startswith(kind)]
            if not hits:
                exception_errors.append(f"stale exception: {stem} is present")
            problems = [p for p in problems if p not in hits]
            excepted.append(kind)
        cells.append(Cell(c, tuple(problems), tuple(excepted)))
    wanted = {s for c in components for s in (c.stem("ms"), c.stem("qp"))}
    exception_errors.extend(
        f"unknown exception: {stem} is not an expected component"
        for stem in sorted(set(exceptions) - wanted)
    )
    return cells, exception_errors


def load_exceptions(path: Path | None) -> dict[str, str]:
    """``{"exceptions": [{"stem": ..., "reason": ...}]}`` into stem -> reason."""
    if path is None:
        return {}
    body = json.loads(path.read_text())
    out: dict[str, str] = {}
    for entry in body["exceptions"]:
        if not entry.get("reason"):
            msg = f"exception {entry.get('stem')!r} has no reason"
            raise ValueError(msg)
        out[entry["stem"]] = entry["reason"]
    return out


def render_grid(cells: Sequence[Cell]) -> str:
    """One row per subject and series; one letter per paper variant (``.`` covered)."""
    rows: dict[tuple[str, str], list[str]] = {}
    for cell in cells:
        c = cell.component
        mark = "x" if cell.problems else ("e" if cell.excepted else ".")
        rows.setdefault((c.code, c.series), []).append(f"{c.pv}{mark}")
    return "\n".join(f"{code} {series}  {' '.join(vs)}" for (code, series), vs in rows.items())


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("-s", "--subject", action="append", required=True, metavar="CODE[:P,P]")
    ap.add_argument(
        "--from-year",
        type=int,
        default=None,
        help="first year for every subject (default: each subject's own first year)",
    )
    ap.add_argument("--through", required=True, metavar="SERIES", help="newest series, e.g. s26")
    ap.add_argument("--corpus-dir", type=Path, default=REPO_ROOT / "corpus")
    ap.add_argument("--pages", type=Path, default=None, help="question_paper_pages.json")
    ap.add_argument("--exceptions", type=Path, default=None)
    ap.add_argument("--grid", action="store_true", help="print every component, not only red")
    args = ap.parse_args(argv)
    pages = args.pages or args.corpus_dir.parent / "lemely" / "data" / "question_paper_pages.json"
    try:
        components: list[Component] = []
        for spec in args.subject:
            code, papers = parse_subject(spec)
            components += expected_components(
                code, papers, from_year=args.from_year, through=args.through
            )
        cells, exception_errors = check(
            components, args.corpus_dir, pages, load_exceptions(args.exceptions)
        )
    except (OSError, ValueError, KeyError) as exc:
        print(f"corpus_coverage: {exc}", file=sys.stderr)
        return 2
    red = [cell for cell in cells if cell.problems]
    if args.grid:
        print(render_grid(cells))
    for cell in red:
        print(f"RED {cell.component.stem('*')}: {'; '.join(cell.problems)}")
    for error in exception_errors:
        print(f"RED {error}")
    excepted = sum(1 for cell in cells if cell.excepted)
    print(
        f"{len(cells)} components, {len(cells) - len(red) - excepted} covered, "
        f"{excepted} excepted, {len(red)} red"
    )
    return 1 if red or exception_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
