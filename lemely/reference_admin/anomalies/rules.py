"""Anomaly rules over the live reference data (plan Task 8; A17, A19, A20).

Findings are computed from rows on read and never stored (A17). The evaluation is cached on
everything it reads that can change: ``reference_version`` (bumped by every watched table),
``papers`` (not watched), the stored link and object checks, pending drafts (coverage counts
them) and the date. Acks are never cached; :mod:`lemely.reference_admin.anomalies.acks`
overlays them on each read.

In production only ``dataset_empty`` runs: rows change there only through releases of rows
the staging rules already judged (A19).
"""

from __future__ import annotations

import hashlib
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import cached_property
from itertools import pairwise
from typing import TYPE_CHECKING, Final, Literal, cast

import sqlalchemy as sa
from psycopg.pq import TransactionStatus
from sqlalchemy.exc import DBAPIError

from lemely.reference_admin.canonical import canonical_json
from lemely.reference_admin.coverage import compute_coverage, today_utc
from lemely.reference_admin.datasets.boundaries import GRADES
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.limits import FINDINGS_PER_RULE
from lemely.reference_admin.registry import REGISTRY

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from psycopg import Connection as PsycopgConnection
    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import DatasetId, JsonDict

RuleId = Literal[
    "boundary_outlier",
    "boundary_grades",
    "dataset_empty",
    "corpus_object",
    "scheme_total",
    "source_broken",
    "scheme_missing",
    "paper_file_missing",
    "corpus_unlinked",
    "row_unverified",
    "zone_dates",
    "session_missing",
]
Severity = Literal["high", "medium", "low"]
Environment = Literal["staging", "production"] | None

#: A boundary this many marks from the mean of the previous sessions is an outlier.
OUTLIER_MARKS: Final = 8
#: Sessions of history the boundary rules compare with.
HISTORY: Final = 3
#: Specimen has no history. Pearson's January (migration 0081) sits where Cambridge's Feb/Mar does:
#: first in the year, and no board has both.
_RANK: Final = {"january": 0, "feb_mar": 0, "may_june": 1, "oct_nov": 2}
#: The tables that hold each dataset's rows (``dataset_empty``).
_TABLES: Final[Mapping[str, tuple[str, ...]]] = {
    "grade_boundaries": ("component_thresholds", "option_thresholds"),
    "mark_schemes": ("mark_schemes",),
    "exam_dates": ("exam_dates",),
    "catalogue": ("subjects", "syllabus_papers", "subject_topics"),
    "corpus_files": ("corpus_files",),
}
_COVERED: Final[tuple[DatasetId, ...]] = (
    "grade_boundaries",
    "mark_schemes",
    "exam_dates",
    "corpus_files",
)


@dataclass(frozen=True)
class Finding:
    """One anomaly. ``finding_sha256`` hashes the rule, dataset, key and ``detail``.

    ``detail`` holds exactly the values the rule judged, so an ack of one wrong value does not
    hide a different one (A18).
    """

    rule: RuleId
    severity: Severity
    dataset: DatasetId
    key: JsonDict
    detail: JsonDict
    finding_sha256: str
    source_url: str | None
    #: ``canonical.key_id(key)``.
    key_id: str = field(repr=False, compare=False)


def finding_json(finding: Finding) -> JsonDict:
    """The finding as the console sends it."""
    return {
        "rule": finding.rule,
        "severity": finding.severity,
        "dataset": finding.dataset,
        "key": finding.key,
        "keyId": finding.key_id,
        "detail": finding.detail,
        "findingSha256": finding.finding_sha256,
        "sourceUrl": finding.source_url,
    }


@dataclass(frozen=True)
class Listing:
    """What the console lists: unmarked findings, at most ``FINDINGS_PER_RULE`` of each rule.

    ``counts`` are every current finding and ``acked`` those of them marked expected;
    ``truncated`` says a rule has more unmarked findings than it lists.
    """

    findings: tuple[Finding, ...]
    counts: Mapping[RuleId, int]
    acked: Mapping[RuleId, int]
    truncated: bool
    checked_at: datetime


