"""Compare a release with what production really holds (releases plan, Task 5).

Each key of a compared dataset falls in one category, first match winning
(``clean``: the key's newest change row has exactly the live state as its
``after`` and some ``release`` change row wrote that state, so a rollback to an
earlier release's state is clean and production's own edit never is):

1. live row protected (D6) -> ``kept``;
2. in the bundle, not live -> ``added`` (noted when a rollback or release
   removed it here before);
3. in both, same content -> ``unchanged`` if clean, else ``adopted`` (R7);
4. in both, different -> ``changed`` if clean, else ``drift`` (R5);
5. live, not in the bundle -> ``removed`` if clean and not a subject (R4, D9),
   else ``kept``.

Only the datasets the bundle carries are compared. With ``lock`` (commit) the
rows a release may write are locked: bundled keys and removal candidates,
never a protected row (D19: a teacher's upload always wins); a kept row's state
is still bound by the preview hash. The preview hash binds
every row, check and issue the admin reads, the next release number and what
was accepted (R12), so a commit that finds anything else is stale.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal, cast

import sqlalchemy as sa

from lemely.db.models.reference_release import ReleaseFile, ReleaseTransfer
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import (
    canonical_json,
    content_sha256,
    key_id,
    state_sha256,
)
from lemely.reference_admin.datasets._table import TableDataset
from lemely.reference_admin.datasets.boundaries import UNVERIFIED_HOST
from lemely.reference_admin.datasets.corpus_files import (
    OBJECT_MISSING,
    OBJECT_UNCHECKED,
    checked_objects,
    staged_files,
)
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_bundle import schema_revision
from lemely.reference_admin.types import Change, Issue, RowState
from lemely.reference_admin.urls import https_host, on_domain

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.io.storage import ObjectStat
    from lemely.reference_admin.datasets._table import Kind
    from lemely.reference_admin.deadline import Deadline
    from lemely.reference_admin.types import DatasetId, JsonDict, ReferenceConflict

__all__ = [
    "Accept",
    "Category",
    "Check",
    "DiffRow",
    "Impact",
    "ReleaseDiff",
    "RowIssue",
    "Verdict",
    "compute_diff",
    "impact",
    "next_release_no",
    "preview_sha256",
    "verdict",
]

Category = Literal["added", "changed", "removed", "adopted", "unchanged", "drift", "kept"]
CheckLevel = Literal["ok", "warning", "error"]

#: Categories whose rows a commit writes (adopted rows get a change row and owner).
WRITTEN: Final[frozenset[str]] = frozenset({"added", "changed", "removed", "adopted", "drift"})
#: Categories whose rows change content, so their subjects are affected.
_CONTENT: Final = frozenset({"added", "changed", "removed", "drift"})
ROLLED_BACK_NOTE: Final = "was rolled back or removed here before"
SUBJECT_NOTE: Final = "subjects are never removed"
MAX_ISSUES: Final = 100
#: Fields naming a row's source, by dataset and (for the catalogue) row kind.
_SOURCES: Final[Mapping[tuple[str, str | None], tuple[str, ...]]] = {
    ("grade_boundaries", None): ("sourceUrl",),
    ("exam_dates", None): ("source",),
    ("corpus_files", None): ("sourceUrl",),
    ("catalogue", "subject"): ("sourceUrl",),
    ("catalogue", "paper"): ("sourceDocument", "sourceUrl"),
    # Topics carry no source; nor does a releasable mark scheme: its
    # ``sourceDocument`` is always null (any value makes it a teacher's, D6).
}
_BOUNDARY_FIELDS: Final = frozenset({"thresholds", "maxMark", "maxMarkAfterWeighting"})


@dataclass(frozen=True)
class DiffRow:
    dataset: DatasetId
    key: JsonDict
    category: Category
    live: RowState | None
    target: JsonDict | None
    note: str | None


@dataclass(frozen=True)
class Check:
    code: str
    level: CheckLevel
    message: str
    count: int


@dataclass(frozen=True)
class RowIssue:
    """A validation error on one row the release would write."""

    dataset: DatasetId
    key: JsonDict
    field: str | None
    message: str


@dataclass(frozen=True)
class ReleaseDiff:
    rows: Sequence[DiffRow]
    checks: Sequence[Check]
    drift_sha256: str | None
    removals_sha256: str | None
    #: The first :data:`MAX_ISSUES` validation errors.
    issues: Sequence[RowIssue] = field(default=())


@dataclass(frozen=True)
class Accept:
    """What the admin ticked: the drift and removal lists as they read them."""

    drift_sha256: str | None = None
    removals_sha256: str | None = None


@dataclass(frozen=True)
class Verdict:
    checks: Sequence[Check]
    committable: bool


@dataclass(frozen=True)
class Impact:
    students: int
    subjects: tuple[str, ...]


@dataclass(frozen=True)
class _History:
    """A key's newest change row, and whether some release wrote its ``after``."""

    last_kind: str
    #: ``state_sha256`` of the newest ``after``; ``None`` when it removed the row.
    last_state: str | None
    released: bool


