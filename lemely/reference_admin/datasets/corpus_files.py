"""Corpus files: one row per immutable object in the corpus bucket.

A row is keyed by the object's SHA-256. Only its catalogue fields (``kind``,
``paper``, ``sourceUrl``, ``filename``) are editable. Its content facts
(``bytes``, ``contentType``, ``pages``) must equal the live row's, or, for a
new row, the newest verified upload of the same bytes. Before a row is
published the object must be in the corpus bucket at :func:`object_path` with
the expected size. A publish checks the objects in :meth:`preflight`, before it
takes the exclusive reference lock, so a slow bucket never holds other writers;
the bytes at a content address never change, so a size seen then is still the
size. Deleting a row never deletes the object: the dataset only ever calls
:meth:`CorpusStore.stat`.

A row may name only a paper with a session year: papers without one share no
unique key, so such a row is listed but read only (as D8 does for schemes).

Rolling back the delete of a corpus row re-inserts it with ``origin='admin'``
and ``uploaded_by`` taken from the newest verified upload of the same bytes;
the original origin and uploader are not restored (accepted in review). A
release commit inserts its rows with ``origin='release'`` (:func:`released`)
and looks every object up before its transaction (:func:`stat_objects`,
:func:`checked_objects`), so no storage call runs under its locks.
"""

from __future__ import annotations

import dataclasses
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, ClassVar, Final, Literal

import sqlalchemy as sa
from pydantic import Field

from lemely.db.models.academic import Paper
from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.models.reference_admin import CorpusFile
from lemely.io.storage import default_corpus_store
from lemely.reference_admin.datasets._table import (
    Finding,
    Kind,
    Payload,
    TableDataset,
    UnwritableRow,
    json_value,
)
from lemely.reference_admin.datasets.boundaries import (
    Board,
    Month,
    january_findings,
)
from lemely.reference_admin.datasets.exam_dates import NO_UNIQUE_KEY
from lemely.reference_admin.errors import AdminError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from sqlalchemy.orm import Session

    from lemely.io.storage import CorpusStore, ObjectStat
    from lemely.reference_admin.datasets._table import Live
    from lemely.reference_admin.deadline import Deadline
    from lemely.reference_admin.types import Change, JsonDict, RowState

_PAPERS = Paper.__table__
_FILES = CorpusFile.__table__
_PAPER_FIELDS = (
    ("board", "board"),
    ("subjectCode", "subject_code"),
    ("sessionMonth", "session_month"),
    ("sessionYear", "session_year"),
    ("paperNumber", "paper_number"),
    ("paperVariant", "paper_variant"),
)
#: Content facts a row shares with the bytes it names.
_FACTS = (("bytes", "bytes"), ("contentType", "content_type"), ("pages", "pages"))
#: Columns an UPDATE may write; the rest are fixed by the bytes.
#: ``session.info`` key: sha256 -> the object found by :meth:`CorpusFilesDataset.preflight`.
_CHECKED: Final = "lemely.reference_admin.corpus_objects"
#: ``session.info`` key: SHA-256s a release staged in production (see :func:`staged_files`).
_STAGED: Final = "lemely.reference_admin.corpus_staged"
#: The ``sha256`` findings that mean the corpus bucket lacks (or was not asked for) the object.
OBJECT_MISSING: Final = "the object is not in the corpus bucket"
OBJECT_UNCHECKED: Final = "the object was not checked; publish again"
#: ``session.info`` key: the ``origin`` new rows get (see :func:`released`).
_ORIGIN: Final = "lemely.reference_admin.corpus_origin"
_STAT_WORKERS: Final = 16
#: Every object lookup shares this bounded pool: a lookup a timed-out call left
#: stuck holds one of its threads, and a retry queues behind it instead of adding more.
_STAT_POOL: Final = ThreadPoolExecutor(max_workers=_STAT_WORKERS, thread_name_prefix="corpus-stat")
_EDITABLE = frozenset({"kind", "paper_id", "source_url", "filename", "admin_changeset_id"})
ORIGIN = "admin"
RELEASE_ORIGIN = "release"


def object_path(sha256: str) -> str:
    """Where the corpus bucket keeps the object with this SHA-256."""
    return f"sha256/{sha256[:2]}/{sha256}"


@contextmanager
def staged_files(session: Session, sha256s: Iterable[str]) -> Iterator[None]:
    """Accept these hashes without their corpus object while the block runs.

    A release copies each file it needs into production's uploads bucket and
    verifies it there (``release_files.status`` staged) before commit, which
    only promotes it; until then the corpus bucket does not have it. The caller
    reads the hashes from its own transfer, never from the bundle. The
    verified upload and its facts are still required.
    """
    session.info[_STAGED] = frozenset(sha256s)
    try:
        yield
    finally:
        session.info.pop(_STAGED, None)