@dataclass(frozen=True)
class Evaluation:
    """Every rule's findings in a stable order; :meth:`listing` overlays acks and cuts.

    Findings are kept unhashed and built when listed or found: hashing every finding of
    20,000 rows would cost more than evaluating the rules.
    """

    counts: Mapping[RuleId, int]
    checked_at: datetime
    _ordered: Mapping[RuleId, tuple[Rule, list[tuple[_Flat, _Raw]]]] = field(
        repr=False, compare=False
    )

    def find(self, rule: str, dataset: str, key: Mapping[str, JsonValue]) -> Finding | None:
        """The current finding of ``rule`` at ``key``, listed or not."""
        try:
            entry = self._index.get((rule, dataset, _flat(key)))
        except TypeError:  # a nested value: no rule has such a key
            return None
        return None if entry is None else _finding(*entry)

    def listing(
        self,
        expected: Iterable[Finding] = (),
        *,
        limit: int | None = None,
        severity: Severity | None = None,
    ) -> Listing:
        """Leave out the current findings marked ``expected``, then cut to ``limit`` per rule.

        Cutting after (``FINDINGS_PER_RULE`` by default), marked findings never crowd out the
        rest (A18). ``severity`` lists only that severity's rules; counts stay complete.
        """
        cut = FINDINGS_PER_RULE if limit is None else limit
        hidden = {
            (f.rule, f.dataset, _flat(f.key))
            for f in expected
            if self.find(f.rule, f.dataset, f.key) == f
        }
        listed: list[Finding] = []
        marked: dict[RuleId, int] = {}
        for rule_id, (rule_, ordered) in self._ordered.items():
            marked[rule_id] = sum(r == rule_id for r, _, _ in hidden)
            if severity is not None and rule_.severity != severity:
                continue
            shown = 0
            for flat, raw in ordered:
                if shown == cut:
                    break
                if (rule_id, raw[0], flat) not in hidden:
                    listed.append(_finding(rule_, raw))
                    shown += 1
        truncated = any(self.counts[r] - marked[r] > cut for r in marked)
        return Listing(tuple(listed), self.counts, marked, truncated, self.checked_at)

    @property
    def findings(self) -> tuple[Finding, ...]:
        """The listed findings when nothing is marked expected."""
        return self._plain.findings

    @property
    def truncated(self) -> bool:
        return self._plain.truncated

    @cached_property
    def _plain(self) -> Listing:
        return self.listing()

    @cached_property
    def _index(self) -> dict[tuple[str, str, _Flat], tuple[Rule, _Raw]]:
        return {
            (rule_id, raw[0], flat): (rule, raw)
            for rule_id, (rule, ordered) in self._ordered.items()
            for flat, raw in ordered
        }


#: A key as a hashable value: every rule's key is a flat object of scalars.
_Flat = tuple[tuple[str, object], ...]


def _flat(key: Mapping[str, object]) -> _Flat:
    flat = tuple(sorted(key.items()))
    hash(flat)  # TypeError for a list or object value
    return flat


def _order(key: Mapping[str, object]) -> tuple[tuple[str, bool, object], ...]:
    """A total order over one rule's keys (``None`` last, never compared with a value)."""
    return tuple((k, v is None, v) for k, v in sorted(key.items()))


#: (dataset, key, detail, source_url)
_Raw = tuple["DatasetId", "JsonDict", "JsonDict", str | None]


@dataclass(frozen=True)
class Rule:
    id: RuleId
    severity: Severity
    check: Callable[[_Context], Iterable[_Raw]]
    #: Runs in production too (A19).
    server: bool = False


@dataclass(frozen=True)
class _Threshold:
    key: JsonDict
    group: tuple[object, ...]
    order: tuple[int, int] | None
    ceiling: int | None
    marks: dict[str, int]
    verified: bool
    source_url: str
    component: bool


def _marks(thresholds: object) -> dict[str, int]:
    if not isinstance(thresholds, dict):
        return {}
    return {
        g: v
        for g, v in thresholds.items()
        if g in GRADES and type(v) is int  # not bool
    }