# ---------------------------------------------------------------------------
# Reading production.
# ---------------------------------------------------------------------------


def _table(dataset: DatasetId) -> TableDataset:
    ds = REGISTRY[dataset]
    assert isinstance(ds, TableDataset)  # noqa: S101 -- every registry dataset is one
    return ds


def _history(session: Session, dataset: DatasetId) -> dict[str, _History]:
    """Each key's newest change row; older states are compared in SQL, never read."""
    found: dict[str, _History] = {}
    for kid, kind, after, released in session.execute(
        sa.text(
            "SELECT DISTINCT ON (r.key_id) r.key_id, c.kind, r.after, EXISTS ("
            "SELECT 1 FROM reference_change_rows o "
            "JOIN reference_changesets oc ON oc.id = o.changeset_id "
            "WHERE oc.kind = 'release' AND o.dataset = r.dataset AND o.key_id = r.key_id "
            "AND o.after = r.after) "
            "FROM reference_change_rows r JOIN reference_changesets c ON c.id = r.changeset_id "
            "WHERE r.dataset = :d ORDER BY r.key_id, c.position DESC, r.seq DESC"
        ),
        {"d": dataset},
    ):
        state = None
        if after is not None:
            stored = cast("JsonDict", after)
            row, owner = cast("JsonDict", stored["row"]), cast("str | None", stored["owner"])
            state = state_sha256(RowState(row=row, owner=owner))
        found[str(kid)] = _History(str(kind), state, bool(released))
    return found


def _live(session: Session, ds: TableDataset) -> dict[str, tuple[JsonDict, RowState]]:
    """Every live row by key id, unlocked.

    Rows with no unique key (D8) are protected and never written; their key may
    match several rows, so the first read stands.
    """
    found: dict[str, tuple[JsonDict, RowState]] = {}
    for kind in ds.kinds:
        for raw in session.execute(kind.select()).mappings():
            state = kind.live_from(raw).state
            key = kind.key_of(state.row)
            found.setdefault(key_id(key), (key, state))
    return found


def _category(
    dataset: DatasetId,
    key: JsonDict,
    current: RowState | None,
    target: JsonDict | None,
    history: _History | None,
    ds: TableDataset,
) -> tuple[Category, str | None]:
    if current is not None:
        reason = ds.protected(current)
        if reason is not None:
            return "kept", reason
    if current is None:
        removed_here = (
            history is not None
            and history.last_state is None
            and history.last_kind in {"rollback", "release"}
        )
        return "added", ROLLED_BACK_NOTE if removed_here else None
    clean = history is not None and history.released and history.last_state == state_sha256(current)
    if target is not None:
        if content_sha256(target) == content_sha256(current.row):
            return ("unchanged" if clean else "adopted"), None
        return ("changed" if clean else "drift"), None
    if dataset == "catalogue" and key.get("kind") == "subject":
        return "kept", SUBJECT_NOTE
    return ("removed" if clean else "kept"), None


