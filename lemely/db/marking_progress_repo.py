"""Live progress of a marking run (redesign L6).

Any number of readers on any instance. Writers can overlap: the run's recorder thread
marks questions while the run itself changes stage or stops, and a lagging write from an
older attempt can still be in flight. Every write that edits a row in place (``set_error``,
``set_stage``, ``seed_questions``, ``mark_question``, ``stop_current``, ``set_missing``) reads
it with ``SELECT ... FOR UPDATE``, changes it and commits in one transaction, so an overlapping
writer waits for the first and re-reads its result instead of overwriting it. They all take an
optional ``attempt``: a writer from an older attempt does nothing. ``reset`` and
``begin_attempt`` both raise the attempt, so writers from before either one are stale.
Every write is a no-op when the row does not exist, so a recorder that outlives a deleted
paper never resurrects it. A run that has failed (``set_error``) is frozen the same way:
``set_stage`` and ``mark_question`` leave its row alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.marking import MarkingProgress

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence

    from sqlalchemy.orm import Session, sessionmaker
    from sqlalchemy.sql.dml import ReturningInsert

OwnerKind = Literal["student", "teacher"]
TileState = Literal["waiting", "done", "missing", "stopped"]
STAGES: tuple[str, ...] = ("queued", "scheme", "extract", "mark", "done", "no_scheme")
# A question being marked moves the run to "mark" only from these; a late write never
# drags a finished ("done", "no_scheme") run back.
_BEFORE_MARK: frozenset[str | None] = frozenset({None, "queued", "scheme", "extract"})


@dataclass(frozen=True, slots=True)
class QuestionState:
    """One question's tile; blank stays None until L12 supplies the flag."""

    id: str
    state: TileState
    blank: bool | None = None


@dataclass(frozen=True, slots=True)
class ProgressSnapshot:
    """A detached read of one run's progress row."""

    paper_id: uuid.UUID
    owner_kind: OwnerKind
    stage: str | None
    questions: tuple[QuestionState, ...]
    missing_pages: tuple[int, ...]
    mark_started_at: datetime | None
    updated_at: datetime
    attempt: int = 0
    error: str | None = None

    @property
    def done(self) -> int:
        """Questions the run has finished, including blank answers."""
        return sum(1 for q in self.questions if q.state == "done")


def _question(raw: Mapping[str, str | bool | None]) -> QuestionState:
    blank = raw.get("blank")
    return QuestionState(
        id=str(raw["id"]),
        state=cast("TileState", raw.get("state", "waiting")),
        blank=blank if isinstance(blank, bool) else None,
    )


def _locked_row(
    session: Session, paper_id: uuid.UUID, attempt: int | None = None
) -> MarkingProgress | None:
    """Read the row with ``FOR UPDATE``; ``None`` when it is gone or ``attempt`` is stale."""
    row = session.get(MarkingProgress, paper_id, with_for_update=True, populate_existing=True)
    if row is None or (attempt is not None and row.attempt != attempt):
        return None
    return row


def begin_attempt_statement(
    paper_id: uuid.UUID, *, owner_kind: OwnerKind, stage: str | None
) -> ReturningInsert[tuple[int]]:
    """The one statement that starts a new attempt, returning its number.

    Creates the row at attempt 1, or wipes the previous run's progress and raises the
    attempt by one. :meth:`MarkingProgressRepository.begin_attempt` runs it on its own;
    :meth:`~lemely.db.upload_repo.StudentUploadRepository.claim_run` runs it inside the
    transaction that admits a student's run, so admission and the raise commit together.
    """
    if stage is not None and stage not in STAGES:
        raise ValueError(f"Unknown marking stage: {stage}")
    stmt = insert(MarkingProgress).values(
        paper_id=paper_id,
        owner_kind=owner_kind,
        stage=stage,
        questions=[],
        missing_pages=[],
        attempt=1,
    )
    return stmt.on_conflict_do_update(
        index_elements=[MarkingProgress.paper_id],
        set_={
            "stage": stage,
            "questions": sa.cast(sa.literal("[]"), MarkingProgress.questions.type),
            "missing_pages": sa.cast(sa.literal("[]"), MarkingProgress.missing_pages.type),
            "mark_started_at": None,
            "attempt": MarkingProgress.attempt + 1,
            "delivery": None,
            "error": None,
            "updated_at": sa.func.now(),
        },
    ).returning(MarkingProgress.attempt)