def _paper_key(
    board: str, subject: str, month: str, year: int | None, number: int, variant: int
) -> JsonDict:
    return {
        "board": board,
        "subjectCode": subject,
        "sessionMonth": month,
        "sessionYear": year,
        "paperNumber": number,
        "paperVariant": variant,
    }


class _Context:
    """What the rules read, each part fetched once."""

    def __init__(self, session: Session, today: date) -> None:
        self.session = session
        self.today = today

    def rows(self, sql: str, **params: object) -> list[sa.Row[tuple[object, ...]]]:
        return list(self.session.execute(sa.text(sql), params))

    @cached_property
    def components(self) -> list[_Threshold]:
        found = []
        for (
            board,
            subject,
            month,
            year,
            number,
            variant,
            maximum,
            marks,
            verified,
            url,
        ) in self.session.execute(
            sa.text(
                "SELECT board::text, subject_code, session_month::text, session_year, "
                "paper_number, paper_variant, max_mark, thresholds, verified, source_url "
                "FROM component_thresholds"
            )
        ):
            key = {"kind": "component", **_paper_key(board, subject, month, year, number, variant)}
            rank = _RANK.get(month)
            found.append(
                _Threshold(
                    key=key,
                    group=(board, subject, number, variant),
                    order=None if rank is None else (year, rank),
                    ceiling=maximum,
                    marks=_marks(marks),
                    verified=verified,
                    source_url=url,
                    component=True,
                )
            )
        return found

    @cached_property
    def options(self) -> list[_Threshold]:
        found = []
        for board, subject, month, year, option, ceiling, marks, url in self.session.execute(
            sa.text(
                "SELECT board::text, subject_code, session_month::text, session_year, "
                "option_code, max_mark_after_weighting, thresholds, source_url "
                "FROM option_thresholds"
            )
        ):
            rank = _RANK.get(month)
            found.append(
                _Threshold(
                    key={
                        "kind": "option",
                        "board": board,
                        "subjectCode": subject,
                        "sessionMonth": month,
                        "sessionYear": year,
                        "optionCode": option,
                    },
                    group=(board, subject, option),
                    order=None if rank is None else (year, rank),
                    ceiling=ceiling,
                    marks=_marks(marks),
                    verified=True,
                    source_url=url,
                    component=False,
                )
            )
        return found


def _with_history(rows: Iterable[_Threshold]) -> Iterator[tuple[_Threshold, list[_Threshold]]]:
    """Each row with the earlier sessions of its component (or option), oldest first."""
    groups: defaultdict[tuple[object, ...], list[_Threshold]] = defaultdict(list)
    for row in rows:
        if row.order is None:
            yield row, []
        else:
            groups[row.group].append(row)
    for group in groups.values():
        group.sort(key=lambda r: r.order or (0, 0))
        for index, row in enumerate(group):
            yield row, group[:index]


# -- rules ---------------------------------------------------------------------------------


def _boundary_outlier(ctx: _Context) -> Iterator[_Raw]:
    for row, earlier in _with_history(ctx.components):
        same = [r for r in earlier if r.ceiling == row.ceiling][-HISTORY:]
        outliers: list[JsonValue] = []
        for grade in GRADES:
            mark = row.marks.get(grade)
            previous = [r.marks[grade] for r in same if grade in r.marks]
            if mark is None or len(previous) < HISTORY:
                continue
            # |mark - mean| >= 8 without floats: |3 * mark - sum| >= 24.
            if abs(HISTORY * mark - sum(previous)) >= OUTLIER_MARKS * HISTORY:
                mean = round(sum(previous) / HISTORY, 2)
                outliers.append(
                    {"grade": grade, "mark": mark, "mean": mean, "previous": list(previous)}
                )
        if outliers:
            detail: JsonDict = {"maxMark": row.ceiling, "outliers": outliers}
            yield "grade_boundaries", row.key, detail, row.source_url