def _targets(
    dataset: DatasetId, bundle: Sequence[JsonDict]
) -> dict[str, tuple[JsonDict, JsonDict]]:
    """The bundle's rows by key id; a row without one key of its own is refused."""
    ds = _table(dataset)
    targets: dict[str, tuple[JsonDict, JsonDict]] = {}
    for index, row in enumerate(bundle):
        where = f"{dataset}.{index}"
        try:
            key = ds.key(row)
        except (KeyError, TypeError, ValueError):
            raise invalid([Issue(None, where, "This row has no key.")]) from None
        if targets.setdefault(key_id(key), (key, row))[1] is not row:
            raise invalid([Issue(None, where, "Another row has the same key.")])
    return targets


def _rows(
    session: Session, dataset: DatasetId, bundle: Sequence[JsonDict], *, lock: bool
) -> list[DiffRow]:
    ds = _table(dataset)
    targets = _targets(dataset, bundle)
    history = _history(session, dataset)
    live = _live(session, ds)

    def categorise(kid: str) -> DiffRow:
        found = live.get(kid)
        current = None if found is None else found[1]
        target = targets.get(kid)
        key = target[0] if target is not None else live[kid][0]
        goal = None if target is None else target[1]
        category, note = _category(dataset, key, current, goal, history.get(kid), ds)
        return DiffRow(dataset, key, category, current, goal, note)

    rows = {kid: categorise(kid) for kid in sorted(targets.keys() | live.keys())}
    if lock:  # what a release may write; kept rows stay free (D19), bound by the hash
        wanted = sorted(kid for kid, row in rows.items() if row.category != "kept")
        locked = ds.state(session, [rows[kid].key for kid in wanted], lock=True)
        for kid in wanted:
            if kid in locked:
                live[kid] = (rows[kid].key, locked[kid])
            else:
                live.pop(kid, None)
            rows[kid] = categorise(kid)
    return list(rows.values())


def _list_sha256(rows: Sequence[DiffRow], category: Category) -> str | None:
    listed: list[JsonValue] = [
        [
            row.dataset,
            key_id(row.key),
            None if row.live is None else state_sha256(row.live),
            None if row.target is None else content_sha256(row.target),
        ]
        for row in rows
        if row.category == category
    ]
    if not listed:
        return None
    return hashlib.sha256(canonical_json(sorted(listed, key=canonical_json))).hexdigest()


# ---------------------------------------------------------------------------
# Checks.
# ---------------------------------------------------------------------------


#: A validation error: its dataset, the row (``None``: the dataset as a whole), the issue.
_Error = tuple["DatasetId", "DiffRow | None", Issue]


def _in_use(
    session: Session, removed: Sequence[DiffRow], *, skip: set[int], deadline: Deadline | None
) -> list[_Error]:
    """Removed rows something outside the release still uses (the delete would be refused).

    Rows in ``skip`` (by ``id``) already have an error.
    """
    going = {(row.dataset, key_id(row.key)) for row in removed}
    groups: dict[tuple[DatasetId, int], tuple[Kind, list[DiffRow]]] = {}
    for row in removed:
        if deadline is not None:
            deadline.check()
        if id(row) in skip:
            continue
        ds = _table(row.dataset)
        if not ds.can_have_dependents(session, row.key):
            continue
        kind = ds._kind(row.key)
        groups.setdefault((row.dataset, id(kind)), (kind, []))[1].append(row)
    conflicts: dict[int, ReferenceConflict] = {}
    for kind, rows in groups.values():  # one query per referencing table and chunk
        if deadline is not None:
            deadline.check()
        lives = kind.fetch_many(session, [row.key for row in rows], lock=False)
        found = {kid: (lives[kid], row.key) for row in rows if (kid := key_id(row.key)) in lives}
        answers = kind.dependents_many(session, found)
        conflicts |= {id(row): answers[kid] for row in rows if (kid := key_id(row.key)) in answers}
    errors: list[_Error] = []
    for row in removed:
        conflict = conflicts.get(id(row))
        if conflict is None:
            continue
        users = [key_id(r) for r in conflict.rows if key_id(r) != key_id(row.key)]
        if users and all((row.dataset, kid) in going for kid in users):
            continue  # child topics leaving in the same release go first
        message = conflict.reason or "Other records still use this row."
        errors.append((row.dataset, row, Issue(None, None, message)))
    return errors


