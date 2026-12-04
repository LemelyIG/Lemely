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
the original origin and uploader are not restored (accepted in review).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
    Board,  # noqa: TC001 -- pydantic needs it at runtime
    Month,  # noqa: TC001 -- pydantic needs it at runtime
)
from lemely.reference_admin.datasets.exam_dates import NO_UNIQUE_KEY

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sqlalchemy.orm import Session

    from lemely.io.storage import CorpusStore, ObjectStat
    from lemely.reference_admin.datasets._table import Live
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
_STAT_WORKERS: Final = 16
_EDITABLE = frozenset({"kind", "paper_id", "source_url", "filename", "admin_changeset_id"})
ORIGIN = "admin"


def object_path(sha256: str) -> str:
    """Where the corpus bucket keeps the object with this SHA-256."""
    return f"sha256/{sha256[:2]}/{sha256}"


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
        checked: dict[str, ObjectStat | None] | None = session.info.get(_CHECKED)
        if checked is None:  # a draft or an import: no exclusive lock is held
            stat = self._store().stat(object_path(model.sha256), area="corpus")
        elif model.sha256 in checked:
            stat = checked[model.sha256]
        else:  # the draft changed after the publish checked the objects
            return [*findings, Finding("sha256", "the object was not checked; publish again")]
        if stat is None:
            findings.append(Finding("sha256", "the object is not in the corpus bucket"))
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
                "origin": ORIGIN,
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
        )
        if not wanted:
            return
        store = kind._store()
        with ThreadPoolExecutor(max_workers=min(_STAT_WORKERS, len(wanted))) as pool:
            found = pool.map(lambda sha: store.stat(object_path(sha), area="corpus"), wanted)
            checked.update(zip(wanted, found, strict=True))


DATASET = CorpusFilesDataset()
