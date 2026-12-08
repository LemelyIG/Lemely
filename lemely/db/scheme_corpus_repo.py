"""Scheme corpus persistence (spec 2026-09-03 §4.3). First production writer of ``mark_schemes``.

:class:`SchemeCorpusRepository` replaces the directory scan
``resolve_mark_scheme`` used to perform against parsed mark-scheme JSON files
on disk: the teacher's ``POST /schemes`` now writes one row per paper to the
existing ``mark_schemes`` table (joined to ``papers``, the same tables
:mod:`lemely.db.question_bank_repo` already writes for past-paper questions),
and :meth:`find_for` replaces the scan for the read side. No migration —
``mark_schemes.paper_id`` is already unique, so "insert or replace" is exactly
"the one row for this paper's identity".

Two things matter about how ``papers``/``subjects`` rows come to exist here:

1. **A paper's identity is six columns** (board, subject code, session month,
   session year, paper number, variant — ``uq_papers_identity``), exactly the
   detected metadata a parsed mark scheme carries. :func:`_identity_from`
   builds that identity from a :class:`~lemely.core.loose_schemas.
   MarkSchemeMetadata`, and :func:`~lemely.db.question_bank_repo.resolve_paper`
   (get-or-create) is the very same helper
   :meth:`~lemely.db.question_bank_repo.QuestionBankService.
   link_past_paper_rows` uses — one get-or-create path for ``papers``, not two
   that could drift. Cambridge papers fill the last two columns from the two digits of the
   paper code; Pearson Edexcel papers (``4MA1``/``4XMA1``) carry paper 1 or 2 plus the tier
   and R flag in ``paper_variant``, a convention written down once in
   :mod:`lemely.db.pearson_paper`. :func:`identity_from_stem` and :func:`stem_from_identity`
   read and write the file stem of either family; :func:`_identity_from` picks the board from
   the subject code (Cambridge's four digits stay ``caie``, exactly as before).
2. **A subject with no bundled syllabus taxonomy cannot be stored.**
   ``subjects.name`` is ``NOT NULL`` and the only honest source for it is the
   transcribed name in the bundled taxonomy (see
   :func:`~lemely.db.question_bank_repo.resolve_paper`'s docstring); a scheme
   for a subject the taxonomy does not know is a real, silent
   :meth:`SchemeCorpusRepository.store` outcome — ``None`` — not an
   exception. There is no partial write on that path: nothing is added to the
   session before the taxonomy check fails.

**Matching (``find_for``) is keyed on the caller's detected metadata, not on
free text.** A near-miss on subject, paper number, variant, or session month
must never resolve to a different paper's scheme — that would silently grade
a student's work against the wrong mark scheme. The one deliberate exception
is the session year: when the caller has not detected one (``session_year is
None``), the newest matching paper wins rather than the query matching
nothing, because a still-legible scan with an undetectable year is exactly
the case this corpus most needs to serve.

The corpus is global, not tenant-scoped (spec §4.3): these are public CAIE
exam documents, so unlike :mod:`~lemely.db.teacher_paper_repo` there is no
visibility filter anywhere in this module.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from lemely.core.loose_schemas import MarkScheme, MarkSchemeMetadata
from lemely.db.models.academic import MarkScheme as MarkSchemeRecord
from lemely.db.models.academic import Paper
from lemely.db.models.enums import SESSION_MONTH_LABELS, ExamBoard, SessionMonth
from lemely.db.pearson_paper import format_pearson_stem, is_pearson_subject, parse_pearson_stem
from lemely.db.question_bank_repo import PaperIdentity, resolve_paper
from lemely.io.metadata import parse_caie_filename_metadata, parse_caie_qp_filename_metadata
from lemely.reference_admin.guards import lock_reference, removed_by_admin

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.schemas import ExamMetadata
    from lemely.reference_admin.types import JsonDict


_SESSION_MONTH_BY_LABEL: Final[dict[str, SessionMonth]] = {
    label: member for member, label in SESSION_MONTH_LABELS.items()
}
"""Inverse of the display map, derived the same way
:mod:`lemely.db.question_bank_repo` derives its own copy — from
``SESSION_MONTH_LABELS``, so the two cannot drift apart. Not imported from
that module: its copy is a module-private implementation detail, not part of
that module's public surface."""