def _boundary_grades(ctx: _Context) -> Iterator[_Raw]:
    for row, earlier in _with_history([*ctx.components, *ctx.options]):
        present = [g for g in GRADES if g in row.marks]
        out_of_order = [low for high, low in pairwise(present) if row.marks[low] > row.marks[high]]
        ceiling = row.ceiling
        above = [g for g in present if ceiling is not None and row.marks[g] > ceiling]
        missing: list[str] = []
        previous = earlier[-HISTORY:]
        if len(previous) == HISTORY:
            published = set.intersection(*(set(r.marks) for r in previous))
            missing = [
                g
                for g in GRADES
                if g in published and g not in row.marks and (g != "A*" or not row.component)
            ]
        if out_of_order or above or missing:
            detail: JsonDict = {
                "thresholds": dict(row.marks),
                "maxMark": ceiling,
                "outOfOrder": list(out_of_order),
                "aboveMax": list(above),
                "missingGrades": list(missing),
            }
            yield "grade_boundaries", row.key, detail, row.source_url


def _dataset_empty(ctx: _Context) -> Iterator[_Raw]:
    tables = sorted({t for names in _TABLES.values() for t in names})
    probes = ", ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables)  # noqa: S608 -- constants
    held = dict(zip(tables, ctx.rows(f"SELECT {probes}")[0], strict=True))
    for dataset in REGISTRY:
        if not any(held[t] for t in _TABLES[dataset]):
            yield dataset, {}, {}, None


def _corpus_object(ctx: _Context) -> Iterator[_Raw]:
    for sha, result, observed, url in ctx.rows(
        "SELECT f.sha256, c.result, c.observed_bytes, f.source_url FROM corpus_files f "
        "JOIN corpus_object_checks c ON c.sha256 = f.sha256 "
        "WHERE c.result IN ('missing', 'mismatch')"
    ):
        detail: JsonDict = {"result": cast("str", result)}
        if observed is not None:  # another size: an ack holds for the size it saw
            detail["observedBytes"] = cast("int", observed)
        yield "corpus_files", {"sha256": sha}, detail, url


def _scheme_total(ctx: _Context) -> Iterator[_Raw]:
    for board, subject, month, year, number, variant, maximum, total, url in ctx.rows(
        "SELECT p.board::text, p.subject_code, p.session_month::text, p.session_year, "
        "p.paper_number, p.paper_variant, m.maximum_mark, s.total_marks, s.source_url "
        "FROM mark_schemes m JOIN papers p ON p.id = m.paper_id "
        "JOIN syllabus_papers s ON s.board = p.board AND s.subject_code = p.subject_code "
        "AND s.paper_number = p.paper_number WHERE m.maximum_mark <> s.total_marks"
    ):
        key = _paper_key(board, subject, month, year, number, variant)
        yield "mark_schemes", key, {"maximumMark": maximum, "totalMarks": total}, url


#: (dataset, SQL returning the key's columns then the source URL) per table with a source.
_SOURCES: Final[tuple[tuple[DatasetId, str], ...]] = (
    (
        "grade_boundaries",
        "SELECT 'component', board::text, subject_code, session_month::text, session_year, "
        "paper_number, paper_variant, source_url FROM component_thresholds",
    ),
    (
        "grade_boundaries",
        "SELECT 'option', board::text, subject_code, session_month::text, session_year, "
        "option_code, source_url FROM option_thresholds",
    ),
    (
        "exam_dates",
        # A legacy row without a zone is never served (as in zone_dates), and its key can
        # repeat, so no finding could name one row.
        "SELECT subject_code, session_month::text, session_year, paper_variant, zone, source "
        "AS source_url FROM exam_dates WHERE zone IS NOT NULL",
    ),
    (
        "catalogue",
        "SELECT 'paper', board::text, subject_code, paper_number, source_url FROM syllabus_papers",
    ),
    ("corpus_files", "SELECT sha256, source_url FROM corpus_files"),
)
_SOURCE_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "component": tuple(_paper_key("", "", "", 0, 0, 0)),
    "option": ("board", "subjectCode", "sessionMonth", "sessionYear", "optionCode"),
    "exam_dates": ("subjectCode", "sessionMonth", "sessionYear", "paperVariant", "zone"),
    "paper": ("board", "subjectCode", "paperNumber"),
    "corpus_files": ("sha256",),
}


