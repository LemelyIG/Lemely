#!/usr/bin/env python3
r"""Coverage check for the bundled corpus: every expected component has a QP and a scheme.

A *component* is one paper variant of one series, for example ``0580_s23_*_22`` or, for a
Pearson subject, ``4MA1_j19_*_1H``. The expected set for a subject follows the series it
really sits, from :data:`SERIES_BY_SUBJECT`: a Cambridge subject has Feb/Mar variant 2 only and
May/June and Oct/Nov variants 1 to 3 (decision 120) unless its entry says otherwise, and a
Pearson subject has its own January, June and November papers. The window runs from the
subject's first year (``lemely.core.coverage_window.FIRST_YEAR_BY_SUBJECT``; ``--from-year``
overrides it for every subject) through the newest published series. Practical papers are
left out by choosing the paper numbers (``-s 0625`` means papers 1 to 4; ``-s 5070:1,2`` names
its own; a Pearson subject defaults to papers 1 and 2).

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from lemely.core.coverage_window import first_year
from lemely.core.exam_codes import EXAM_SUBJECT_CODE_RE
from lemely.db.pearson_paper import columns_to_paper_code, is_pearson_subject
from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lemely.core.loose_schemas import MarkScheme, Question

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
DEFAULT_PAPERS: Final = (1, 2, 3, 4)
#: Pearson International GCSE Mathematics: Paper 1 and Paper 2 (or modular unit 1 and 2).
PEARSON_DEFAULT_PAPERS: Final = (1, 2)
#: Session letters in the order the series fall in a year. ``j`` (January) is Pearson's only;
#: ``m`` (Feb/Mar) is Cambridge's only. A subject sits the letters its series rule names.
MONTH_LETTERS: Final = ("j", "m", "s", "w")
#: The session a scheme's metadata must name. ``January`` is the label exam_codes and
#: coverage_window use; a January scheme loads only once the loose ``SessionMonth`` accepts it
#: (run spec T0.4a), and until then reads as unreadable, so the cell stays red.
SESSION_LABELS: Final = {"j": "January", "m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"}
MARCH_VARIANTS: Final = (2,)
MAIN_VARIANTS: Final = (1, 2, 3)


@dataclass(frozen=True)
class VariantRule:
    """An exception to a subject's usual variants for one session, paper or run of years.

    ``variants`` replaces the session's variants wherever the rule matches; an empty tuple
    means the paper (or, with ``paper=None``, the whole series) is not sat. A later rule wins
    over an earlier one. ``why`` says where the fact came from.
    """

    session: str
    variants: tuple[int, ...]
    why: str
    paper: int | None = None
    from_year: int | None = None
    through_year: int | None = None

    def matches(self, session: str, year: int, paper: int) -> bool:
        return (
            session == self.session
            and (self.paper is None or paper == self.paper)
            and (self.from_year is None or year >= self.from_year)
            and (self.through_year is None or year <= self.through_year)
        )


@dataclass(frozen=True)
class SeriesRule:
    """The series a subject sits and the paper variants each one prints.

    ``sessions`` maps a session letter to its usual variants; a letter that is absent is a
    series the subject never sits. ``rules`` are the documented exceptions, applied in order.
    """

    sessions: Mapping[str, tuple[int, ...]]
    rules: tuple[VariantRule, ...] = field(default=())

    def variants(self, session: str, year: int, paper: int) -> tuple[int, ...]:
        out = self.sessions.get(session, ())
        for rule in self.rules:
            if rule.matches(session, year, paper):
                out = rule.variants
        return out


#: A Cambridge subject's usual series (decision 120): Feb/Mar prints variant 2 only, May/June
#: and Oct/Nov print variants 1 to 3.
CAIE_SERIES: Final = SeriesRule({"m": MARCH_VARIANTS, "s": MAIN_VARIANTS, "w": MAIN_VARIANTS})

# Pearson's paper_variant: 1 Foundation, 2 Higher, 3 Foundation R, 4 Higher R
# (lemely.db.pearson_paper). R papers are the regional papers.
_PEARSON_FH: Final = (1, 2)
_PEARSON_FH_R: Final = (1, 2, 3, 4)

#: May/June 2026 added a variant 7 to the multiple-choice papers (1 and 2) of the IGCSE sciences:
#: papacambridge has 0610, 0620 and 0625 s26 ``_ms_17`` and ``_ms_27`` (and the corpus holds
#: 0620's), but no s26 ``_37`` to ``_67`` and no s25 ``_17`` (checked 2026-12-12). From 2026 on,
#: so a later May/June series that drops it is excepted with evidence rather than hidden.
_SCIENCE_MCQ_VARIANT_7: Final = tuple(
    VariantRule(
        "s",
        (*MAIN_VARIANTS, 7),
        "May/June 2026 printed a variant 7 of paper 1 and 2 (papacambridge, 2026-12-12)",
        paper=paper,
        from_year=2026,
    )
    for paper in (1, 2)
)

#: The series each subject really sits, so the grid expects no phantom component. A subject
#: missing here sits :data:`CAIE_SERIES`. Every exception names its evidence; a gap that is
#: only "not found yet" belongs in the exceptions file, not here.
SERIES_BY_SUBJECT: Final[dict[str, SeriesRule]] = {
    # O Level Chemistry sits no Feb/Mar series and prints no variant 3 (owner, run spec T0.3c;
    # the 5070 m19, m23, s23 _13 and w22 _13 papers are on no source, checked 2026-12-12).
    "5070": SeriesRule({"s": (1, 2), "w": (1, 2)}),
    # IGCSE Chemistry: from 2023 the Oct/Nov practical test prints 52 and 53 only; paper 51 is
    # May/June's (owner, run spec T0.3c). papacambridge has 0620 w16 to w22 _51 but not w23,
    # w24 or w25 _51, which it has _52 and _53 for (checked 2026-12-12). 0610 and 0625 still
    # print an Oct/Nov 51 (w19, w23, w24, w25 on papacambridge), so they keep it.
    "0620": SeriesRule(
        CAIE_SERIES.sessions,
        (
            VariantRule(
                "w",
                (2, 3),
                "no Oct/Nov 0620 paper 51 from 2023 (papacambridge, 2026-12-12)",
                paper=5,
                from_year=2023,
            ),
            *_SCIENCE_MCQ_VARIANT_7,
        ),
    ),
    "0610": SeriesRule(CAIE_SERIES.sessions, _SCIENCE_MCQ_VARIANT_7),
    "0625": SeriesRule(CAIE_SERIES.sessions, _SCIENCE_MCQ_VARIANT_7),
    # Pearson International GCSE Mathematics A, from Pearson's grade-boundary documents
    # (reference-imports/pearson/README.md): January and June print all eight papers, R
    # included; November prints the four plain papers, except November 2020 which printed all
    # eight. The January series ran up to January 2023 (lemely.db.models.enums.SessionMonth).
    "4MA1": SeriesRule(
        {"j": _PEARSON_FH_R, "s": _PEARSON_FH_R, "w": _PEARSON_FH},
        (
            VariantRule(
                "w",
                _PEARSON_FH_R,
                "November 2020 printed R papers",
                from_year=2020,
                through_year=2020,
            ),
            VariantRule("j", (), "no January series after January 2023", from_year=2024),
        ),
    ),
    # The modular route (units 4WM1/4WM2), same source: June prints eight units, November the
    # four plain ones; no January document prints a 4WM unit.
    "4WM": SeriesRule({"s": _PEARSON_FH_R, "w": _PEARSON_FH}),
}


def series_rule(code: str) -> SeriesRule:
    """The series rule of ``code``; a Cambridge subject without an entry sits the usual ones."""
    rule = SERIES_BY_SUBJECT.get(code)
    if rule is not None:
        return rule
    if is_pearson_subject(code):
        msg = f"no series rule for Pearson subject {code}; add it to SERIES_BY_SUBJECT"
        raise ValueError(msg)
    return CAIE_SERIES


@dataclass(frozen=True)
class Component:
    """One paper variant of one series."""

    code: str
    series: str  # "s23": session letter plus two-digit year
    paper: int
    variant: int

    @property
    def pv(self) -> str:
        """The stem's paper tail: Cambridge's ``42``, or Pearson's printed label ``1HR``."""
        if is_pearson_subject(self.code):
            return columns_to_paper_code(self.paper, self.variant).label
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
    """``0580``, ``5070:1,2`` or ``4MA1`` into a code and its paper numbers."""
    code, _, papers = spec.partition(":")
    if not EXAM_SUBJECT_CODE_RE.fullmatch(code):
        msg = f"subject must be a four-digit code or a Pearson code, got {spec!r}"
        raise ValueError(msg)
    if papers:
        return code, tuple(int(p) for p in papers.split(","))
    return code, PEARSON_DEFAULT_PAPERS if is_pearson_subject(code) else DEFAULT_PAPERS


def series_between(from_year: int, through: str) -> list[str]:
    """Every session letter's label from January ``from_year`` up to and including ``through``.

    The labels are not filtered by subject: :func:`expected_components` drops the series a
    subject does not sit.
    """
    if len(through) != 3 or through[0] not in MONTH_LETTERS or not through[1:].isdigit():
        msg = f"series must be a session letter and two digits, e.g. s26, got {through!r}"
        raise ValueError(msg)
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
) -> list[Component]:
    """The components a subject is expected to have; ``from_year`` defaults to its first year.

    Only the series and variants the subject really prints count (:data:`SERIES_BY_SUBJECT`).
    """
    start = first_year(code) if from_year is None else from_year
    rule = series_rule(code)
    return [
        Component(code, series, paper, variant)
        for series in series_between(start, through)
        for paper in papers
        for variant in rule.variants(series[0], 2000 + int(series[1:]), paper)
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
    stack: list[tuple[Question | None, Question]] = [(None, q) for q in reversed(questions)]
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