@dataclass(frozen=True, slots=True)
class SchemeCorpusRow:
    """One ``mark_schemes``/``papers`` join, read-shaped for the teacher console."""

    id: uuid.UUID
    doc: str
    paper_number: int
    paper_variant: int
    session_month: SessionMonth
    session_year: int | None
    maximum_mark: int
    question_count: int
    created_at: datetime


def _identity_from(meta: MarkSchemeMetadata) -> PaperIdentity | None:
    """Build the ``papers`` identity a parsed scheme's header metadata carries.

    The board follows the subject code: ``edexcel`` for a Pearson code, ``caie`` otherwise.

    ``None`` only if ``meta.session_month`` fails to map through
    :data:`_SESSION_MONTH_BY_LABEL` — in practice this cannot happen, since
    every member of :class:`~lemely.core.loose_schemas.SessionMonth` has an
    entry in ``SESSION_MONTH_LABELS``, but the check keeps this function total
    rather than assuming a schema invariant it does not itself enforce.
    """
    month = _SESSION_MONTH_BY_LABEL.get(meta.session_month)
    if month is None:
        return None
    return PaperIdentity(
        board=ExamBoard.edexcel if is_pearson_subject(meta.subject_code) else ExamBoard.caie,
        subject_code=meta.subject_code,
        session_month=month,
        session_year=meta.session_year,
        paper_number=meta.paper_number,
        paper_variant=meta.paper_variant,
    )


_CAIE_LETTER_BY_MONTH: Final[dict[SessionMonth, str]] = {
    SessionMonth.may_june: "s",
    SessionMonth.oct_nov: "w",
    SessionMonth.feb_mar: "m",
}
"""Cambridge's session letter in a file stem; the inverse of ``io.metadata._SESSION_MONTHS``.
No January and no specimen: Cambridge stems carry neither."""

_STEM_KINDS: Final[frozenset[str]] = frozenset({"ms", "qp"})


def _caie_identity_from_stem(stem: str) -> PaperIdentity | None:
    """A Cambridge stem (``0580_s23_ms_12``, ``..._qp_...``) read the way ingestion reads it."""
    if stem != PurePath(stem).name:
        return None
    for parse in (parse_caie_filename_metadata, parse_caie_qp_filename_metadata):
        try:
            meta = parse(f"{stem}.pdf")
        except ValueError:
            continue
        month = _SESSION_MONTH_BY_LABEL.get(meta.session_month)
        if month is None:
            return None
        return PaperIdentity(
            board=ExamBoard.caie,
            subject_code=meta.subject_code,
            session_month=month,
            session_year=meta.session_year,
            paper_number=meta.paper_number,
            paper_variant=meta.paper_variant,
        )
    return None


def identity_from_stem(stem: str) -> PaperIdentity | None:
    """The ``papers`` identity a file stem names, Pearson or Cambridge; ``None`` if neither.

    Cambridge stems (``0625_s23_ms_42``) resolve exactly as ingestion resolves them, to the
    ``caie`` board. Pearson stems (``4MA1_j19_ms_1H``) resolve to the ``edexcel`` board with
    the tier and R flag in ``paper_variant`` (see :mod:`lemely.db.pearson_paper`). A stem in
    neither convention is ``None``, never a near guess. The two conventions cannot overlap:
    Cambridge codes are four digits, Pearson's start ``4MA1`` or ``4XMA1``.
    """
    pearson = parse_pearson_stem(stem)
    if pearson is None:
        return _caie_identity_from_stem(stem)
    return PaperIdentity(
        board=ExamBoard.edexcel,
        subject_code=pearson.subject_code,
        session_month=pearson.session_month,
        session_year=pearson.session_year,
        paper_number=pearson.paper_number,
        paper_variant=pearson.paper_variant,
    )