def _source_broken(ctx: _Context) -> Iterator[_Raw]:
    broken = [
        url for (url,) in ctx.rows("SELECT url FROM source_link_checks WHERE result = 'broken'")
    ]
    if not broken:
        return
    for dataset, sql in _SOURCES:
        # A link check requests a URL once without its fragment (Task 9).
        rows = ctx.rows(
            f"SELECT * FROM ({sql}) s WHERE s.source_url = ANY(:urls) "  # noqa: S608 -- constant
            "OR split_part(s.source_url, '#', 1) = ANY(:urls)",
            urls=broken,
        )
        for *values, url in rows:
            if dataset in ("grade_boundaries", "catalogue"):
                kind, *values = values
                key: JsonDict = {
                    "kind": kind,
                    **dict(zip(_SOURCE_FIELDS[kind], values, strict=True)),
                }
            else:
                key = dict(zip(_SOURCE_FIELDS[dataset], values, strict=True))
            checked = url if url in broken else url.split("#", 1)[0]
            yield dataset, key, {"url": checked}, url


def _scheme_missing(ctx: _Context) -> Iterator[_Raw]:
    for board, subject, month, year, number, variant, url in ctx.rows(
        "SELECT t.board::text, t.subject_code, t.session_month::text, t.session_year, "
        "t.paper_number, t.paper_variant, t.source_url FROM component_thresholds t "
        "WHERE NOT EXISTS (SELECT 1 FROM papers p JOIN mark_schemes m ON m.paper_id = p.id "
        "WHERE p.board = t.board AND p.subject_code = t.subject_code "
        "AND p.session_month = t.session_month AND p.session_year = t.session_year "
        "AND p.paper_number = t.paper_number AND p.paper_variant = t.paper_variant)"
    ):
        yield "mark_schemes", _paper_key(board, subject, month, year, number, variant), {}, url


def _paper_file_missing(ctx: _Context) -> Iterator[_Raw]:
    for board, subject, month, year, number, variant in ctx.rows(
        "WITH wanted AS ("
        "SELECT board, subject_code, session_month, session_year, paper_number, paper_variant "
        "FROM component_thresholds UNION "
        "SELECT p.board, p.subject_code, p.session_month, p.session_year, p.paper_number, "
        "p.paper_variant FROM mark_schemes m JOIN papers p ON p.id = m.paper_id) "
        "SELECT w.board::text, w.subject_code, w.session_month::text, w.session_year, "
        "w.paper_number, w.paper_variant FROM wanted w WHERE NOT EXISTS ("
        "SELECT 1 FROM corpus_files f JOIN papers p ON p.id = f.paper_id "
        "WHERE f.kind = 'question_paper' AND p.board = w.board "
        "AND p.subject_code = w.subject_code AND p.session_month = w.session_month "
        "AND p.session_year IS NOT DISTINCT FROM w.session_year "
        "AND p.paper_number = w.paper_number AND p.paper_variant = w.paper_variant)"
    ):
        yield "corpus_files", _paper_key(board, subject, month, year, number, variant), {}, None


def _corpus_unlinked(ctx: _Context) -> Iterator[_Raw]:
    for sha, kind, url in ctx.rows(
        "SELECT sha256, kind, source_url FROM corpus_files WHERE paper_id IS NULL"
    ):
        yield "corpus_files", {"sha256": sha}, {"kind": kind}, url


def _row_unverified(ctx: _Context) -> Iterator[_Raw]:
    for row in ctx.components:
        if not row.verified:
            yield "grade_boundaries", row.key, {"verified": False}, row.source_url


def _zone_dates(ctx: _Context) -> Iterator[_Raw]:
    # A legacy row without a zone is never served, so it disagrees with nothing.
    for subject, month, year, variant, dates in ctx.rows(
        "SELECT subject_code, session_month::text, session_year, paper_variant, "
        "jsonb_object_agg(zone, exam_date::text) FROM exam_dates WHERE zone IS NOT NULL "
        "GROUP BY 1, 2, 3, 4 HAVING count(DISTINCT exam_date) > 1"
    ):
        key: JsonDict = {
            "subjectCode": subject,
            "sessionMonth": month,
            "sessionYear": year,
            "paperVariant": variant,
        }
        yield "exam_dates", key, {"dates": dates}, None