def _validate(
    session: Session,
    rows: Sequence[DiffRow],
    staged: frozenset[str],
    *,
    lock: bool,
    deadline: Deadline | None,
) -> list[_Error]:
    """Every error ``validate`` finds in the writes, all datasets together.

    Objects are looked up (``preflight``) only without ``lock``: a commit holds
    row locks here and passes what it looked up before taking them.
    """
    planned: list[tuple[DiffRow, Change]] = []
    for row in rows:
        if row.category in {"added", "changed", "drift"}:
            planned.append((row, Change(row.dataset, row.key, "upsert", row.target)))
        elif row.category == "removed":
            planned.append((row, Change(row.dataset, row.key, "delete", None)))
    errors: list[_Error] = []
    with staged_files(session, staged):
        datasets: dict[str, DatasetId] = {row.dataset: row.dataset for row, _ in planned}
        for dataset in sorted(datasets):
            if deadline is not None:
                deadline.check()
            group = [(row, change) for row, change in planned if row.dataset == dataset]
            context = [change for row, change in planned if row.dataset != dataset]
            changes = [change for _, change in group]
            ds = REGISTRY[datasets[dataset]]
            if not lock:
                ds.preflight(session, changes)
            for issue in ds.validate(session, changes, context=context):
                if issue.level == "error":
                    owner = None if issue.row is None else group[issue.row][0]
                    errors.append((datasets[dataset], owner, issue))
    refused = {id(row) for _, row, _ in errors}
    removed = [row for row in rows if row.category == "removed"]
    errors += _in_use(session, removed, skip=refused, deadline=deadline)
    return errors


def _staged(session: Session, transfer_id: uuid.UUID) -> frozenset[str]:
    return frozenset(
        session.execute(
            sa.select(ReleaseFile.sha256).where(
                ReleaseFile.transfer_id == transfer_id,
                ReleaseFile.status.in_(("staged", "promoted")),
            )
        ).scalars()
    )


def source_fields(dataset: str, row: Mapping[str, object]) -> tuple[str, ...] | None:
    """The fields naming ``row``'s source, or ``None`` when its kind carries none."""
    kind = row.get("kind") if dataset == "catalogue" else None
    return _SOURCES.get((dataset, kind if isinstance(kind, str) else None))


def _sources(row: DiffRow) -> tuple[str, ...] | None:
    assert row.target is not None  # noqa: S101 -- only written rows with a target are read
    return source_fields(row.dataset, row.target)


def _cites(row: DiffRow, fields: tuple[str, ...]) -> tuple[bool, bool]:
    """Whether the row names a source, and whether one is the mirror."""
    assert row.target is not None  # noqa: S101
    values = [v for f in fields if isinstance(v := row.target.get(f), str) and v.strip()]
    return bool(values), any(on_domain(https_host(v), UNVERIFIED_HOST) for v in values)


def _check(code: str, count: int, level: CheckLevel, ok: str, problem: str) -> Check:
    return Check(code, level if count else "ok", problem.format(n=count) if count else ok, count)


def _corpus_message(missing: int, mismatched: int) -> str:
    parts = [f"{missing} corpus files are missing"] if missing else []
    if mismatched:
        parts.append(f"{mismatched} corpus files do not match their verified upload")
    return "; ".join(parts)