def stem_from_identity(identity: PaperIdentity, *, kind: str = "ms") -> str | None:
    """The canonical stem for ``identity``: the inverse of :func:`identity_from_stem`.

    ``kind`` is ``"ms"`` (mark scheme, the scheme identity) or ``"qp"`` (question paper). ``None``
    when the identity has no stem in its board's convention: a Cambridge January or specimen, a
    Pearson variant outside the F/H/R encoding, a missing year, or another board.
    """
    if kind not in _STEM_KINDS:
        msg = f"unknown stem kind: {kind!r}"
        raise ValueError(msg)
    if identity.board is ExamBoard.edexcel:
        return format_pearson_stem(
            identity.subject_code,
            identity.session_month,
            identity.session_year,
            identity.paper_number,
            identity.paper_variant,
            kind=kind,
        )
    letter = _CAIE_LETTER_BY_MONTH.get(identity.session_month)
    year = identity.session_year
    if (
        identity.board is not ExamBoard.caie
        or letter is None
        or year is None
        or not 2000 <= year <= 2099
        or not re.fullmatch(r"\d{4}", identity.subject_code)
        or not 1 <= identity.paper_number <= 9
        or not 1 <= identity.paper_variant <= 9
    ):
        return None
    return (
        f"{identity.subject_code}_{letter}{year % 100:02d}_{kind}_"
        f"{identity.paper_number}{identity.paper_variant}"
    )


def _console_key(identity: PaperIdentity) -> JsonDict:
    """The reference console's key of the scheme for ``identity``."""
    return {
        "board": identity.board.value,
        "subjectCode": identity.subject_code,
        "sessionMonth": identity.session_month.value,
        "sessionYear": identity.session_year,
        "paperNumber": identity.paper_number,
        "paperVariant": identity.paper_variant,
    }


def _row(ms: MarkSchemeRecord, paper: Paper) -> SchemeCorpusRow:
    doc = (
        Path(ms.source_document).name
        if ms.source_document
        else f"{paper.subject_code}_{paper.paper_number}{paper.paper_variant}.json"
    )
    return SchemeCorpusRow(
        id=ms.id,
        doc=doc,
        paper_number=paper.paper_number,
        paper_variant=paper.paper_variant,
        session_month=paper.session_month,
        session_year=paper.session_year,
        maximum_mark=ms.maximum_mark,
        question_count=len(ms.parsed_payload["questions"]),
        created_at=ms.created_at,
    )