def _session_missing(ctx: _Context) -> Iterator[_Raw]:
    for dataset in _COVERED:
        for subject in compute_coverage(ctx.session, dataset, today=ctx.today).subjects:
            for cell in subject.cells:
                if cell.state == "missing":
                    key: JsonDict = {"subjectCode": subject.code, "session": cell.session}
                    detail: JsonDict = {"have": cell.have, "expected": cell.expected}
                    yield dataset, key, detail, None


RULES: Final[dict[RuleId, Rule]] = {
    rule.id: rule
    for rule in (
        Rule("boundary_outlier", "high", _boundary_outlier),
        Rule("boundary_grades", "high", _boundary_grades),
        Rule("dataset_empty", "high", _dataset_empty, server=True),
        Rule("corpus_object", "high", _corpus_object),
        Rule("scheme_total", "medium", _scheme_total),
        Rule("source_broken", "medium", _source_broken),
        Rule("scheme_missing", "medium", _scheme_missing),
        Rule("paper_file_missing", "medium", _paper_file_missing),
        Rule("corpus_unlinked", "low", _corpus_unlinked),
        Rule("row_unverified", "low", _row_unverified),
        Rule("zone_dates", "low", _zone_dates),
        Rule("session_missing", "low", _session_missing),
    )
}


# -- evaluation and its cache --------------------------------------------------------------

#: Every statement of one evaluation runs at most this long, then it is ``busy_retry``.
STATEMENT_TIMEOUT_MS: Final = 10_000

_Slot = tuple[str, Environment]
_cache: dict[_Slot, tuple[tuple[object, ...], Evaluation]] = {}
_cache_lock = threading.Lock()
#: One computation per slot at a time: concurrent loads wait for it and take its result.
_slot_locks: dict[_Slot, threading.Lock] = {}

# The first column is the transaction id once this transaction has written: its rows (and the
# version bump with them) are uncommitted, so its evaluation is neither cached nor served
# from the cache.
_FINGERPRINT: Final = (
    "SELECT txid_current_if_assigned(), (SELECT version FROM reference_version), "
    # papers is not watched, and a raw UPDATE leaves updated_at alone: hash what the rules read.
    "(SELECT md5(coalesce(string_agg(row(id, board, subject_code, session_month, "
    "session_year, paper_number, paper_variant)::text, ' ' ORDER BY id), '')) FROM papers), "
    "(SELECT md5(coalesce(string_agg(url, ' ' ORDER BY url), '')) "
    "FROM source_link_checks WHERE result = 'broken'), "
    "(SELECT md5(coalesce(string_agg(sha256 || result || coalesce(observed_bytes::text, ''), "
    "' ' ORDER BY sha256), '')) "
    "FROM corpus_object_checks WHERE result <> 'ok'), "
    "(SELECT md5(coalesce(string_agg(id::text || ':' || revision, ' ' ORDER BY id), '')) "
    "FROM reference_drafts WHERE status = 'pending')"
)
_PRODUCTION_FINGERPRINT: Final = (
    "SELECT txid_current_if_assigned(), (SELECT version FROM reference_version)"
)


def clear_cache() -> None:
    """Forget every cached evaluation (tests that reset a database without bumping it)."""
    with _cache_lock:
        _cache.clear()


def _finding(rule: Rule, raw: _Raw) -> Finding:
    """The digest is ``canonical_json({"rule", "dataset", "key", "detail"})``.

    It is assembled from the canonical parts (sorted keys: dataset, detail, key, rule) so the
    key is encoded once for both hashes. Dataset and rule ids are plain identifiers, which
    JSON writes as themselves in quotes.
    """
    dataset, key, detail, url = raw
    key_json = canonical_json(key)
    whole = b"".join(
        (
            b'{"dataset":"',
            dataset.encode(),
            b'","detail":',
            canonical_json(detail),
            b',"key":',
            key_json,
            b',"rule":"',
            rule.id.encode(),
            b'"}',
        )
    )
    return Finding(
        rule.id,
        rule.severity,
        dataset,
        key,
        detail,
        hashlib.sha256(whole).hexdigest(),
        url,
        hashlib.sha256(key_json).hexdigest(),
    )