@contextmanager
def checked_objects(session: Session, stats: Mapping[str, ObjectStat | None]) -> Iterator[None]:
    """Answer object checks from ``stats`` while the block runs, then forget them.

    A hash missing from ``stats`` is refused ("not checked") unless
    :meth:`CorpusFilesDataset.preflight` looks it up inside the block. A
    caller holding row locks looks the objects up first and calls no store.
    """
    previous = session.info.get(_CHECKED)
    session.info[_CHECKED] = dict(stats)
    try:
        yield
    finally:
        if previous is None:
            session.info.pop(_CHECKED, None)
        else:
            session.info[_CHECKED] = previous


@contextmanager
def released(session: Session) -> Iterator[None]:
    """Rows inserted while the block runs came from a release (R24)."""
    session.info[_ORIGIN] = RELEASE_ORIGIN
    try:
        yield
    finally:
        session.info.pop(_ORIGIN, None)


def stat_objects(
    store: CorpusStore, sha256s: Iterable[str], *, deadline: Deadline | None = None
) -> dict[str, ObjectStat | None]:
    """The corpus objects with these SHA-256s, looked up concurrently (``None``: absent).

    503 ``busy_retry`` when a lookup is still out at ``deadline``; the call
    does not wait for it.
    """
    wanted = sorted(set(sha256s))
    if not wanted:
        return {}
    if deadline is not None:
        deadline.check()  # no lookup starts after the deadline
    found = {sha: _STAT_POOL.submit(store.stat, object_path(sha), area="corpus") for sha in wanted}
    try:
        if deadline is not None:
            _, pending = wait(found.values(), timeout=max(0.0, deadline.left()))
            if pending:
                raise AdminError("busy_retry", 503)
        return {sha: future.result() for sha, future in found.items()}
    finally:
        for future in found.values():  # what a call that gave up still queued never runs
            future.cancel()


