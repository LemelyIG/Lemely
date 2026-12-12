"""Per-question cells and open review items for class exam views (L8).

Read-only. Attempt ids arrive as strings from the history store; malformed
ids are skipped rather than raised, because they can only come from a store
row that never addressed a database attempt.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import distinct, func, select

from lemely.core.class_exams import QuestionCell, natural_question_key
from lemely.db.models.attempts import QuestionResult
from lemely.db.models.deletion import ClassPaperExclusion
from lemely.db.models.enums import MarkerSource, ReviewStatus
from lemely.db.models.ops import ReviewQueueItem

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from sqlalchemy.orm import Session, sessionmaker


@dataclass(frozen=True)
class AnswerRow:
    """One student's answer to one question."""

    question_result_id: str
    awarded: int | None
    maximum: int
    student_answer: str | None
    review_item_id: str | None


@dataclass(frozen=True)
class PaperQuestionRow:
    """One question of one paper, for the student-paper view."""

    question_result_id: str
    question_id: str
    topic: str | None
    awarded: int | None
    maximum: int
    review_reason: str | None
    review_item_id: str | None
    student_answer: str | None = None
    expected_answer: str | None = None
    feedback: str | None = None
    not_counted: bool = False


def _uuids(ids: Sequence[str]) -> list[uuid.UUID]:
    out: list[uuid.UUID] = []
    for raw in ids:
        try:
            out.append(uuid.UUID(raw))
        except (ValueError, TypeError):
            continue
    return out


def _mark(qr: QuestionResult) -> int | None:
    if qr.marker_source == MarkerSource.blank:
        return None
    return qr.teacher_awarded_marks if qr.teacher_awarded_marks is not None else qr.awarded_marks


class ExamCellsRepository:
    """Reads ``question_results`` and open ``review_queue_items`` for attempts."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sm = session_factory

    def _rows(self, session: Session, ids: list[uuid.UUID]) -> list[QuestionResult]:
        return list(
            session.scalars(
                select(QuestionResult)
                .where(QuestionResult.attempt_id.in_(ids))
                .order_by(QuestionResult.attempt_id, QuestionResult.created_at, QuestionResult.id)
            )
        )

    def cells_for_attempts(self, attempt_ids: Sequence[str]) -> dict[str, tuple[QuestionCell, ...]]:
        """``attempt_id -> cells`` in natural question order; first row wins per question."""
        ids = _uuids(attempt_ids)
        if not ids:
            return {}
        out: dict[str, dict[str, QuestionCell]] = {}
        with self._sm() as session:
            for qr in self._rows(session, ids):
                per = out.setdefault(str(qr.attempt_id), {})
                per.setdefault(
                    qr.question_id,
                    QuestionCell(
                        question_id=qr.question_id,
                        topic=qr.topic,
                        awarded=_mark(qr),
                        maximum=qr.maximum_marks,
                        question_result_id=str(qr.id),
                        not_counted=qr.not_counted,
                    ),
                )
        return {
            attempt: tuple(
                sorted(cells.values(), key=lambda c: natural_question_key(c.question_id))
            )
            for attempt, cells in out.items()
        }

    def unshared_from_all(
        self, attempt_ids: Sequence[str], class_ids: Collection[uuid.UUID]
    ) -> frozenset[str]:
        """The ``attempt_ids`` unshared from every one of ``class_ids`` (D9, R8).

        Pass the caller's classes that roster the student, as
        :func:`~lemely.db.review_repo.visible_rosters` gives them. An attempt
        this returns is one whose review items
        :meth:`~lemely.db.review_repo.ReviewService.list_queue` hides from that
        caller, so a count that leaves these out agrees with the queue (#394).
        No classes hides nothing: the queue shows such a caller nothing either.
        """
        ids = _uuids(attempt_ids)
        classes = set(class_ids)
        if not ids or not classes:
            return frozenset()
        with self._sm() as session:
            rows = session.scalars(
                select(ClassPaperExclusion.attempt_id)
                .where(
                    ClassPaperExclusion.attempt_id.in_(ids),
                    ClassPaperExclusion.class_id.in_(classes),
                )
                .group_by(ClassPaperExclusion.attempt_id)
                .having(func.count(distinct(ClassPaperExclusion.class_id)) == len(classes))
            ).all()
        return frozenset(str(attempt) for attempt in rows)

    def open_review_counts(self, attempt_ids: Sequence[str]) -> dict[str, int]:
        """``attempt_id -> open review items`` (attempts with none are absent)."""
        ids = _uuids(attempt_ids)
        if not ids:
            return {}
        with self._sm() as session:
            rows = session.execute(
                select(ReviewQueueItem.attempt_id, func.count())
                .where(
                    ReviewQueueItem.attempt_id.in_(ids), ReviewQueueItem.status == ReviewStatus.open
                )
                .group_by(ReviewQueueItem.attempt_id)
            ).all()
        return {str(attempt): int(count) for attempt, count in rows}

    def open_review_items(self, attempt_ids: Sequence[str]) -> dict[str, str]:
        """``question_result_id -> open review item id``."""
        ids = _uuids(attempt_ids)
        if not ids:
            return {}
        with self._sm() as session:
            rows = session.execute(
                select(ReviewQueueItem.question_result_id, ReviewQueueItem.id).where(
                    ReviewQueueItem.attempt_id.in_(ids),
                    ReviewQueueItem.status == ReviewStatus.open,
                    ReviewQueueItem.question_result_id.is_not(None),
                )
            ).all()
        return {str(qr): str(item) for qr, item in rows}

    def answers_for_question(
        self, attempt_ids: Sequence[str], question_id: str
    ) -> dict[str, AnswerRow]:
        """``attempt_id -> answer`` for one question."""
        ids = _uuids(attempt_ids)
        if not ids:
            return {}
        items = self.open_review_items(attempt_ids)
        out: dict[str, AnswerRow] = {}
        with self._sm() as session:
            for qr in self._rows(session, ids):
                if qr.question_id != question_id:
                    continue
                out.setdefault(
                    str(qr.attempt_id),
                    AnswerRow(
                        question_result_id=str(qr.id),
                        awarded=_mark(qr),
                        maximum=qr.maximum_marks,
                        student_answer=qr.student_answer,
                        review_item_id=items.get(str(qr.id)),
                    ),
                )
        return out

    def paper_questions(self, attempt_id: str) -> list[PaperQuestionRow]:
        """Every question of one attempt, natural order."""
        ids = _uuids([attempt_id])
        if not ids:
            return []
        items = self.open_review_items([attempt_id])
        seen: dict[str, PaperQuestionRow] = {}
        with self._sm() as session:
            for qr in self._rows(session, ids):
                seen.setdefault(
                    qr.question_id,
                    PaperQuestionRow(
                        question_result_id=str(qr.id),
                        question_id=qr.question_id,
                        topic=qr.topic,
                        awarded=_mark(qr),
                        maximum=qr.maximum_marks,
                        review_reason=qr.review_reason,
                        review_item_id=items.get(str(qr.id)),
                        student_answer=qr.student_answer,
                        expected_answer=qr.expected_answer,
                        feedback=qr.feedback,
                        not_counted=qr.not_counted,
                    ),
                )
        return sorted(seen.values(), key=lambda q: natural_question_key(q.question_id))
