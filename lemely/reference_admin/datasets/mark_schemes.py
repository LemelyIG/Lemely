"""Mark schemes, one row per paper (D6, D8).

A row is keyed by the paper's full identity and owned by ``provenance``. The
console writes only rows the corpus pipeline (``corpus:…``) or an earlier
publish (``admin:<changeset id>``) wrote and that carry no ``source_document``;
everything else is a teacher's scheme and is never touched. The protection is
the ``WHERE`` of the UPDATE or DELETE itself, so a teacher upload that commits
while a publish waits keeps its row, and a row count other than one is a
``protected_row`` conflict. ``source_document`` is listed but never written.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, ClassVar, Final

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError
from pydantic.alias_generators import to_camel

from lemely.core.loose_schemas import MarkScheme as SchemeModel
from lemely.db.models.academic import MarkScheme, Paper
from lemely.db.models.enums import SESSION_MONTH_LABELS, ExamBoard, SessionMonth
from lemely.db.pearson_paper import is_pearson_subject
from lemely.db.question_bank_repo import PaperIdentity, resolve_paper
from lemely.reference_admin.datasets._table import (
    Finding,
    Kind,
    Payload,
    TableDataset,
    UnwritableRow,
    canonical_search,
    subject_exists,
)
from lemely.reference_admin.datasets.boundaries import (
    Board,
    Month,
    is_pearson_row,
    january_findings,
)
from lemely.reference_admin.datasets.exam_dates import NO_UNIQUE_KEY
from lemely.reference_admin.types import Change, Issue, JsonDict, ReferenceConflict

if TYPE_CHECKING:
    import enum
    from collections.abc import Iterable, Mapping, Sequence

    from sqlalchemy.orm import Session

    from lemely.reference_admin.datasets._table import Live
    from lemely.reference_admin.types import RowState

#: Why a teacher's scheme is locked (D6).
TEACHER = "teacher"
#: Provenance prefixes the console may overwrite.
WRITABLE_PREFIXES = ("corpus:", "admin:")
ADMIN_PREFIX = "admin:"

_PAPERS = Paper.__table__
_SCHEMES = MarkScheme.__table__
_IDENTITY = (
    "board",
    "subject_code",
    "session_month",
    "session_year",
    "paper_number",
    "paper_variant",
)
#: Papers whose syllabus changed a total, as (board, subject code, paper number) ->
#: (first session year of the syllabus the catalogue holds, the earlier syllabus's total).
#: The catalogue holds one total per paper, so a scheme from an earlier session is checked
#: against the earlier total instead; ``None`` year or a later session uses the catalogue's.
#: 0580's 2025-2027 syllabus replaced 56, 70, 104 and 130 with 80, 100, 80 and 100.
EARLIER_SYLLABUS_TOTALS: Final[dict[tuple[str, str, int], tuple[int, int]]] = {
    ("caie", "0580", 1): (2025, 56),
    ("caie", "0580", 2): (2025, 70),
    ("caie", "0580", 3): (2025, 104),
    ("caie", "0580", 4): (2025, 130),
}


def expected_total(
    paper: tuple[str, str, int], session_year: int | None, catalogue_total: int | None
) -> tuple[int | None, str]:
    """The total a scheme of this paper and session must state, and who says so.

    ``None`` when the catalogue holds no paper to check against, whatever the session.
    """
    earlier = EARLIER_SYLLABUS_TOTALS.get(paper)
    if (
        catalogue_total is not None
        and earlier is not None
        and session_year is not None
        and session_year < earlier[0]
    ):
        return earlier[1], f"the syllabus before {earlier[0]}"
    return catalogue_total, "the syllabus paper"


#: The UPDATE/DELETE guard: only rows the console may overwrite.
_WRITABLE = sa.and_(
    sa.or_(_SCHEMES.c.provenance.like("corpus:%"), _SCHEMES.c.provenance.like("admin:%")),
    _SCHEMES.c.source_document.is_(None),
)


class MarkSchemePayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    board: Board
    subject_code: str
    session_month: Month
    session_year: int | None
    paper_number: int
    paper_variant: int
    maximum_mark: int
    scheme: dict[str, JsonValue]
    source_document: str | None


class PaperRefRow(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    """The paper identity of a stored row; the other fields are left as stored."""

    model_config = ConfigDict(extra="ignore", strict=True, alias_generator=to_camel)

    board: Board
    subject_code: str
    session_month: Month
    session_year: int | None
    paper_number: int
    paper_variant: int


def is_writable(provenance: str | None, source_document: JsonValue) -> bool:
    """Whether the console may overwrite a scheme with this provenance (D6)."""
    return (
        provenance is not None
        and provenance.startswith(WRITABLE_PREFIXES)
        and source_document is None
    )


class MarkSchemeKind(Kind):
    name = None
    table: ClassVar[sa.Table] = _SCHEMES  # type: ignore[assignment]
    model = MarkSchemePayload
    key_fields = (
        "board",
        "subjectCode",
        "sessionMonth",
        "sessionYear",
        "paperNumber",
        "paperVariant",
    )
    owner_column = "provenance"
    subject_field = "subject_code"
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {
        "board": ExamBoard,
        "session_month": SessionMonth,
    }

    # -- owner -----------------------------------------------------------------

    def owner_for(self, changeset_id: str | None) -> str | None:
        if changeset_id is None:
            msg = "a mark-scheme publish needs a changeset id"
            raise ValueError(msg)
        return f"{ADMIN_PREFIX}{changeset_id}"

    def owner_value(self, owner: str | None) -> object:
        return owner

    # -- rules -----------------------------------------------------------------

    def change_findings(self, change: Change) -> list[Finding]:
        if change.key.get("sessionYear") is None:
            return [
                Finding(
                    "sessionYear",
                    "a paper with no session year has no unique key; its scheme is read only",
                )
            ]
        return []

    def protected(self, state: RowState) -> str | None:
        if not is_writable(state.owner, state.row.get("sourceDocument")):
            return TEACHER
        if state.row.get("sessionYear") is None:
            return NO_UNIQUE_KEY
        return None

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, MarkSchemePayload)  # noqa: S101 -- this kind's model
        del before
        findings: list[Finding] = []
        findings += board_findings(model.board, model.subject_code)
        findings += january_findings(model.board, model.subject_code, model.session_month)
        if model.source_document is not None:
            findings.append(
                Finding("sourceDocument", "set by the scheme pipeline; the console never writes it")
            )
        try:
            scheme = SchemeModel.model_validate(model.scheme, extra="forbid")  # a typo is an error
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"]) or "scheme"
            return [*findings, Finding("scheme", f"{where}: {first['msg']}")]
        findings += _identity_findings(model, scheme)
        if scheme.metadata.maximum_mark != model.maximum_mark:
            findings.append(
                Finding(
                    "maximumMark",
                    f"the scheme's metadata says {scheme.metadata.maximum_mark} marks",
                )
            )
        # The syllabus paper's total is checked in ``MarkSchemesDataset.cross_rules``,
        # where a paper change in the same publish is known.
        return findings

    def target(self, model: Payload) -> JsonDict:
        """The validated scheme, as the grading loader reads it, not the payload as sent."""
        assert isinstance(model, MarkSchemePayload)  # noqa: S101 -- this kind's model
        row = self.dump(model)
        row["scheme"] = SchemeModel.model_validate(model.scheme).model_dump(mode="json")
        return row

    # -- database --------------------------------------------------------------

    def column(self, name: str) -> sa.ColumnElement[object]:
        if name == "scheme":
            return self.table.c.parsed_payload
        return _PAPERS.c[name] if name in _IDENTITY else self.table.c[name]

    def list_row(self, row: JsonDict) -> JsonDict:
        """No scheme on a list page: it travels only on the single-row read."""
        return {k: v for k, v in row.items() if k != "scheme"}

    def search_text(self, row: JsonDict) -> str:
        """Key fields, mark and the scheme's metadata; never answer text."""
        scheme = row.get("scheme")
        metadata = scheme.get("metadata") if isinstance(scheme, dict) else None
        return canonical_search([*self.list_row(row).values(), metadata])

    def select(self) -> sa.Select[tuple[object, ...]]:
        return self._select(self.table.c.parsed_payload)

    partial_listing = True

    def list_select(self) -> sa.Select[tuple[object, ...]]:
        """Only the scheme's metadata, which ``q`` matches; never the questions."""
        metadata = self.table.c.parsed_payload["metadata"]
        return self._select(sa.func.jsonb_build_object("metadata", metadata))

    def _select(self, scheme: sa.ColumnElement[object]) -> sa.Select[tuple[object, ...]]:
        return sa.select(
            *(_PAPERS.c[name] for name in _IDENTITY),
            self.table.c.id,
            self.table.c.maximum_mark,
            scheme.label("scheme"),
            self.table.c.source_document,
            self.table.c.provenance,
            self.table.c.created_at,
            self.table.c.updated_at,
        ).select_from(self.table.join(_PAPERS, _PAPERS.c.id == self.table.c.paper_id))

    def values(self, session: Session, row: JsonDict) -> dict[str, object]:
        """``paper_id`` (the paper is created if missing), mark and payload.

        ``source_document`` is never among them.
        """
        identity = PaperRefRow.model_validate(row)  # the key fields, strictly
        if identity.session_year is None:
            msg = "a paper with no session year has no unique key"
            raise UnwritableRow(msg, field="sessionYear")
        if not subject_exists(session, identity.subject_code):
            msg = f"subject {identity.subject_code} does not exist"
            raise UnwritableRow(msg, field="subjectCode")
        resolved = resolve_paper(
            session,
            PaperIdentity(
                board=ExamBoard(identity.board),
                subject_code=identity.subject_code,
                session_month=SessionMonth(identity.session_month),
                session_year=identity.session_year,
                paper_number=identity.paper_number,
                paper_variant=identity.paper_variant,
            ),
        )
        if resolved is None:  # unreachable: the subject exists
            msg = f"no paper for subject {identity.subject_code}"
            raise UnwritableRow(msg, field="paperNumber")
        return {
            "paper_id": resolved[0],
            "maximum_mark": row["maximumMark"],
            "parsed_payload": row["scheme"],
        }

    def update(self, session: Session, live: Live, values: dict[str, object]) -> None:
        self._guarded(
            session,
            sa.update(self.table)
            .where(self.pk == live.id, _WRITABLE)
            .values(values)
            .returning(self.pk),
            live,
        )

    def delete(self, session: Session, live: Live) -> None:
        self._guarded(
            session,
            sa.delete(self.table).where(self.pk == live.id, _WRITABLE).returning(self.pk),
            live,
        )

    def _guarded(
        self,
        session: Session,
        statement: sa.Update | sa.Delete,
        live: Live,
    ) -> None:
        written = session.execute(statement).all()
        if len(written) != 1:
            raise ReferenceConflict(
                "protected_row",
                rows=[self.key_of(live.state.row)],
                reason=TEACHER,
            )


