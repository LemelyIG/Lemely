"""Read, crop and challenge one marked paper for the S1 result screen (lane L7).

A caller is a student (their own attempts) or a parent (attempts of a linked
child). One rule, :func:`_visible_attempt`, decides visibility for every method,
and every "not yours", "deleted", "no such id" and "malformed id" is the same
:class:`PaperResultNotFoundError` with the same message, so no route built on
this service can be used to learn which attempt ids exist.

The 0.70 confidence line is decided here and nowhere else: it picks which losses
show the scheme wording, whether a challenge needs a confirm step, and how long
the reason must be. The web layer forwards the decision per question.

Nothing here reads or returns an integrity flag, ``review_reason`` or the per-point
``awarded`` verdict (QUALITY-BAR.md; the self-review reveal contract).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 - dataclass field type, read at runtime
from typing import TYPE_CHECKING, Literal

from pydantic import ValidationError
from sqlalchemy import func, select

from lemely.core.schemas import SourceBox
from lemely.db.attempt_repo import self_review_withheld_ids
from lemely.db.models.attempts import Attempt, QuestionResult, QuestionResultPoint, Upload
from lemely.db.models.challenges import CHALLENGES_PER_PAPER, REASON_MAX_CHARS, MarkChallenge
from lemely.db.models.enums import (
    AttemptOrigin,
    BoundarySource,
    MarkerSource,
    ReviewReason,
    ReviewStatus,
    SessionMonth,
)
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.users import ParentChildLink, User
from lemely.db.self_review_repo import _PointFlags, points_are_settleable, question_sort_key

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

#: At or above this, the marker was sure: a challenge needs a confirm step, a
#: 40-character reason and the scheme tick, and the loss shows no scheme wording.
LOW_CONFIDENCE = 0.70
#: The reason length asked for on a confident mark.
CONFIDENT_REASON_CHARS = 40
#: The reason length asked for on a low-confidence mark (the table's own floor).
LOW_CONFIDENCE_REASON_CHARS = 20
#: The one message every visibility failure carries.
NOT_FOUND_MESSAGE = "No such paper"

Viewer = Literal["student", "parent"]
ChallengeState = Literal["open", "kept", "changed"]
RefusalCode = Literal["already_sent", "no_loss", "pending_teacher", "limit", "no_reviewer"]

_SCORED_SOURCES = frozenset({MarkerSource.deterministic, MarkerSource.ai})


class PaperResultError(Exception):
    """Base class for result-screen failures."""


class PaperResultNotFoundError(PaperResultError):
    """Not visible to this caller, deleted, absent or malformed. One message for all."""

    def __init__(self) -> None:
        super().__init__(NOT_FOUND_MESSAGE)


class PaperResultValidationError(PaperResultError):
    """Stored data that cannot be served (a box that is not renderable)."""


class ChallengeRefusedError(PaperResultError):
    """The question cannot be challenged now. ``code`` says why (409)."""

    def __init__(self, code: RefusalCode) -> None:
        super().__init__(code)
        self.code: RefusalCode = code


class ChallengeInvalidError(PaperResultError):
    """The reason or the tick does not meet the rule for this question (422)."""


@dataclass(frozen=True, slots=True)
class ChallengeRule:
    """What sending a challenge on one question takes."""

    confirm: bool
    min_chars: int
    needs_tick: bool


@dataclass(frozen=True, slots=True)
class Reviewer:
    """The teacher a challenge goes to, and the class that makes them the reviewer."""

    teacher_id: uuid.UUID
    teacher_name: str
    class_name: str


@dataclass(frozen=True, slots=True)
class ChallengeView:
    """A challenge already sent on one question."""

    state: ChallengeState
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class ResultQuestion:
    """One question row of the result screen."""

    question_result_id: uuid.UUID
    question_id: str
    topic: str | None
    awarded: int
    maximum: int
    confidence: float
    feedback: str | None
    scheme_text: str | None
    has_crop: bool
    marker_scored: bool
    pending_teacher: bool
    self_reviewable: bool
    challenge: ChallengeView | None
    not_counted: bool = False

    @property
    def lost(self) -> int:
        """Marks to win back on this question, never negative; none when it is not counted."""
        return 0 if self.not_counted else max(self.maximum - self.awarded, 0)


@dataclass(frozen=True, slots=True)
class PaperResultView:
    """Everything the result screen shows for one attempt."""

    attempt_id: uuid.UUID
    viewer: Viewer
    subject_code: str | None
    paper_number: int | None
    paper_variant: int | None
    session_month: SessionMonth | None
    session_year: int | None
    awarded: int
    maximum: int
    percentage: float
    grade: str | None
    boundary_source: BoundarySource | None
    recorded_at: datetime
    previous_awarded: int | None
    is_first_paper: bool
    questions: list[ResultQuestion]
    challenges_used: int
    reviewer: Reviewer | None

    @property
    def challenge_limit(self) -> int:
        """Challenges allowed on one paper."""
        return CHALLENGES_PER_PAPER


def challenge_rule(confidence: float) -> ChallengeRule:
    """The friction for challenging a mark the marker was ``confidence`` sure of."""
    if confidence >= LOW_CONFIDENCE:
        return ChallengeRule(confirm=True, min_chars=CONFIDENT_REASON_CHARS, needs_tick=True)
    return ChallengeRule(confirm=False, min_chars=LOW_CONFIDENCE_REASON_CHARS, needs_tick=False)


def challenge_block(question: ResultQuestion, view: PaperResultView) -> RefusalCode | None:
    """Why this question cannot be challenged now, or ``None`` when it can.

    The order is the order a student would want to hear it in. The write path
    (:meth:`PaperResultService.send_challenge`) checks the same function under a
    row lock, so the screen and the server never disagree.
    """
    if question.challenge is not None:
        return "already_sent"
    if question.lost <= 0:
        return "no_loss"
    if question.pending_teacher:
        return "pending_teacher"
    if view.challenges_used >= view.challenge_limit:
        return "limit"
    if view.reviewer is None:
        return "no_reviewer"
    return None


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise PaperResultNotFoundError from None


def _viewer(role: str) -> Viewer:
    if role == "student":
        return "student"
    if role == "parent":
        return "parent"
    raise PaperResultNotFoundError


def _visible_attempt(
    session: Session,
    caller: uuid.UUID,
    viewer: Viewer,
    attempt_id: uuid.UUID,
    *,
    lock: bool = False,
) -> Attempt:
    """The attempt, if this caller may see it. The one visibility rule."""
    stmt = select(Attempt).where(Attempt.id == attempt_id)
    if lock:
        stmt = stmt.with_for_update()
    attempt = session.scalars(stmt).first()
    if attempt is None or attempt.deleted_at is not None:
        raise PaperResultNotFoundError
    if viewer == "student" and attempt.user_id == caller:
        return attempt
    if viewer == "parent":
        linked = session.scalar(
            select(ParentChildLink.parent_id).where(
                ParentChildLink.parent_id == caller, ParentChildLink.child_id == attempt.user_id
            )
        )
        if linked is not None:
            return attempt
    raise PaperResultNotFoundError


def _reviewer(session: Session, student_id: uuid.UUID, subject_code: str | None) -> Reviewer | None:
    """The teacher of the student's class for this subject, else of their first class by name."""
    row = session.execute(
        select(SchoolClass.teacher_id, SchoolClass.name, User.display_name, User.email)
        .join(ClassEnrollment, ClassEnrollment.class_id == SchoolClass.id)
        .join(User, User.id == SchoolClass.teacher_id)
        .where(ClassEnrollment.student_id == student_id)
        .order_by((SchoolClass.subject_code == subject_code).desc().nulls_last(), SchoolClass.name)
        .limit(1)
    ).first()
    if row is None:
        return None
    teacher_id, class_name, display_name, email = row
    return Reviewer(
        teacher_id=teacher_id, teacher_name=display_name or email, class_name=class_name
    )