class MarkingProgressRepository:
    """CRUD for marking progress rows."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sm = session_factory

    def reset(self, paper_id: uuid.UUID, *, owner_kind: OwnerKind) -> int:
        """Start a fresh run with no stage yet and return the new attempt number.

        This is :meth:`begin_attempt` with ``stage=None``: it creates the row or wipes the
        previous run's progress, raises the attempt, clears ``delivery`` and ``error``, and
        keeps the row's existing ``owner_kind``. Only writers that pass ``attempt`` are
        fenced off by the raise; a writer that omits it still writes to the new run.

        One run calls either this or :meth:`begin_attempt` / :meth:`claim_delivery`, never
        both: a reset after claiming would cancel the run's own attempt.
        """
        return self.begin_attempt(paper_id, owner_kind=owner_kind, stage=None)

    def begin_attempt(
        self, paper_id: uuid.UUID, *, owner_kind: OwnerKind, stage: str | None
    ) -> int:
        """Start a new marking attempt and return its number (1, 2, ...).

        Called when marking is requested, before the Cloud Task exists. It wipes the
        previous run's tiles and error, and clears ``delivery`` so the new attempt's
        first delivery can claim it. The returned number names the task, so a task
        left over from an older attempt can never run (:meth:`claim_delivery`).
        """
        upsert = begin_attempt_statement(paper_id, owner_kind=owner_kind, stage=stage)
        with self._sm.begin() as session:
            return int(session.execute(upsert).scalar_one())

    def claim_delivery(self, paper_id: uuid.UUID, *, attempt: int, delivery: int) -> bool:
        """``True`` iff this worker now owns ``attempt`` at Cloud Tasks retry ``delivery``.

        One conditional ``UPDATE``. Cloud Tasks delivers at least once, so the same
        delivery can arrive twice: only the first claims it. A higher retry count (the
        earlier worker died or timed out) takes over. A task whose attempt is no longer
        the row's attempt (marking was started again since) never claims.
        """
        stmt = (
            sa.update(MarkingProgress)
            .where(
                MarkingProgress.paper_id == paper_id,
                MarkingProgress.attempt == attempt,
                sa.or_(MarkingProgress.delivery.is_(None), MarkingProgress.delivery < delivery),
            )
            .values(delivery=delivery, updated_at=sa.func.now())
        )
        with self._sm.begin() as session:
            result = session.execute(stmt)
            return int(getattr(result, "rowcount", 0) or 0) == 1

    def set_error(self, paper_id: uuid.UUID, message: str, *, attempt: int | None = None) -> None:
        """Store the stopped run's message, limited to 500 characters.

        This is also the run's terminal-failure fence. It commits under the row lock, so a
        ``set_stage`` or ``mark_question`` still in flight (a recorder whose ``stop`` timed
        out) either landed before it, and the failure sees its result, or finds the error
        and writes nothing. ``stop_current`` is not fenced: it is how the failed run labels
        the tile it was marking. The next ``reset`` or ``begin_attempt`` clears the error.
        """
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None:
                return
            row.error = message[:500]

    def set_stage(self, paper_id: uuid.UUID, stage: str, *, attempt: int | None = None) -> None:
        """Move the run to ``stage``; a run that has failed (``set_error``) stays put."""
        if stage not in STAGES:
            raise ValueError(f"Unknown marking stage: {stage}")
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None or row.error is not None:
                return
            row.stage = stage
            if stage == "mark" and row.mark_started_at is None:
                row.mark_started_at = datetime.now(UTC)

    def seed_questions(
        self, paper_id: uuid.UUID, question_ids: Sequence[str], *, attempt: int | None = None
    ) -> None:
        """Lay out tiles in mark-scheme order, preserving recorded states."""
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None:
                return
            existing = {str(q["id"]): q for q in row.questions}
            row.questions = [
                existing.get(qid, {"id": qid, "state": "waiting", "blank": None})
                for qid in dict.fromkeys(question_ids)
            ]

    def mark_question(
        self,
        paper_id: uuid.UUID,
        question_id: str,
        *,
        blank: bool | None = None,
        attempt: int | None = None,
    ) -> None:
        """Record one question as marked. ``blank`` is the L12 flag; L6 passes ``None``.

        A tile already ``stopped`` is left exactly as it is: the run stopped it, and a
        write still in flight from that run's recorder must not revive it. The same goes
        for a run that has failed (``set_error``): its row is as the failure left it.
        """
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None or row.error is not None:
                return
            questions = [dict(q) for q in row.questions]
            for q in questions:
                if q["id"] == question_id:
                    if q["state"] == "stopped":
                        return
                    q["state"], q["blank"] = "done", blank
                    break
            else:
                questions.append({"id": question_id, "state": "done", "blank": blank})
            row.questions = questions
            if row.stage in _BEFORE_MARK:
                row.stage = "mark"
            if row.mark_started_at is None:
                row.mark_started_at = datetime.now(UTC)

    def stop_current(self, paper_id: uuid.UUID, *, attempt: int | None = None) -> None:
        """Label the first waiting question as stopped during marking."""
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None or row.stage != "mark":
                return
            questions = [dict(q) for q in row.questions]
            for q in questions:
                if q["state"] == "waiting":
                    q["state"] = "stopped"
                    break
            row.questions = questions

    def set_missing(
        self,
        paper_id: uuid.UUID,
        *,
        pages: Sequence[int],
        question_ids: Sequence[str],
        attempt: int | None = None,
    ) -> None:
        """Name missing pages and the questions they hold."""
        targets = set(question_ids)
        with self._sm.begin() as session:
            row = _locked_row(session, paper_id, attempt)
            if row is None:
                return
            row.missing_pages = sorted(set(pages))
            row.questions = [
                {**q, "state": "missing"} if q["id"] in targets else dict(q) for q in row.questions
            ]

    def get(self, paper_id: uuid.UUID) -> ProgressSnapshot | None:
        with self._sm() as session:
            row = session.get(MarkingProgress, paper_id)
            if row is None:
                return None
            return ProgressSnapshot(
                paper_id=row.paper_id,
                owner_kind=cast("OwnerKind", row.owner_kind),
                stage=row.stage,
                questions=tuple(_question(q) for q in row.questions),
                missing_pages=tuple(int(p) for p in row.missing_pages),
                mark_started_at=row.mark_started_at,
                updated_at=row.updated_at,
                attempt=row.attempt,
                error=row.error,
            )


__all__ = [
    "STAGES",
    "MarkingProgressRepository",
    "OwnerKind",
    "ProgressSnapshot",
    "QuestionState",
    "TileState",
]