def _checks(
    rows: Sequence[DiffRow],
    errors: Sequence[_Error],
    *,
    revision_differs: bool,
) -> list[Check]:
    sourced = [
        (row, fields)
        for row in rows
        if row.category in WRITTEN and row.target is not None
        if (fields := _sources(row)) is not None
    ]
    cites = [_cites(row, fields) for row, fields in sourced]
    missing = sum(1 for named, _ in cites if not named)
    mirrored = sum(1 for _, mirror in cites if mirror)
    missing_files = mismatched_files = boundaries = other = 0
    for dataset, row, issue in errors:
        if row is not None and dataset == "corpus_files" and issue.field == "sha256":
            if issue.message in {OBJECT_MISSING, OBJECT_UNCHECKED}:
                missing_files += 1
            else:  # no verified upload has the bytes, or the object's size differs
                mismatched_files += 1
        elif row is not None and dataset == "grade_boundaries" and issue.field in _BOUNDARY_FIELDS:
            boundaries += 1
        else:  # a row's problem, or the dataset's as a whole
            other += 1
    corpus = missing_files + mismatched_files
    count = {c: sum(1 for row in rows if row.category == c) for c in WRITTEN}
    rolled_back = sum(1 for row in rows if row.category == "added" and row.note)
    written = sum(count.values())
    return [
        _check("sources", missing, "error", "Every row cites a source", "{n} rows cite no source"),
        _check(
            "mirror",
            mirrored,
            "warning",
            "No row cites a mirror",
            f"{{n}} rows cite a mirror ({UNVERIFIED_HOST}), not Cambridge",
        ),
        _check(
            "boundaries",
            boundaries,
            "error",
            "Grade boundaries are in order and within their maximum marks",
            "{n} grade boundary problems",
        ),
        _check("validation", other, "error", "Every row is valid", "{n} rows have problems"),
        _check(
            "rolled_back",
            rolled_back,
            "warning",
            "No added row was rolled back or removed here before",
            "{n} added rows were rolled back or removed here before",
        ),
        _check(
            "drift",
            count["drift"],
            "error",
            "Production has no changes of its own",
            "{n} rows differ in production from what a release wrote; review and replace",
        ),
        _check(
            "removals",
            count["removed"],
            "error",
            "Nothing is removed",
            "{n} rows a release wrote are gone from staging; review and remove",
        ),
        Check(
            "corpus_files",
            "error" if corpus else "ok",
            _corpus_message(missing_files, mismatched_files)
            if corpus
            else "Every corpus file is here or staged",
            corpus,
        ),
        _check(
            "schema_revision",
            int(revision_differs),
            "warning",
            "Staging and production run the same migrations",
            "Staging and production run different migrations; the dataset versions match",
        ),
        _check(
            "changed_rows",
            written if written > limits.RELEASE_MAX_CHANGED_ROWS else 0,
            "error",
            f"At most {limits.RELEASE_MAX_CHANGED_ROWS:,} rows change",
            f"{{n}} rows change; a release changes at most {limits.RELEASE_MAX_CHANGED_ROWS:,}",
        ),
    ]


# ---------------------------------------------------------------------------
# Public.
# ---------------------------------------------------------------------------


def compute_diff(
    session: Session,
    *,
    rows: Mapping[DatasetId, Sequence[JsonDict]],
    transfer_id: uuid.UUID,
    lock: bool,
    objects: Mapping[str, ObjectStat | None] | None = None,
    deadline: Deadline | None = None,
) -> ReleaseDiff:
    """Compare the bundle's ``rows`` with production; ``lock`` (commit) locks the rows it may write.

    Locks are taken dataset by dataset in ``(dataset, key_id)`` order, waiting
    at most :data:`limits.RELEASE_LOCK_TIMEOUT_SECONDS`. Every loop stops with
    503 ``busy_retry`` once ``deadline`` passes (a commit's transaction also
    ends there, in Postgres). With ``lock`` no storage is
    called: corpus objects are answered from ``objects`` (looked up before the
    locks; a hash it lacks is an error), and a staged file is no excuse, as the
    commit promoted every file first. Without ``lock`` the objects ``objects``
    lacks are looked up here.
    """
    manifest = session.execute(
        sa.select(ReleaseTransfer.manifest).where(ReleaseTransfer.id == transfer_id)
    ).scalar_one_or_none()
    if manifest is None:
        raise AdminError("not_found", 404)
    if lock:
        timeout_ms = int(limits.RELEASE_LOCK_TIMEOUT_SECONDS * 1000)
        session.execute(sa.text(f"SET LOCAL lock_timeout = '{timeout_ms}ms'"))
    diff_rows: list[DiffRow] = []
    for dataset in sorted(rows):
        if deadline is not None:
            deadline.check()
        diff_rows += _rows(session, dataset, rows[dataset], lock=lock)
    staged = frozenset() if lock else _staged(session, transfer_id)
    with checked_objects(session, objects or {}):
        errors = _validate(session, diff_rows, staged, lock=lock, deadline=deadline)
    revision_differs = manifest.get("schemaRevision") != schema_revision(session)
    return ReleaseDiff(
        rows=diff_rows,
        checks=_checks(diff_rows, errors, revision_differs=revision_differs),
        drift_sha256=_list_sha256(diff_rows, "drift"),
        removals_sha256=_list_sha256(diff_rows, "removed"),
        issues=[
            RowIssue(dataset, {} if row is None else row.key, issue.field, issue.message)
            for dataset, row, issue in errors[:MAX_ISSUES]
        ],
    )