def _open_marker_reviews(session: Session, question_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not question_ids:
        return set()
    rows = session.execute(
        select(ReviewQueueItem.question_result_id).where(
            ReviewQueueItem.question_result_id.in_(question_ids),
            ReviewQueueItem.status == ReviewStatus.open,
            ReviewQueueItem.reason != ReviewReason.student_challenge,
        )
    ).scalars()
    return {qr_id for qr_id in rows if qr_id is not None}


def _challenge_state(
    challenge: MarkChallenge, item_status: ReviewStatus | None, qr: QuestionResult
) -> ChallengeState:
    if item_status == ReviewStatus.open:
        return "open"
    if qr.teacher_awarded_marks is not None and qr.teacher_awarded_marks != qr.awarded_marks:
        return "changed"
    return "kept"


class PaperResultService:
    """The S1 result read, its crop source and its challenge write."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    def get_result(
        self, caller_id: uuid.UUID | str, caller_role: str, attempt_id: uuid.UUID | str
    ) -> PaperResultView:
        """The result view of one attempt for a student owner or a linked parent."""
        viewer = _viewer(caller_role)
        caller, attempt_uuid = _as_uuid(caller_id), _as_uuid(attempt_id)
        with self._sessionmaker() as session:
            attempt = _visible_attempt(session, caller, viewer, attempt_uuid)
            return self._build_view(session, attempt, viewer)

    def send_challenge(
        self,
        student_id: uuid.UUID | str,
        attempt_id: uuid.UUID | str,
        question_result_id: uuid.UUID | str,
        *,
        reason: str,
        compared_with_scheme: bool,
    ) -> PaperResultView:
        """Record one challenge and open its queue row for the student's teacher.

        The attempt row is locked ``FOR UPDATE`` first, so two sends on one paper
        cannot both pass the limit or both pass the one-per-question check.
        """
        student = _as_uuid(student_id)
        attempt_uuid, qr_uuid = _as_uuid(attempt_id), _as_uuid(question_result_id)
        text = reason.strip()
        with self._sessionmaker.begin() as session:
            attempt = _visible_attempt(session, student, "student", attempt_uuid, lock=True)
            qr = session.get(QuestionResult, qr_uuid)
            if qr is None or qr.attempt_id != attempt.id:
                raise PaperResultNotFoundError
            view = self._build_view(session, attempt, "student")
            question = next(q for q in view.questions if q.question_result_id == qr.id)
            code = challenge_block(question, view)
            if code is not None:
                raise ChallengeRefusedError(code)
            rule = challenge_rule(qr.confidence_score)
            if len(text) < rule.min_chars:
                raise ChallengeInvalidError(f"Write at least {rule.min_chars} characters.")
            if len(text) > REASON_MAX_CHARS:
                raise ChallengeInvalidError(f"Keep it under {REASON_MAX_CHARS} characters.")
            if rule.needs_tick and not compared_with_scheme:
                raise ChallengeInvalidError(
                    "Tick that you compared your answer with the mark scheme."
                )
            if view.reviewer is None:  # unreachable: challenge_block refused no_reviewer
                raise ChallengeRefusedError("no_reviewer")
            item = ReviewQueueItem(
                attempt_id=attempt.id,
                question_result_id=qr.id,
                reason=ReviewReason.student_challenge,
                assigned_teacher_id=view.reviewer.teacher_id,
            )
            session.add(item)
            session.flush()
            session.add(
                MarkChallenge(
                    attempt_id=attempt.id,
                    question_result_id=qr.id,
                    student_id=student,
                    review_queue_id=item.id,
                    reason=text,
                    confidence_at_send=qr.confidence_score,
                    compared_with_scheme=compared_with_scheme,
                )
            )
        return self.get_result(student, "student", attempt_uuid)

    def get_crop_source(
        self,
        caller_id: uuid.UUID | str,
        caller_role: str,
        attempt_id: uuid.UUID | str,
        question_result_id: uuid.UUID | str,
    ) -> tuple[str, SourceBox]:
        """The stored object path and box for one answer's crop.

        Every absence (no such question on this attempt, no upload, no box, no
        upload row) is :class:`PaperResultNotFoundError`, like a visibility failure.
        """
        viewer = _viewer(caller_role)
        caller = _as_uuid(caller_id)
        attempt_uuid, qr_uuid = _as_uuid(attempt_id), _as_uuid(question_result_id)
        with self._sessionmaker() as session:
            attempt = _visible_attempt(session, caller, viewer, attempt_uuid)
            qr = session.get(QuestionResult, qr_uuid)
            if qr is None or qr.attempt_id != attempt.id or attempt.upload_id is None:
                raise PaperResultNotFoundError
            coords = [
                qr.source_box_ymin,
                qr.source_box_xmin,
                qr.source_box_ymax,
                qr.source_box_xmax,
            ]
            page = qr.source_box_page
            if page is None or any(c is None for c in coords):
                raise PaperResultNotFoundError
            upload = session.get(Upload, attempt.upload_id)
            if upload is None:
                raise PaperResultNotFoundError
            storage_path = upload.storage_path
        try:
            box = SourceBox(page=page, box=[int(c) for c in coords if c is not None])
        except ValidationError as exc:
            raise PaperResultValidationError("Stored crop region is not usable") from exc
        return storage_path, box

    def _build_view(self, session: Session, attempt: Attempt, viewer: Viewer) -> PaperResultView:
        results = sorted(
            session.scalars(
                select(QuestionResult).where(QuestionResult.attempt_id == attempt.id)
            ).all(),
            key=lambda qr: question_sort_key(qr.question_id),
        )
        ids = [qr.id for qr in results]
        points: dict[uuid.UUID, list[QuestionResultPoint]] = {}
        if ids:
            for point in session.scalars(
                select(QuestionResultPoint)
                .where(QuestionResultPoint.question_result_id.in_(ids))
                .order_by(QuestionResultPoint.ordinal)
            ).all():
                points.setdefault(point.question_result_id, []).append(point)
        pending = _open_marker_reviews(session, ids)
        challenges = {
            c.question_result_id: c
            for c in session.scalars(
                select(MarkChallenge).where(MarkChallenge.attempt_id == attempt.id)
            ).all()
        }
        item_ids = [c.review_queue_id for c in challenges.values() if c.review_queue_id is not None]
        statuses: dict[uuid.UUID, ReviewStatus] = (
            dict(
                session.execute(
                    select(ReviewQueueItem.id, ReviewQueueItem.status).where(
                        ReviewQueueItem.id.in_(item_ids)
                    )
                )
                .tuples()
                .all()
            )
            if item_ids
            else {}
        )
        withheld = self_review_withheld_ids(session, attempt.id) if viewer == "student" else set()

        questions: list[ResultQuestion] = []
        for qr in results:
            effective = qr.effective_marks
            lost = max(qr.maximum_marks - effective, 0)
            qr_points = points.get(qr.id, [])
            scheme_text = (
                "; ".join(p.point_text for p in qr_points)
                if qr_points and lost > 0 and qr.confidence_score < LOW_CONFIDENCE
                else None
            )
            challenge = challenges.get(qr.id)
            questions.append(
                ResultQuestion(
                    question_result_id=qr.id,
                    question_id=qr.question_id,
                    topic=qr.topic,
                    awarded=effective,
                    not_counted=qr.not_counted,
                    maximum=qr.maximum_marks,
                    confidence=qr.confidence_score,
                    feedback=qr.feedback,
                    scheme_text=scheme_text,
                    has_crop=qr.source_box_page is not None and attempt.upload_id is not None,
                    marker_scored=qr.marker_source in _SCORED_SOURCES,
                    pending_teacher=qr.id in pending,
                    self_reviewable=viewer == "student"
                    and bool(qr_points)
                    and points_are_settleable(
                        _PointFlags(
                            is_alternative=p.is_alternative,
                            is_optional=p.is_optional,
                            group_key=p.group_key,
                            group_max_marks=p.group_max_marks,
                        )
                        for p in qr_points
                    )
                    and qr.id not in withheld,
                    challenge=None
                    if challenge is None
                    else ChallengeView(
                        state=_challenge_state(
                            challenge,
                            statuses.get(challenge.review_queue_id)
                            if challenge.review_queue_id is not None
                            else None,
                            qr,
                        ),
                        sent_at=challenge.created_at,
                    ),
                )
            )

        same_subject = (
            Attempt.user_id == attempt.user_id,
            Attempt.id != attempt.id,
            Attempt.deleted_at.is_(None),
            Attempt.origin == AttemptOrigin.past_paper,
            Attempt.subject_code.is_not_distinct_from(attempt.subject_code),
            Attempt.recorded_at < attempt.recorded_at,
        )
        earlier = (
            session.scalar(select(func.count()).select_from(Attempt).where(*same_subject)) or 0
        )
        previous = session.execute(
            select(Attempt.awarded_marks, Attempt.maximum_marks)
            .where(*same_subject, Attempt.paper_number.is_not_distinct_from(attempt.paper_number))
            .order_by(Attempt.recorded_at.desc())
            .limit(1)
        ).first()
        return PaperResultView(
            attempt_id=attempt.id,
            viewer=viewer,
            subject_code=attempt.subject_code,
            paper_number=attempt.paper_number,
            paper_variant=attempt.paper_variant,
            session_month=attempt.session_month,
            session_year=attempt.session_year,
            awarded=attempt.awarded_marks,
            maximum=attempt.maximum_marks,
            percentage=attempt.percentage,
            grade=attempt.grade,
            boundary_source=attempt.boundary_source,
            recorded_at=attempt.recorded_at,
            previous_awarded=previous[0]
            if previous is not None and previous[1] == attempt.maximum_marks
            else None,
            is_first_paper=earlier == 0,
            questions=questions,
            challenges_used=len(challenges),
            reviewer=_reviewer(session, attempt.user_id, attempt.subject_code)
            if viewer == "student"
            else None,
        )