def board_findings(board: Board, subject_code: str) -> list[Finding]:
    """A scheme's board is the one its subject code belongs to: Cambridge or Pearson Edexcel.

    A scheme's metadata names only the subject code; the board follows from it, as
    :func:`lemely.db.scheme_corpus_repo._identity_from` derives it on ingest. Any other pairing
    (an Edexcel row for a Cambridge code, a Cambridge row for ``4MA1``, another board) is a key
    the scheme cannot vouch for.
    """
    if is_pearson_row(board, subject_code):
        return []
    if board == ExamBoard.caie.value and not is_pearson_subject(subject_code):
        return []
    return [
        Finding("board", "the board must be caie for a Cambridge code, edexcel for a Pearson one")
    ]


def _identity_findings(model: MarkSchemePayload, scheme: SchemeModel) -> list[Finding]:
    meta = scheme.metadata
    label = SESSION_MONTH_LABELS[SessionMonth(model.session_month)]
    pairs: list[tuple[str, object, object]] = [
        ("subject_code", meta.subject_code, model.subject_code),
        ("session_month", meta.session_month, label),
        ("session_year", meta.session_year, model.session_year),
        ("paper_number", meta.paper_number, model.paper_number),
        ("paper_variant", meta.paper_variant, model.paper_variant),
    ]
    return [
        Finding("scheme", f"metadata {name} is {got!r}; the key says {want!r}")
        for name, got, want in pairs
        if got != want
    ]