def verdict(diff: ReleaseDiff, accept: Accept) -> Verdict:
    """The checks once the admin's ticks apply, and whether the release may commit.

    A tick counts only for the list exactly as it stands (its hash).
    """
    drift_ok = diff.drift_sha256 is not None and accept.drift_sha256 == diff.drift_sha256
    removals_ok = (
        diff.removals_sha256 is not None and accept.removals_sha256 == diff.removals_sha256
    )
    checks = [
        Check(c.code, "ok", c.message, c.count)
        if (c.code == "drift" and drift_ok) or (c.code == "removals" and removals_ok)
        else c
        for c in diff.checks
    ]
    writes = any(row.category in {"added", "changed", "removed", "adopted"} for row in diff.rows)
    committable = all(c.level != "error" for c in checks) and (writes or drift_ok)
    return Verdict(checks=checks, committable=committable)


def preview_sha256(*, manifest_sha256: str, next_no: int, diff: ReleaseDiff, accept: Accept) -> str:
    """The hash of everything the preview shows and the admin accepted (R12)."""
    body: JsonValue = {
        "manifestSha256": manifest_sha256,
        "nextReleaseNo": next_no,
        "rows": [
            [
                row.dataset,
                key_id(row.key),
                row.category,
                None if row.live is None else state_sha256(row.live),
                None if row.target is None else content_sha256(row.target),
                row.note,
            ]
            for row in diff.rows
        ],
        "checks": [[c.code, c.level, c.message, c.count] for c in diff.checks],
        "issues": [[i.dataset, key_id(i.key), i.field, i.message] for i in diff.issues],
        "accept": {
            "driftSha256": accept.drift_sha256,
            "removalsSha256": accept.removals_sha256,
        },
    }
    return hashlib.sha256(canonical_json(body)).hexdigest()


def _subject(row: DiffRow) -> str | None:
    value = row.target if row.target is not None else (row.live.row if row.live else None)
    if value is None:
        return None
    if row.dataset == "catalogue" and value.get("kind") == "subject":
        code = value.get("code")
    elif row.dataset == "corpus_files":
        paper = value.get("paper")
        code = paper.get("subjectCode") if isinstance(paper, dict) else None
    else:
        code = value.get("subjectCode")
    return code if isinstance(code, str) else None


def impact(session: Session, diff: ReleaseDiff) -> Impact:
    """Subjects whose data changes and the distinct students enrolled in them (R20)."""
    subjects = sorted(
        {code for row in diff.rows if row.category in _CONTENT if (code := _subject(row))}
    )
    students = 0
    if subjects:
        students = int(
            session.execute(
                sa.text(
                    "SELECT count(DISTINCT user_id) FROM student_subject_enrolments "
                    "WHERE subject_code = ANY(:s)"
                ),
                {"s": subjects},
            ).scalar_one()
        )
    return Impact(students=students, subjects=tuple(subjects))


def next_release_no(session: Session) -> int:
    """``R-NNNN`` for the next release: max + 1 (R11); exact only under the exclusive lock."""
    return int(
        session.execute(
            sa.text("SELECT coalesce(max(release_no), 0) + 1 FROM reference_changesets")
        ).scalar_one()
    )