class PaperRef(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    board: Board
    subject_code: str
    session_month: Month
    session_year: int | None
    paper_number: int
    paper_variant: int


class CorpusFilePayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    kind: Literal["question_paper", "mark_scheme", "insert", "source_pdf", "other"]
    paper: PaperRef | None
    source_url: str | None
    filename: Annotated[str, Field(min_length=1)]
    content_type: str
    bytes: Annotated[int, Field(gt=0)]
    pages: int | None


def _paper_id(session: Session, ref: PaperRef) -> object | None:
    """The id of an existing paper; a corpus row never creates one.

    The caller refuses a NULL year first: several papers may share it.
    """
    if ref.session_year is None:
        msg = "a paper with no session year has no unique key"
        raise UnwritableRow(msg, field="paper")
    return session.execute(
        sa.select(_PAPERS.c.id).where(
            _PAPERS.c.board == ExamBoard(ref.board),
            _PAPERS.c.subject_code == ref.subject_code,
            _PAPERS.c.session_month == SessionMonth(ref.session_month),
            _PAPERS.c.session_year == ref.session_year,
            _PAPERS.c.paper_number == ref.paper_number,
            _PAPERS.c.paper_variant == ref.paper_variant,
        )
    ).scalar_one_or_none()


def _verified_upload(session: Session, sha256: str) -> sa.RowMapping | None:
    """The newest verified upload of these bytes, if any."""
    return (
        session.execute(
            sa.text(
                "SELECT bytes, content_type, (facts->>'pages')::int AS pages, created_by "
                "FROM corpus_uploads WHERE sha256 = :s AND status = 'verified' "
                "ORDER BY created_at DESC, id DESC LIMIT 1"
            ),
            {"s": sha256},
        )
        .mappings()
        .first()
    )


class CorpusFileKind(Kind):
    name = None
    table: ClassVar[sa.Table] = _FILES  # type: ignore[assignment]
    model = CorpusFilePayload
    key_fields = ("sha256",)
    virtual: ClassVar[frozenset[str]] = frozenset({"paper"})

    def __init__(self, store: Callable[[], CorpusStore]) -> None:
        super().__init__()
        self._store = store

    # -- rules -----------------------------------------------------------------

    def protected(self, state: RowState) -> str | None:
        paper = state.row.get("paper")
        if isinstance(paper, dict) and paper.get("sessionYear") is None:
            return NO_UNIQUE_KEY
        return None

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, CorpusFilePayload)  # noqa: S101 -- this kind's model
        findings: list[Finding] = []
        if model.paper is not None:
            findings += [
                dataclasses.replace(finding, field="paper")
                for finding in january_findings(
                    model.paper.board, model.paper.subject_code, model.paper.session_month
                )
            ]
        if model.paper is not None and model.paper.session_year is None:
            findings.append(
                Finding("paper", "a paper with no session year has no unique key; name another")
            )
        elif model.paper is not None and _paper_id(session, model.paper) is None:
            findings.append(Finding("paper", "no such paper; a corpus row never creates one"))
        if before is not None:
            source = "the live row"
            expected = {alias: before.row[alias] for alias, _ in _FACTS}
        else:
            upload = _verified_upload(session, model.sha256)
            if upload is None:
                return [*findings, Finding("sha256", "no verified upload has these bytes")]
            source = "the verified upload"
            expected = {alias: json_value(upload[column]) for alias, column in _FACTS}
        for alias, column in _FACTS:
            if getattr(model, column) != expected[alias]:
                findings.append(
                    Finding(alias, f"fixed by the bytes: {source} says {expected[alias]!r}")
                )
        if model.sha256 in session.info.get(_STAGED, ()):  # commit promotes it
            return findings
        checked: dict[str, ObjectStat | None] | None = session.info.get(_CHECKED)
        if checked is None:  # a draft or an import: no exclusive lock is held
            stat = self._store().stat(object_path(model.sha256), area="corpus")
        elif model.sha256 in checked:
            stat = checked[model.sha256]
        else:  # the draft changed after the publish checked the objects
            return [*findings, Finding("sha256", OBJECT_UNCHECKED)]
        if stat is None:
            findings.append(Finding("sha256", OBJECT_MISSING))
        elif stat.size != expected["bytes"]:
            findings.append(
                Finding(
                    "sha256",
                    f"the stored object has {stat.size} bytes, not {expected['bytes']}",
                )
            )
        return findings

    # -- database --------------------------------------------------------------

    def select(self) -> sa.Select[tuple[object, ...]]:
        return sa.select(
            self.table,
            *(_PAPERS.c[column].label(f"paper_{column}") for _, column in _PAPER_FIELDS),
        ).select_from(self.table.outerjoin(_PAPERS, _PAPERS.c.id == self.table.c.paper_id))

    def row_from(self, raw: sa.RowMapping) -> JsonDict:
        row = super().row_from(raw)
        row["paper"] = (
            None
            if raw["paper_id"] is None
            else {alias: json_value(raw[f"paper_{column}"]) for alias, column in _PAPER_FIELDS}
        )
        return row

    def values(self, session: Session, row: JsonDict) -> dict[str, object]:
        values = super().values(session, row)
        paper_id = None
        if row["paper"] is not None:
            paper_id = _paper_id(session, PaperRef.model_validate(row["paper"]))
            if paper_id is None:
                msg = "no such paper; a corpus row never creates one"
                raise UnwritableRow(msg, field="paper")
        values["paper_id"] = paper_id
        return values

    def insert(self, session: Session, values: dict[str, object]) -> None:
        upload = _verified_upload(session, str(values["sha256"]))
        super().insert(
            session,
            {
                **values,
                "origin": session.info.get(_ORIGIN, ORIGIN),
                "uploaded_by": None if upload is None else upload["created_by"],
            },
        )

    def update(self, session: Session, live: Live, values: dict[str, object]) -> None:
        changed = [column for _, column in _FACTS if values[column] != live.raw[column]]
        if changed:
            msg = f"{', '.join(changed)} are fixed by the bytes and cannot change"
            raise ValueError(msg)
        super().update(session, live, {k: v for k, v in values.items() if k in _EDITABLE})


class CorpusFilesDataset(TableDataset):
    def __init__(self, *, store: Callable[[], CorpusStore] | None = None) -> None:
        super().__init__(
            "corpus_files", "Corpus files", [CorpusFileKind(store or default_corpus_store)]
        )

    def preflight(self, session: Session, changes: Sequence[Change]) -> None:
        """Look up the objects the upserts name, concurrently; ``rules`` reads the result."""
        [kind] = self.kinds
        assert isinstance(kind, CorpusFileKind)  # noqa: S101 -- this dataset's only kind
        checked: dict[str, ObjectStat | None] = session.info.setdefault(_CHECKED, {})
        wanted = sorted(
            {str(c.payload["sha256"]) for c in changes if c.op == "upsert" and c.payload}
            - checked.keys()
            - session.info.get(_STAGED, frozenset())
        )
        if wanted:
            checked.update(stat_objects(kind._store(), wanted))

    def missing_objects(
        self, rows: Iterable[JsonDict], *, deadline: Deadline | None = None
    ) -> set[str]:
        """SHA-256s of ``rows`` whose object is gone or no longer has the row's size.

        A rollback that would put such a row back reports it as ``object_missing``.
        """
        [kind] = self.kinds
        assert isinstance(kind, CorpusFileKind)  # noqa: S101 -- this dataset's only kind
        sizes = {str(row["sha256"]): row.get("bytes") for row in rows}
        if not sizes:
            return set()
        stats = stat_objects(kind._store(), sorted(sizes), deadline=deadline)
        return {sha for sha, stat in stats.items() if stat is None or stat.size != sizes[sha]}


DATASET = CorpusFilesDataset()