class MarkSchemesDataset(TableDataset):
    def __init__(self) -> None:
        super().__init__("mark_schemes", "Mark schemes", [MarkSchemeKind()])

    def is_admin_owned(self, owner: str | None) -> bool:
        return owner is not None and owner.startswith(ADMIN_PREFIX)

    def draft_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
    ) -> list[Issue]:
        """The syllabus total check at draft save.

        A mismatch is an error, unless a pending draft may change that paper's
        total before publish: then a warning, and publish decides.
        """
        issues = self.cross_rules(session, parsed, live)
        if not any(i.level == "error" for i in issues):
            return issues
        pending: set[tuple[str, str, object]] = {
            (str(key.get("board")), str(key.get("subjectCode")), key.get("paperNumber"))
            for (key,) in session.execute(
                sa.text(
                    "SELECT natural_key FROM reference_drafts WHERE dataset = 'catalogue' "
                    "AND status = 'pending' AND natural_key ->> 'kind' = 'paper'"
                )
            )
            if isinstance(key, dict)
        }
        papers: dict[int, tuple[str, str, object]] = {
            index: (str(model.board), model.subject_code, model.paper_number)
            for index, _kind, _change, model in parsed
            if isinstance(model, MarkSchemePayload)
        }
        return [
            dataclasses.replace(i, level="warning")
            if i.level == "error" and i.row is not None and papers.get(i.row) in pending
            else i
            for i in issues
        ]

    def cross_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
        *,
        context: Sequence[Change] = (),
        restoring: bool = False,
    ) -> list[Issue]:
        """``maximumMark`` equals the syllabus paper's total, as this publish leaves it."""
        del live, restoring
        checked: list[tuple[int, MarkSchemePayload]] = []
        for index, _kind, _change, model in parsed:
            if not isinstance(model, MarkSchemePayload):
                continue
            try:  # read as ``rules`` reads it, so ``"2.0"`` is 2 here too
                stated = SchemeModel.model_validate(model.scheme).metadata.maximum_mark
            except ValidationError:
                continue  # ``rules`` reports the scheme
            if stated == model.maximum_mark:  # otherwise ``rules`` reports the mismatch
                checked.append((index, model))
        if not checked:
            return []
        totals: dict[tuple[str, str, int], int | None] = {}
        for change in context:  # a syllabus paper added, edited or removed in this publish
            if change.dataset != "catalogue" or change.key.get("kind") != "paper":
                continue
            paper = (
                str(change.key["board"]),
                str(change.key["subjectCode"]),
                int(change.key["paperNumber"]),  # type: ignore[arg-type]
            )
            total = (change.payload or {}).get("totalMarks") if change.op == "upsert" else None
            totals[paper] = total if isinstance(total, int) else None
        wanted = {(m.board, m.subject_code, m.paper_number) for _, m in checked} - totals.keys()
        if wanted:
            found = session.execute(
                sa.text(
                    "SELECT board::text, subject_code, paper_number, total_marks "
                    "FROM syllabus_papers WHERE (board::text, subject_code, paper_number) "
                    "IN (SELECT * FROM unnest("
                    "CAST(:b AS text[]), CAST(:c AS text[]), CAST(:p AS int[])))"
                ),
                {
                    "b": [w[0] for w in wanted],
                    "c": [w[1] for w in wanted],
                    "p": [w[2] for w in wanted],
                },
            ).all()
            totals |= {(b, c, p): t for b, c, p, t in found}
        issues: list[Issue] = []
        for index, model in checked:
            paper = (model.board, model.subject_code, model.paper_number)
            total, source = expected_total(paper, model.session_year, totals.get(paper))
            if total is None:
                message = "no syllabus paper records this paper's total marks to check against"
                issues.append(Issue(index, "maximumMark", message, "warning"))
            elif total != model.maximum_mark:
                message = f"{source} totals {total} marks"
                issues.append(Issue(index, "maximumMark", message, "error"))
        return issues

    def paper_schemes(
        self, session: Session, papers: Iterable[tuple[str, str, int]]
    ) -> list[RowState]:
        """The live schemes of these syllabus papers (board, subject code, paper number)."""
        wanted = sorted(set(papers))
        if not wanted:
            return []
        kind = self.kinds[0]
        board = sa.cast(_PAPERS.c.board, sa.Text)
        found = session.execute(
            kind.select().where(
                sa.tuple_(board, _PAPERS.c.subject_code, _PAPERS.c.paper_number).in_(wanted)
            )
        ).mappings()
        return [kind.live_from(raw).state for raw in found]


DATASET = MarkSchemesDataset()