def _compute(session: Session, environment: Environment, today: date) -> Evaluation:
    ctx = _Context(session, today)
    counts: dict[RuleId, int] = {}
    ordered: dict[RuleId, tuple[Rule, list[tuple[_Flat, _Raw]]]] = {}
    for rule in RULES.values():
        if environment == "production" and not rule.server:
            continue
        found = sorted(rule.check(ctx), key=lambda raw: (raw[0], _order(raw[1])))
        counts[rule.id] = len(found)
        ordered[rule.id] = (rule, [(_flat(raw[1]), raw) for raw in found])
    return Evaluation(counts, datetime.now(UTC), ordered)


def _cached(slot: _Slot, fingerprint: tuple[object, ...]) -> Evaluation | None:
    with _cache_lock:
        entry = _cache.get(slot)
    return entry[1] if entry is not None and entry[0] == fingerprint else None


def _evaluate(
    session: Session, slot: _Slot, environment: Environment, today: date, deadline: Deadline
) -> Evaluation:
    sql = _PRODUCTION_FINGERPRINT if environment == "production" else _FINGERPRINT
    txid, *parts = session.execute(sa.text(sql)).one()
    if txid is not None:
        return _compute(session, environment, today)
    fingerprint = (today, *parts)
    if (hit := _cached(slot, fingerprint)) is not None:
        return hit
    with _cache_lock:
        lock = _slot_locks.setdefault(slot, threading.Lock())
    if not lock.acquire(timeout=max(0.0, deadline.left())):
        raise AdminError("busy_retry", 503)
    try:
        if (hit := _cached(slot, fingerprint)) is not None:  # a concurrent load computed it
            return hit
        evaluation = _compute(session, environment, today)
        with _cache_lock:
            _cache[slot] = (fingerprint, evaluation)
    finally:
        lock.release()
    return evaluation


def _set_timeout(session: Session, limit_ms: int) -> None:
    session.execute(
        sa.text("SELECT set_config('statement_timeout', :limit, true)"),
        {"limit": f"{limit_ms}ms"},
    )


def evaluate(
    session: Session, *, environment: Environment, today: date | None = None
) -> Evaluation:
    """Every finding of the rules that run in ``environment`` (A19), cached (A17).

    A transaction that has written gets a fresh, uncached evaluation that sees its writes.
    Each statement, and the wait for a concurrent load, runs at most
    :data:`STATEMENT_TIMEOUT_MS` or the caller's tighter limit; the caller's limit is restored
    afterwards unless the transaction is aborted. 503 ``busy_retry`` when out of time.
    """
    today = today or today_utc()
    slot = (session.get_bind().engine.url.render_as_string(hide_password=True), environment)
    try:
        previous = session.execute(
            sa.text("SELECT setting::bigint FROM pg_settings WHERE name = 'statement_timeout'")
        ).scalar_one()  # milliseconds; 0 is no limit
        limit_ms = STATEMENT_TIMEOUT_MS if previous == 0 else min(previous, STATEMENT_TIMEOUT_MS)
        deadline = Deadline.after(limit_ms / 1000)
        if previous == limit_ms:
            return _evaluate(session, slot, environment, today, deadline)
        connection = session.connection()
        driver = cast("PsycopgConnection", connection.connection.driver_connection)
        _set_timeout(session, limit_ms)
        try:
            return _evaluate(session, slot, environment, today, deadline)
        finally:
            if (
                not connection.invalidated
                and driver.info.transaction_status == TransactionStatus.INTRANS
            ):
                _set_timeout(session, previous)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "57014":  # query_canceled: out of time
            raise AdminError("busy_retry", 503) from exc
        raise