class SchemeCorpusRepository:
    """The parsed mark-scheme corpus on ``papers``/``mark_schemes`` (spec §4.3, DS5)."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Bind to a ``sessionmaker`` (mirrors every other repo in this package)."""
        self._sm = session_factory

    def store(self, scheme: MarkScheme, *, provenance: str) -> uuid.UUID | None:
        """Insert or replace the ``mark_schemes`` row for the scheme's paper.

        ``None`` when the scheme's subject has no bundled syllabus taxonomy —
        see the module docstring; a real, silent branch, not an error.
        """
        identity = _identity_from(scheme.metadata)
        if identity is None:
            return None
        with self._sm.begin() as session:
            resolved = resolve_paper(session, identity)
            if resolved is None:
                return None
            paper_id, _created = resolved
            payload = scheme.model_dump(mode="json")
            # Deliberately the cover-page total, not a re-derived sum:
            # `Question.marks` is documented as 0 for a container question
            # that only groups sub-parts (e.g. "3" wrapping "3a"/"3b"), so
            # `sum(q.marks for q in scheme.questions)` would undercount any
            # structured paper whose top-level questions are containers.
            # `metadata.maximum_mark` is the one field in the payload that is
            # always the real paper total, regardless of question shape.
            maximum = scheme.metadata.maximum_mark
            # Atomic upsert: a concurrent corpus insert cannot raise a unique
            # violation here, and this (teacher) write always wins.
            statement = insert(MarkSchemeRecord).values(
                paper_id=paper_id,
                maximum_mark=maximum,
                parsed_payload=payload,
                provenance=provenance,
            )
            upsert = statement.on_conflict_do_update(
                index_elements=[MarkSchemeRecord.paper_id],
                set_={
                    "maximum_mark": statement.excluded.maximum_mark,
                    "parsed_payload": statement.excluded.parsed_payload,
                    "provenance": statement.excluded.provenance,
                },
            ).returning(MarkSchemeRecord.id)
            return session.execute(upsert).scalar_one()

    def store_corpus(self, scheme: MarkScheme, *, provenance: str) -> uuid.UUID | None:
        """Store corpus data only if no non-corpus scheme owns the paper.

        The conflict predicate runs under PostgreSQL's row lock, including when
        a teacher upload races this insert. Existing source documents are kept.
        A scheme an admin removed is not re-added (D19): ``None``, as when refused.
        """
        if not provenance.startswith("corpus:"):
            raise ValueError("corpus provenance must start with corpus:")
        identity = _identity_from(scheme.metadata)
        if identity is None:
            return None
        with self._sm.begin() as session:
            lock_reference(session, shared=True)
            if removed_by_admin(session, "mark_schemes", [_console_key(identity)]):
                return None
            resolved = resolve_paper(session, identity)
            if resolved is None:
                return None
            statement = insert(MarkSchemeRecord).values(
                paper_id=resolved[0],
                maximum_mark=scheme.metadata.maximum_mark,
                parsed_payload=scheme.model_dump(mode="json"),
                provenance=provenance,
            )
            upsert = statement.on_conflict_do_update(
                index_elements=[MarkSchemeRecord.paper_id],
                set_={
                    "maximum_mark": statement.excluded.maximum_mark,
                    "parsed_payload": statement.excluded.parsed_payload,
                    "provenance": statement.excluded.provenance,
                },
                where=MarkSchemeRecord.provenance.startswith("corpus:"),
            ).returning(MarkSchemeRecord.id)
            return session.execute(upsert).scalar_one_or_none()

    def get_source_document(self, scheme_id: uuid.UUID) -> str | None:
        """Return the currently-stored object key for ``scheme_id``'s PDF, or ``None``.

        Read-only counterpart to :meth:`set_source_document`. ``store`` reuses
        the same ``scheme_id`` when a paper identity is already in the corpus
        (insert-or-replace), so a re-upload's caller must read the *previous*
        key here before uploading the new PDF and calling
        ``set_source_document`` with the new one — otherwise a same-filename
        re-upload collides with a create-only backend, and a different-filename
        re-upload orphans the old object forever (spec §4.1).
        """
        with self._sm() as session:
            row = session.get(MarkSchemeRecord, scheme_id)
            return None if row is None else row.source_document

    def set_source_document(self, scheme_id: uuid.UUID, key: str) -> None:
        """Record the uploaded PDF's object key. A silent no-op for an unknown id."""
        with self._sm.begin() as session:
            row = session.get(MarkSchemeRecord, scheme_id)
            if row is not None:
                row.source_document = key

    def list_rows(self) -> list[SchemeCorpusRow]:
        """Every stored scheme, newest first, for the teacher console's ``GET /schemes``."""
        stmt = (
            select(MarkSchemeRecord, Paper)
            .join(Paper, Paper.id == MarkSchemeRecord.paper_id)
            .order_by(MarkSchemeRecord.created_at.desc())
        )
        with self._sm() as session:
            return [_row(ms, paper) for ms, paper in session.execute(stmt)]

    def find_for(self, metadata: ExamMetadata) -> MarkScheme | None:
        """The corpus scheme matching detected exam metadata, or ``None``.

        Every field on ``metadata`` narrows the match — subject, paper
        number, variant, and (when detected) session month and year — so a
        near-miss on any one of them returns ``None`` rather than a different
        paper's scheme (module docstring). Omitting the year is the sole
        exception: the newest matching paper wins instead of the query
        matching nothing.
        """
        month = _SESSION_MONTH_BY_LABEL.get(metadata.session_month)
        if month is None:
            # Fail closed, not open: dropping the session-month filter here
            # would let this fall through to whatever else matches on
            # subject/paper/variant, from a *different* session — exactly
            # the wrong-scheme outcome this repository must never produce.
            # Unreachable in practice today (``ExamMetadata.session_month``
            # is a ``Literal`` on a ``StrictModel``, so every valid value
            # already has an entry in ``_SESSION_MONTH_BY_LABEL``), but this
            # is the one place in the module where "match everything" would
            # be the wrong default if that constraint ever loosened.
            return None
        conditions = [
            Paper.subject_code == metadata.subject_code,
            Paper.paper_number == metadata.paper_number,
            Paper.paper_variant == metadata.paper_variant,
            Paper.session_month == month,
        ]
        if metadata.session_year is not None:
            conditions.append(Paper.session_year == metadata.session_year)
        stmt = (
            select(MarkSchemeRecord)
            .join(Paper, Paper.id == MarkSchemeRecord.paper_id)
            .where(*conditions)
            .order_by(Paper.session_year.desc().nulls_last(), MarkSchemeRecord.created_at.desc())
            .limit(1)
        )
        with self._sm() as session:
            row = session.scalars(stmt).one_or_none()
            return None if row is None else MarkScheme.model_validate(row.parsed_payload)


__all__ = [
    "SchemeCorpusRepository",
    "SchemeCorpusRow",
    "identity_from_stem",
    "stem_from_identity",
]
