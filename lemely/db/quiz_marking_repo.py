"""Quiz marking service: adapt, mark, and persist a submitted quiz (P3.5 chunk F1).

``docs/quiz-model.md`` §4.2 — "one marking road, not two". A quiz question is
adapted into a core :class:`~lemely.core.loose_schemas.Question`
(:func:`quiz_question_to_scheme_question`), assembled into an in-memory
:class:`~lemely.core.loose_schemas.MarkScheme`, and run through the
**existing** :func:`~lemely.io.correction_ai.correct_paper` — the identical
hybrid deterministic-MCQ / ``AICorrector`` engine a past paper uses, with the
same confidence escalation and :data:`~lemely.core.schemas.REVIEW_CONFIDENCE_THRESHOLD`
gate. No new marking engine, no new prompt. The result is persisted through
:meth:`~lemely.db.attempt_repo.AttemptRepository.persist_quiz_correction` —
the same writer a past paper uses (``docs/quiz-model.md`` §4.4) — so a
low-confidence quiz answer lands in the exact same review queue P3.4 built.

Mirrors :mod:`lemely.db.quiz_taking_repo`'s shape: an injected ``sessionmaker``,
an injected zero-arg clock, module-level error classes, frozen dataclass row
DTOs. Unlike that module, this one legitimately talks to Gemini (via
``correct_paper``/``apply_integrity_checks``) — that I/O is deliberately kept
out of :mod:`lemely.db.quiz_taking_repo` (the module docstring there is
explicit: quiz *taking* is I/O-free of Gemini) and out of any DB transaction:
every DB read needed to build the marking call happens in one short session,
which is closed *before* ``correct_paper`` runs, and the persist/status-update
writes happen in fresh, short transactions afterwards. Holding a transaction
open across a multi-question Gemini round trip would hold row locks for the
duration of that round trip, which is exactly the cost ``docs/quiz-model.md``
§4.2 says background marking exists to avoid at the HTTP layer — the same
discipline applies one layer down, inside this service.

**Integrity checks — applied, deliberately** (the brief calls this out as a
decision to make explicitly). ``apply_integrity_checks`` runs here exactly as
it does for a past paper in ``lemely.web.services.grading.grade_paper``. F4
removed the Gemini-backed AI-generated-answer detector this docstring used to
describe running here too — no measured false-positive rate, and JCQ
guidance says such a detector must never be sole evidence — so the only
check left is plagiarism: comparing ``student_answer`` against
``expected_answer``, which (as for past papers) only
:func:`_build_mcq_corrected` ever sets, so in practice it is a no-op for the
open-ended questions a quiz mostly carries — the same pre-existing shape as
the past-paper path, not a quiz-specific gap this chunk introduces. Applying
the check is also free: plagiarism is pure ``difflib``, no Gemini call. This
decision only changes which flags *can* arrive set on a question result —
the review-queue fan-out itself
(:meth:`~lemely.db.attempt_repo.AttemptRepository._persist`) is unchanged
either way (``docs/quiz-model.md`` §4.5).

**Idempotent.** Marking an already-``marked`` submission is a no-op (returns
the existing result without re-marking or re-persisting). Marking a
submission that is not ``submitted`` is a validation error — see
:meth:`QuizMarkingService.mark_submission`.

**On marking failure**, ``quiz_submissions.marking_error`` is set and
``status`` is left at ``submitted`` (the column exists for exactly this,
``lemely.db.models.quizzes.QuizSubmission``'s docstring). This applies only to
failures in the "do the actual marking" phase (building the in-memory mark
scheme, ``correct_paper``, ``apply_integrity_checks``, persisting) — a bad
``submission_id`` or a submission in the wrong state is a genuine caller
error and still raises, exactly like every other repository in this codebase.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

import sqlalchemy as sa
import structlog
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from lemely.core.analytics import summarize_weaknesses
from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    MCQAnswer,
    PaperType,
    Question,
    QuestionType,
    SchemeFormat,
)
from lemely.core.loose_schemas import SessionMonth as LooseSessionMonth
from lemely.core.schemas import (
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    ExtractedAnswer,
    ExtractedAnswers,
)
from lemely.db.attempt_repo import fill_correction_topics
from lemely.db.models.admin_audit import AdminAuditLog
from lemely.db.models.enums import QuizKind, QuizQuestionStatus, QuizSubmissionStatus
from lemely.db.models.practice_runs import PracticeCheckStatus, PracticeQuestionState
from lemely.db.models.quizzes import Quiz, QuizAnswer, QuizAssignment, QuizQuestion, QuizSubmission
from lemely.db.models.users import User
from lemely.io.correction_ai import correct_paper
from lemely.io.gemini import paid_call_guard
from lemely.io.integrity import apply_integrity_checks
from lemely.runtime.config import IntegritySettings, MarkingOptions
from lemely.runtime.errors import PaidCallGuardError, RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.attempt_repo import AttemptRepository
    from lemely.io.gemini import GeminiClient

log = structlog.get_logger(__name__)


#: A claim older than this belongs to a dead run: the worker's request deadline is 30 minutes.
CLAIM_EXPIRES_AFTER = timedelta(minutes=45)
#: How long a submission may sit unclaimed before its marking job counts as lost.
UNCLAIMED_GRACE = timedelta(minutes=10)
#: Automatic recovery ends this long after submit. With :data:`CLAIM_EXPIRES_AFTER` it bounds the
#: spend: at most three paid runs per job (the first, and takeovers after 45 and 90 minutes).
RECOVERY_WINDOW = timedelta(hours=2)

#: ``marking_error`` texts (teachers read them): a job past :data:`RECOVERY_WINDOW`, and a run the
#: database interrupted. Generic on purpose: a driver error carries SQL, parameters and host names.
MARKING_ABANDONED = "Marking did not finish in time. No marks were saved."
MARKING_INTERRUPTED = "A temporary server problem interrupted marking. No marks were saved."

#: Plain words for the admin console's attention list (never the stored error, which may carry
#: driver or model text): a run that stopped with any other error, and one that died silently.
MARKING_FAILED = "Marking stopped with an error. No marks were saved."
MARKING_STALLED = "Marking did not finish. No marks were saved."
MARKING_NEVER_STARTED = "Marking never started."

#: ``admin_audit_log`` keys of a person's retry (``scripts/retry_quiz_marking.py`` writes none).
UNNAMED_STUDENT = "Unnamed student"
RETRY_AUDIT_ACTION = "quiz_marking.retry"
RETRY_AUDIT_TARGET = "quiz_submission"
_RETRY_AUDIT_REASON = "Retry marking requested from the admin console."

#: What :meth:`QuizMarkingService.request_retry` decided.
RetryOutcome = Literal["queued", "already_marked", "still_running", "not_submitted"]


def _claim_expiry() -> sa.ColumnElement[datetime]:
    """The database time before which a claim is expired."""
    return sa.func.now() - sa.literal(CLAIM_EXPIRES_AFTER, sa.Interval())


def _recovery_cutoff() -> sa.ColumnElement[datetime]:
    """The database time before which a submission is too old to recover automatically."""
    return sa.func.now() - sa.literal(RECOVERY_WINDOW, sa.Interval())


def _utcnow() -> datetime:
    """Default clock: aware UTC now. Production wiring only — tests inject their own."""
    return datetime.now(UTC)


class MarkingHold(Protocol):
    """The usage hold one marking job runs under (``lemely.web.usage.MeteredJob``).

    Closed only in a transaction fenced on the run's claim, so a run that lost its claim never
    touches the hold its successor runs under.
    """

    def settle_in(self, session: Session) -> None:
        """Charge the run's cost in ``session``, the transaction that saves the marks."""

    def release_in(self, session: Session) -> None:
        """Free the hold in ``session``, the transaction that records the failure."""


class QuizMarkingError(Exception):
    """Base class for quiz marking failures."""


class QuizMarkingNotFoundError(QuizMarkingError):
    """No submission exists for the supplied id (→ 404)."""


class MarkingClaimLostError(QuizMarkingError, RunStopError):
    """This run no longer holds the submission's marking claim: a newer delivery took it over."""


class QuizMarkingValidationError(QuizMarkingError):
    """The submission is not in a markable state (→ 422)."""


@dataclass(frozen=True, slots=True)
class MarkSubmissionResult:
    """Outcome of one :meth:`QuizMarkingService.mark_submission` call.

    Deliberately carries nothing from the mark scheme or the student's
    answers — no ``modelAnswer``/``markSchemePoints``/``mcqAnswer``, no
    per-question breakdown — the same structural exclusion
    ``lemely.db.quiz_taking_repo.QuizTakeQuestionRow`` uses (D3.8): F1 adds
    no student-facing read of the marking result at all, so there is nothing
    here for such a field to leak into.
    """

    submission_id: uuid.UUID
    status: QuizSubmissionStatus
    attempt_id: uuid.UUID | None
    marking_error: str | None
    #: The run was superseded: its claim was taken over, so it stopped and wrote nothing.
    claim_lost: bool = False


@dataclass(frozen=True)
class RetryRequest:
    """A retry's outcome, and the claim it holds when ``outcome == "queued"``.

    ``previous_claim``/``previous_error``/``previous_retry`` are the row as the retry found it,
    so an unconfirmed retry can be undone (:meth:`QuizMarkingService.release_retry`).
    """

    outcome: RetryOutcome
    claim: datetime | None
    previous_claim: datetime | None = None
    previous_error: str | None = None
    previous_retry: uuid.UUID | None = None


@dataclass(frozen=True)
class AttentionRow:
    """One submitted quiz on the admin console's "needs attention" list."""

    submission_id: uuid.UUID
    student_name: str
    quiz_title: str
    submitted_at: datetime | None
    last_attempt_at: datetime | None
    problem: str
    state: Literal["needs_retry", "marking"]


class QuizMarkingService:
    """Mark a submitted quiz and persist it as an ordinary quiz-origin ``Attempt``.

    Constructed with a ``sessionmaker``, the :class:`~lemely.db.attempt_repo.AttemptRepository`
    singleton every other marking path persists through (so a quiz mark and a
    past-paper mark share the exact same writer), a
    :class:`~lemely.io.gemini.GeminiClient`, and an injectable clock. Never
    called directly by the router that triggers it — see
    ``lemely.web.routers.quiz``'s background-thread wiring, which keeps a
    multi-question Gemini round trip out of the request/response cycle
    (``docs/quiz-model.md`` §4.2).
    """

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        attempt_repo: AttemptRepository,
        gemini_client: GeminiClient,
        *,
        integrity_settings: IntegritySettings | None = None,
        marking_options: MarkingOptions | None = None,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        """Wire the service to its collaborators and clock.

        ``integrity_settings`` defaults to a fresh
        :class:`~lemely.runtime.config.IntegritySettings` (plagiarism on,
        AI-detection off) when omitted. ``marking_options`` defaults to every
        :class:`~lemely.runtime.config.MarkingOptions` flag off when omitted.
        """
        self._sessionmaker = sessionmaker
        self._attempt_repo = attempt_repo
        self._gemini_client = gemini_client
        self._integrity_settings = integrity_settings
        self._marking_options = marking_options or MarkingOptions()
        self._now = now

    def record_marking_failure(
        self,
        submission_id: uuid.UUID | str,
        error_text: str,
        *,
        claim: datetime | None = None,
        hold: MarkingHold | None = None,
    ) -> bool:
        """Record a pre-model failure without writing over a newer worker's claim.

        ``hold`` is released in the same transaction, only when the failure was recorded.
        """
        guards = (QuizSubmission.marking_claimed_at.is_(None),) if claim is None else _fence(claim)
        stmt = (
            sa.update(QuizSubmission)
            .where(
                QuizSubmission.id == _as_uuid(submission_id),
                QuizSubmission.status == QuizSubmissionStatus.submitted,
                *guards,
            )
            .values(marking_error=error_text)
            .execution_options(synchronize_session=False)
        )
        with self._sessionmaker.begin() as session:
            recorded = bool(_rowcount(session.execute(stmt)))
            if recorded and hold is not None:
                hold.release_in(session)
            return recorded

    def acquire_marking_claim(
        self, submission_id: uuid.UUID | str, *, restart: bool = False
    ) -> datetime | None:
        """Claim the one marking run this submission gets; its fencing token, or ``None``.

        One conditional UPDATE (compare-and-set), before any paid call. Cloud Tasks delivers
        at least once, and a second delivery (or a second submit racing the first) finds the
        claim taken and gets ``None``. A claim older than :data:`CLAIM_EXPIRES_AFTER` counts as
        lapsed (the request deadline is 30 minutes), so a newer delivery can take it; the same
        conditional UPDATE lets exactly one taker win. Only a run that died is taken over: never
        one that recorded a ``marking_error`` (an unclaimed job abandoned by
        :meth:`expire_abandoned` included), and never past :data:`RECOVERY_WINDOW`.

        ``restart`` is a person asking again: any age, and a recorded error is cleared. It still
        never takes over a live run, and automatic recovery does not resume past the window.

        The token is the ``marking_claimed_at`` value this UPDATE stored. A run that was slow
        rather than dead may still be going when its claim is taken, which is why the token is
        passed to :meth:`mark_submission`: that run checks it before every paid call and fences
        its writes on it, so it stops and its result is discarded.
        """
        with self._sessionmaker.begin() as session:
            return session.execute(
                _claim_stmt(_as_uuid(submission_id), restart=restart)
            ).scalar_one_or_none()

    def request_retry(self, submission_id: uuid.UUID | str, *, admin_id: uuid.UUID) -> RetryRequest:
        """A platform admin's "Retry marking": the restart claim and its audit row, together.

        The claim is :meth:`acquire_marking_claim` with ``restart`` (the same compare-and-set, so
        a live run is never taken over), run in one transaction with the ``admin_audit_log``
        insert: a retry is never claimed unaudited, and the claim records that audit row's id as
        its owner (``marking_retry_audit_id``, :func:`_retry_owned`). The row is locked first so
        a refusal names the state the claim actually saw. Refusals are audited too. An unknown
        id raises :class:`QuizMarkingNotFoundError` and writes nothing. Nothing is marked here:
        the caller queues the run with the returned claim (see :meth:`hand_off_claim`).
        """
        sid = _as_uuid(submission_id)
        with self._sessionmaker.begin() as session:
            row = session.execute(
                select(
                    QuizSubmission.status,
                    QuizSubmission.marking_error,
                    QuizSubmission.marking_claimed_at,
                    QuizSubmission.marking_retry_audit_id,
                )
                .where(QuizSubmission.id == sid)
                .with_for_update()
            ).one_or_none()
            if row is None:
                raise QuizMarkingNotFoundError(f"Quiz submission {sid} not found")
            audit_id = uuid.uuid4()
            claim = session.execute(
                _claim_stmt(sid, restart=True, retry=audit_id)
            ).scalar_one_or_none()
            outcome: RetryOutcome
            if claim is not None:
                outcome = "queued"
            elif row.status == QuizSubmissionStatus.marked:
                outcome = "already_marked"
            elif row.status != QuizSubmissionStatus.submitted:
                outcome = "not_submitted"
            else:
                outcome = "still_running"
            _write_retry_audit(
                session,
                sid,
                admin_id,
                entry_id=audit_id,
                before={
                    "status": row.status.value,
                    # Plain words only: the stored error can hold driver or host detail.
                    "markingProblem": (
                        _plain_problem(row.marking_error, row.marking_claimed_at)
                        if row.marking_error is not None
                        else None
                    ),
                    "markingClaimedAt": _iso(row.marking_claimed_at),
                },
                after=(
                    {"outcome": "queued"}
                    if claim is not None
                    else {"outcome": "refused", "reason": outcome}
                ),
            )
        return RetryRequest(
            outcome=outcome,
            claim=claim,
            previous_claim=row.marking_claimed_at,
            previous_error=row.marking_error,
            previous_retry=row.marking_retry_audit_id,
        )

    def release_retry(
        self, submission_id: uuid.UUID | str, retry: RetryRequest, *, admin_id: uuid.UUID
    ) -> bool:
        """Undo a retry whose queueing was not confirmed; ``True`` if its claim was ended.

        The queue may have created the task before failing to answer, so the claim cannot be
        left for that task to run on later. Putting the row back as :meth:`request_retry` found
        it (claim, error and owning retry), fenced on the retry's claim, cancels only this retry:
        the late delivery's hand-off is fenced on a claim that no longer exists, so it runs
        nothing, and the row is again what it was before, including whether ordinary recovery
        may take it (an earlier retry's claim put back is that retry's again, see
        :func:`_retry_owned`). ``False`` means the run already took the claim and is marking; it
        is left alone and audited as unconfirmed.
        """
        sid = _as_uuid(submission_id)
        if retry.claim is None:
            raise ValueError("Only a queued retry holds a claim to release")
        with self._sessionmaker.begin() as session:
            released = _rowcount(
                session.execute(
                    sa.update(QuizSubmission)
                    .where(QuizSubmission.id == sid, *_fence(retry.claim))
                    .values(
                        marking_claimed_at=retry.previous_claim,
                        marking_error=retry.previous_error,
                        marking_retry_audit_id=retry.previous_retry,
                    )
                    .execution_options(synchronize_session=False)
                )
            )
            _write_retry_audit(
                session,
                sid,
                admin_id,
                before=None,
                after={"outcome": "not_queued" if released else "unconfirmed"},
            )
        return bool(released)

    def hand_off_claim(self, submission_id: uuid.UUID | str, claim: datetime) -> datetime | None:
        """Take over the claim a retry queued with; the run's own token, or ``None``.

        A queued retry already holds the claim (:meth:`request_retry`), so its delivery cannot
        acquire one. Instead it swaps the queued token for a fresh one in one compare-and-set:
        exactly one delivery wins (Cloud Tasks may deliver twice), and a token another retry
        has since replaced wins nothing. The fresh stamp also restarts the expiry clock, and
        ``marking_retry_audit_id`` is kept: the run is still that retry's one paid run.

        A recorded ``marking_error`` means the claim is dead, the same rule a restart uses to
        take a row over: whoever recorded it (the abandon sweep, say) has already told a person
        to retry, so this queued run must not also spend a paid run.
        """
        stmt = (
            sa.update(QuizSubmission)
            .where(
                QuizSubmission.id == _as_uuid(submission_id),
                *_fence(claim),
                QuizSubmission.marking_error.is_(None),
            )
            .values(marking_claimed_at=sa.func.now())
            .returning(QuizSubmission.marking_claimed_at)
            .execution_options(synchronize_session=False)
        )
        with self._sessionmaker.begin() as session:
            return session.execute(stmt).scalar_one_or_none()

    def submissions_needing_attention(self, limit: int = 100) -> list[AttentionRow]:
        """Submitted quizzes a person may need to retry, oldest submit first.

        ``needs_retry``: a run recorded an error, its claim is older than
        :data:`CLAIM_EXPIRES_AFTER`, or it was never claimed :data:`UNCLAIMED_GRACE` after
        submit. ``marking``: a live claim an admin retry holds (:func:`_retry_owned`), shown until
        that claim lapses or the run finishes, however long ago the retry was queued (the
        hand-off restarts the claim's clock). A live run nobody retried is not listed: it is
        ordinary marking.
        """
        lapsed = QuizSubmission.marking_claimed_at < _claim_expiry()
        lost = sa.and_(
            QuizSubmission.marking_claimed_at.is_(None),
            QuizSubmission.submitted_at
            < sa.func.now() - sa.literal(UNCLAIMED_GRACE, sa.Interval()),
        )
        needs_retry = sa.or_(QuizSubmission.marking_error.is_not(None), lapsed, lost)
        stmt = (
            select(
                QuizSubmission.id,
                QuizSubmission.submitted_at,
                QuizSubmission.marking_claimed_at,
                QuizSubmission.marking_error,
                User.display_name,
                Quiz.title,
                needs_retry.label("needs_retry"),
            )
            .join(User, User.id == QuizSubmission.student_id)
            .join(QuizAssignment, QuizAssignment.id == QuizSubmission.assignment_id)
            .join(Quiz, Quiz.id == QuizAssignment.quiz_id)
            .where(
                QuizSubmission.status == QuizSubmissionStatus.submitted,
                sa.or_(needs_retry, _retry_owned()),
            )
            .order_by(QuizSubmission.submitted_at, QuizSubmission.id)
            .limit(limit)
        )
        with self._sessionmaker() as session:
            return [
                AttentionRow(
                    submission_id=row.id,
                    student_name=row.display_name or UNNAMED_STUDENT,
                    quiz_title=row.title,
                    submitted_at=row.submitted_at,
                    last_attempt_at=row.marking_claimed_at,
                    problem=_plain_problem(row.marking_error, row.marking_claimed_at),
                    state="needs_retry" if row.needs_retry else "marking",
                )
                for row in session.execute(stmt)
            ]

    def claim_marking(self, submission_id: uuid.UUID | str) -> bool:
        """:meth:`acquire_marking_claim`, answering only whether this caller won the claim."""
        return self.acquire_marking_claim(submission_id) is not None

    def holds_claim(self, submission_id: uuid.UUID | str, claim: datetime) -> bool:
        """Whether ``claim`` is still the submission's live marking claim (and it is unmarked)."""
        stmt = select(QuizSubmission.id).where(
            QuizSubmission.id == _as_uuid(submission_id),
            QuizSubmission.status == QuizSubmissionStatus.submitted,
            QuizSubmission.marking_claimed_at == claim,
        )
        with self._sessionmaker() as session:
            return session.scalar(stmt) is not None

    def _require_claim(self, submission_id: uuid.UUID, claim: datetime) -> None:
        """Raise :class:`MarkingClaimLostError` unless this run still holds ``claim``."""
        if not self.holds_claim(submission_id, claim):
            raise MarkingClaimLostError(f"Marking claim on {submission_id} was taken over")

    def stuck_submission_ids(self, limit: int = 50) -> list[str]:
        """Submitted quizzes whose marking job is lost, oldest first (ids as strings).

        Never claimed ten minutes after submit (the enqueue failed or the task was dropped), or
        claimed longer ago than :data:`CLAIM_EXPIRES_AFTER` (the run died). A marked or
        in-progress submission is never listed, nor one whose run recorded a ``marking_error``,
        nor one older than :data:`RECOVERY_WINDOW` (:meth:`expire_abandoned` ends those), nor a
        lapsed claim an admin retry holds (:func:`_retry_owned`: a person confirmed one paid run,
        and only a person starts another).
        """
        stmt = (
            select(QuizSubmission.id)
            .where(
                QuizSubmission.status == QuizSubmissionStatus.submitted,
                QuizSubmission.marking_error.is_(None),
                QuizSubmission.submitted_at >= _recovery_cutoff(),
                sa.or_(
                    sa.and_(
                        QuizSubmission.marking_claimed_at.is_(None),
                        QuizSubmission.submitted_at
                        < sa.func.now() - sa.literal(UNCLAIMED_GRACE, sa.Interval()),
                    ),
                    sa.and_(QuizSubmission.marking_claimed_at < _claim_expiry(), ~_retry_owned()),
                ),
            )
            .order_by(QuizSubmission.submitted_at)
            .limit(limit)
        )
        with self._sessionmaker() as session:
            return [str(row) for row in session.scalars(stmt)]

    def expire_abandoned(self) -> int:
        """Record :data:`MARKING_ABANDONED` on jobs past :data:`RECOVERY_WINDOW`; how many.

        Submitted, with no error recorded, and no live claim. Nothing re-marks them by itself
        after this: a person restarts one with ``acquire_marking_claim(restart=True)``
        (``scripts/retry_quiz_marking.py``).
        """
        stmt = (
            sa.update(QuizSubmission)
            .where(
                QuizSubmission.status == QuizSubmissionStatus.submitted,
                QuizSubmission.marking_error.is_(None),
                QuizSubmission.submitted_at < _recovery_cutoff(),
                sa.or_(
                    QuizSubmission.marking_claimed_at.is_(None),
                    QuizSubmission.marking_claimed_at < _claim_expiry(),
                ),
            )
            .values(marking_error=MARKING_ABANDONED)
            .execution_options(synchronize_session=False)
        )
        with self._sessionmaker.begin() as session:
            return _rowcount(session.execute(stmt))

    def record_interrupted(
        self, submission_id: uuid.UUID | str, claim: datetime, *, hold: MarkingHold | None = None
    ) -> None:
        """Record that the run under ``claim`` was interrupted, if it still holds that claim.

        For a run nothing will re-queue (inline marking): without it the student's quiz would
        wait for ever with no reason shown. ``hold`` is released with it, only then.
        """
        with self._sessionmaker.begin() as session:
            recorded = session.execute(
                sa.update(QuizSubmission)
                .where(QuizSubmission.id == _as_uuid(submission_id), *_fence(claim))
                .values(marking_error=MARKING_INTERRUPTED)
                .execution_options(synchronize_session=False)
            )
            if _rowcount(recorded) == 1 and hold is not None:
                hold.release_in(session)

    def mark_submission(
        self,
        submission_id: uuid.UUID | str,
        *,
        claim: datetime | None = None,
        hold: MarkingHold | None = None,
    ) -> MarkSubmissionResult:
        """Mark one submitted quiz submission, persist it, and advance its status.

        Sequence (``docs/quiz-model.md`` §4.2): load the frozen ``included``
        ``quiz_questions`` and this submission's ``quiz_answers``; adapt each
        question with :func:`quiz_question_to_scheme_question`; run the
        assembled :class:`~lemely.core.loose_schemas.MarkScheme` through
        ``correct_paper`` + ``apply_integrity_checks`` (module docstring); no
        grade prediction; persist via
        :meth:`~lemely.db.attempt_repo.AttemptRepository.persist_quiz_correction`;
        set ``attempt_id``/``status=marked``/``marked_at``.

        Idempotent: a submission already ``marked`` is returned unchanged, no
        re-marking or re-persisting.

        ``claim`` is the fencing token from :meth:`acquire_marking_claim`. With it, the run
        checks it still holds the claim at the start and before every paid model call
        (:func:`~lemely.io.gemini.paid_call_guard`), and every write is conditional on it: the
        attempt and the ``marked`` status commit in one transaction only while
        ``marking_claimed_at`` still equals the token, and so does a ``marking_error``. A run
        whose claim was taken over stops, writes nothing, and returns ``claim_lost=True``.
        Without it (scripts, tests) nothing is fenced.

        ``hold`` is the usage hold the run is billed under. It is settled in the transaction
        that saves the marks and released in the one that records a ``marking_error``, both
        fenced on ``claim``: the marks and the charge commit together or not at all, and a run
        whose claim was lost (or that raised) leaves the hold open for the run that owns the
        job next. An already-marked submission leaves it alone.

        Raises:
            PaidCallGuardError: The claim could not be read before a paid call. The run stopped
                and wrote nothing; its claim lapses (or see :meth:`record_interrupted`).
            QuizMarkingNotFoundError: No submission exists with
                ``submission_id`` (404).
            QuizMarkingValidationError: The submission's status is neither
                ``submitted`` nor ``marked`` — i.e. ``not_started`` or
                ``in_progress``, which cannot yet be marked (422).
        """
        submission_uuid = _as_uuid(submission_id)
        if claim is not None and not self.holds_claim(submission_uuid, claim):
            return _claim_lost(submission_uuid)

        with self._sessionmaker() as session:
            submission = session.get(QuizSubmission, submission_uuid)
            if submission is None:
                raise QuizMarkingNotFoundError(f"Unknown submission: {submission_uuid}")
            if submission.status == QuizSubmissionStatus.marked:
                return MarkSubmissionResult(
                    submission_id=submission_uuid,
                    status=submission.status,
                    attempt_id=submission.attempt_id,
                    marking_error=submission.marking_error,
                )
            if submission.status != QuizSubmissionStatus.submitted:
                raise QuizMarkingValidationError(
                    f"Submission {submission_uuid} is {submission.status.value}; only a "
                    "'submitted' submission can be marked"
                )

            assignment = session.get(QuizAssignment, submission.assignment_id)
            if assignment is None:  # pragma: no cover - FK guarantees the row exists
                raise QuizMarkingError(f"Unknown assignment: {submission.assignment_id}")
            quiz = session.get(Quiz, assignment.quiz_id)
            if quiz is None:  # pragma: no cover - FK guarantees the row exists
                raise QuizMarkingError(f"Unknown quiz: {assignment.quiz_id}")

            questions = session.scalars(
                select(QuizQuestion)
                .where(
                    QuizQuestion.quiz_id == quiz.id,
                    QuizQuestion.status == QuizQuestionStatus.included,
                )
                .order_by(QuizQuestion.position)
            ).all()
            answers_by_question = {
                a.quiz_question_id: a
                for a in session.scalars(
                    select(QuizAnswer).where(QuizAnswer.submission_id == submission.id)
                ).all()
            }

            # L3 practice run: answers already checked one at a time are not
            # marked again, and flagged questions go to review. Empty for
            # teacher quizzes and placement tests. Only a genuinely checked
            # row whose checked text equals the submitted answer is reusable;
            # a stale 'checking' or failed row, or a 'checked' row that stores
            # the marker's failure fallback (no marker scored it), falls through
            # to marking.
            practice_states = {}
            if quiz.kind == QuizKind.practice:
                practice_states = {
                    s.quiz_question_id: s
                    for s in session.scalars(
                        select(PracticeQuestionState).where(
                            PracticeQuestionState.submission_id == submission.id
                        )
                    ).all()
                }
            reused = {
                q.question_ref: dict(practice_states[q.id].corrected or {})
                for q in questions
                if q.id in practice_states
                and practice_states[q.id].check_status == PracticeCheckStatus.checked
                and practice_states[q.id].corrected is not None
                and not practice_states[q.id].holds_unscored_result()
                and (practice_states[q.id].checked_answer_text or "")
                == (
                    answers_by_question[q.id].answer_text or ""
                    if q.id in answers_by_question
                    else ""
                )
                and (practice_states[q.id].checked_working_text or "")
                == (
                    answers_by_question[q.id].working_text or ""
                    if q.id in answers_by_question
                    else ""
                )
            }
            flagged_refs = {
                q.question_ref
                for q in questions
                if q.id in practice_states and practice_states[q.id].flagged
            }

            # Everything needed to build the marking call, snapshotted before
            # leaving the session — the Gemini round trip below must not run
            # inside an open DB session/transaction (module docstring).
            subject_code = quiz.subject_code
            student_id = submission.student_id
            scheme_questions = [quiz_question_to_scheme_question(q) for q in questions]
            extracted = ExtractedAnswers(
                paper_id=str(assignment.id),
                source_scan="quiz",
                answers=[
                    ExtractedAnswer(
                        question_id=q.question_ref,
                        answer=(
                            answers_by_question[q.id].answer_text or ""
                            if q.id in answers_by_question
                            else ""
                        ),
                        confidence=1.0,
                        working_out=(
                            answers_by_question[q.id].working_text
                            if q.id in answers_by_question
                            else None
                        ),
                    )
                    for q in questions
                ],
            )

        def advance(session: Session, new_attempt_id: uuid.UUID) -> None:
            # Inside the attempt's own transaction: the attempt commits only with this.
            result = session.execute(
                sa.update(QuizSubmission)
                .where(QuizSubmission.id == submission_uuid, *_fence(claim))
                .values(
                    attempt_id=new_attempt_id,
                    status=QuizSubmissionStatus.marked,
                    marked_at=self._now(),
                    marking_error=None,
                )
                .execution_options(synchronize_session=False)
            )
            if _rowcount(result) == 1:
                if hold is not None:
                    hold.settle_in(session)
                return
            if claim is not None:
                raise MarkingClaimLostError(f"Marking claim on {submission_uuid} was taken over")
            raise QuizMarkingError(f"Unknown submission: {submission_uuid}")  # pragma: no cover

        guard = (
            paid_call_guard(lambda: self._require_claim(submission_uuid, claim))
            if claim is not None
            else contextlib.nullcontext()
        )
        try:
            with guard:
                mark_scheme = _build_mark_scheme(subject_code, scheme_questions)
                if reused or flagged_refs:
                    correction = _correct_with_reuse(
                        subject_code=subject_code,
                        mark_scheme=mark_scheme,
                        scheme_questions=scheme_questions,
                        extracted=extracted,
                        reused=reused,
                        flagged_refs=flagged_refs,
                        gemini_client=self._gemini_client,
                        options=self._marking_options,
                    )
                else:
                    correction = correct_paper(
                        mark_scheme=mark_scheme,
                        extracted_answers=extracted,
                        gemini_client=self._gemini_client,
                        options=self._marking_options,
                        expects_pages=False,  # typed answers: there is no scan to adjudicate from
                    )
                correction = apply_integrity_checks(
                    correction,
                    mark_scheme,
                    gemini_client=self._gemini_client,
                    settings=self._integrity_settings or IntegritySettings(),
                )
            # P4.4: fill CorrectedQuestion.topic before summarize_weaknesses
            # groups on it — see lemely.db.attempt_repo's module docstring for
            # why this must happen here rather than at persist time.
            fill_correction_topics(correction, mark_scheme)
            weaknesses = summarize_weaknesses(correction)
            attempt_id = self._attempt_repo.persist_quiz_correction(
                user_id=str(student_id),
                correction=correction,
                weaknesses=weaknesses,
                recorded_at=self._now().isoformat(),
                before_commit=advance,
            )
        except MarkingClaimLostError:
            log.warning("quiz_marking_superseded", submission_id=str(submission_uuid))
            return _claim_lost(submission_uuid)
        except PaidCallGuardError:
            # The database could not answer, so nothing is written: no marks, and no error that
            # would end the job. The claim lapses and the sweep re-queues the submission.
            log.warning("quiz_marking_guard_failed", submission_id=str(submission_uuid))
            raise
        except Exception as exc:
            log.warning("quiz_marking_failed", submission_id=str(submission_uuid), error=str(exc))
            error_text = MARKING_INTERRUPTED if isinstance(exc, SQLAlchemyError) else str(exc)
            with self._sessionmaker.begin() as session:
                recorded = session.execute(
                    sa.update(QuizSubmission)
                    .where(QuizSubmission.id == submission_uuid, *_fence(claim))
                    .values(marking_error=error_text)
                    .execution_options(synchronize_session=False)
                )
                if hold is not None and (claim is None or _rowcount(recorded) == 1):
                    hold.release_in(session)
            if claim is not None and _rowcount(recorded) != 1:
                log.warning("quiz_marking_superseded", submission_id=str(submission_uuid))
                return _claim_lost(submission_uuid)
            return MarkSubmissionResult(
                submission_id=submission_uuid,
                status=QuizSubmissionStatus.submitted,
                attempt_id=None,
                marking_error=error_text,
            )

        return MarkSubmissionResult(
            submission_id=submission_uuid,
            status=QuizSubmissionStatus.marked,
            attempt_id=attempt_id,
            marking_error=None,
        )


#: Review reason on a question the student flagged during a practice run (L3).
STUDENT_FLAG_REVIEW_REASON = "Flagged by the student during practice"


def _quiz_exam_metadata(mark_scheme: MarkScheme) -> ExamMetadata:
    """The same synthetic ``ExamMetadata`` ``correct_paper`` derives from a quiz scheme."""
    m = mark_scheme.metadata
    return ExamMetadata(
        subject_code=m.subject_code,
        paper_number=m.paper_number,
        paper_variant=m.paper_variant,
        session_month=m.session_month.value,
        session_year=m.session_year,
        source_document=m.source_document,
    )


def _student_flagged(cq: CorrectedQuestion) -> CorrectedQuestion:
    return cq.model_copy(
        update={
            "needs_teacher_review": True,
            "review_reason": cq.review_reason or STUDENT_FLAG_REVIEW_REASON,
        }
    )


def _correct_with_reuse(
    *,
    subject_code: str,
    mark_scheme: MarkScheme,
    scheme_questions: list[Question],
    extracted: ExtractedAnswers,
    reused: Mapping[str, Mapping[str, object]],
    flagged_refs: set[str],
    gemini_client: GeminiClient,
    options: MarkingOptions,
) -> CorrectionResult:
    """Mark only the questions the practice run did not check, then merge in scheme order.

    ``reused`` maps question ref to the stored ``CorrectedQuestion`` JSON.
    Flagged questions are sent to teacher review whatever their marks.
    """
    # A stored check that no longer validates (schema drift, an empty object)
    # is not reusable: that question is marked fresh instead of failing the submit.
    by_id: dict[str, CorrectedQuestion] = {}
    for ref, data in reused.items():
        try:
            by_id[ref] = CorrectedQuestion.model_validate(data)
        except ValueError:
            log.warning("practice_check_unusable", question_ref=ref)
    remaining = [q for q in scheme_questions if q.id not in by_id]
    if remaining:
        fresh = correct_paper(
            mark_scheme=_build_mark_scheme(subject_code, remaining),
            extracted_answers=ExtractedAnswers(
                paper_id=extracted.paper_id,
                source_scan=extracted.source_scan,
                answers=[a for a in extracted.answers if a.question_id not in by_id],
            ),
            gemini_client=gemini_client,
            options=options,
            expects_pages=False,
        )
        by_id.update({cq.question_id: cq for cq in fresh.questions})
    merged = []
    answers = {answer.question_id: answer.answer for answer in extracted.answers}
    for q in scheme_questions:
        corrected = by_id.get(q.id)
        if corrected is None:
            if q.marks > 0:
                raise KeyError(q.id)
            if q.id not in flagged_refs:
                continue
            # The marker skips zero-mark questions, but a flag must still reach review.
            corrected = CorrectedQuestion(
                question_id=q.id,
                awarded_marks=0,
                maximum_marks=0,
                confidence=ConfidenceBand.LOW,
                confidence_score=0,
                needs_teacher_review=True,
                student_answer=answers.get(q.id),
                marker_source="missing",
            )
        merged.append(_student_flagged(corrected) if q.id in flagged_refs else corrected)
    return CorrectionResult(metadata=_quiz_exam_metadata(mark_scheme), questions=merged)


def _claim_stmt(
    submission_id: uuid.UUID, *, restart: bool, retry: uuid.UUID | None = None
) -> sa.Update:
    """The compare-and-set UPDATE behind :meth:`QuizMarkingService.acquire_marking_claim`.

    Every claim it takes records who owns it: ``retry`` is the audit row of the admin retry
    taking it (:meth:`QuizMarkingService.request_retry`), else NULL (recovery, a first claim,
    or ``scripts/retry_quiz_marking.py``, which marks in its own process).
    """
    lapsed = QuizSubmission.marking_claimed_at < _claim_expiry()
    takeover = (
        sa.or_(lapsed, QuizSubmission.marking_error.is_not(None))
        if restart
        else sa.and_(
            lapsed,
            QuizSubmission.marking_error.is_(None),
            QuizSubmission.submitted_at >= _recovery_cutoff(),
            # A retry's run that died silently waits for a person, never for recovery.
            ~_retry_owned(),
        )
    )
    unclaimed: sa.ColumnElement[bool] = QuizSubmission.marking_claimed_at.is_(None)
    if not restart:
        # An abandoned job has a recorded error and no claim; only a restart may take it.
        unclaimed = sa.and_(unclaimed, QuizSubmission.marking_error.is_(None))
    return (
        sa.update(QuizSubmission)
        .where(
            QuizSubmission.id == submission_id,
            QuizSubmission.status == QuizSubmissionStatus.submitted,
            sa.or_(unclaimed, takeover),
        )
        .values(
            marking_claimed_at=sa.func.now(),
            marking_retry_audit_id=retry,
            **({"marking_error": None} if restart else {}),
        )
        .returning(QuizSubmission.marking_claimed_at)
        .execution_options(synchronize_session=False)
    )


def _retry_owned() -> sa.ColumnElement[bool]:
    """Whether the submission's current claim belongs to an admin retry.

    ``marking_retry_audit_id`` travels with the claim: every claim write sets it
    (:func:`_claim_stmt`), the hand-off keeps it, and ``release_retry`` puts back the previous
    claim together with its owner. Recovery takes only unclaimed or lapsed rows, and this guard
    keeps it off a lapsed retry claim: a person confirmed one paid run, a person decides on
    another. The value is left on a finished row (it then names the retry that marked it). An
    audit row deleted with a purged admin leaves the id dangling, which still reads as owned:
    the claim then waits for a person rather than starting a paid run nobody confirmed.
    """
    return QuizSubmission.marking_retry_audit_id.is_not(None)


def _write_retry_audit(
    session: Session,
    submission_id: uuid.UUID,
    admin_id: uuid.UUID,
    *,
    before: dict[str, object] | None,
    after: dict[str, object],
    entry_id: uuid.UUID | None = None,
) -> None:
    session.execute(
        sa.insert(AdminAuditLog).values(
            **({"id": entry_id} if entry_id is not None else {}),
            admin_user_id=admin_id,
            action=RETRY_AUDIT_ACTION,
            target_kind=RETRY_AUDIT_TARGET,
            target_id=submission_id,
            reason=_RETRY_AUDIT_REASON,
            before=before,
            after=after,
        )
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _plain_problem(marking_error: str | None, claimed_at: datetime | None) -> str:
    """The attention list's reason: our own fixed texts verbatim, anything else generic."""
    if marking_error in (MARKING_ABANDONED, MARKING_INTERRUPTED):
        return marking_error
    if marking_error is not None:
        return MARKING_FAILED
    return MARKING_STALLED if claimed_at is not None else MARKING_NEVER_STARTED


def _fence(claim: datetime | None) -> tuple[sa.ColumnElement[bool], ...]:
    """The WHERE terms a fenced write adds: still unmarked and still this run's claim."""
    if claim is None:
        return ()
    return (
        QuizSubmission.status == QuizSubmissionStatus.submitted,
        QuizSubmission.marking_claimed_at == claim,
    )


def _rowcount(result: object) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _claim_lost(submission_id: uuid.UUID) -> MarkSubmissionResult:
    """The result of a superseded run: nothing was written."""
    return MarkSubmissionResult(
        submission_id=submission_id,
        status=QuizSubmissionStatus.submitted,
        attempt_id=None,
        marking_error=None,
        claim_lost=True,
    )


def _split_marks_evenly(total_marks: int, point_count: int) -> list[int]:
    """Distribute a question's total marks across its mark-scheme points.

    ``question_bank``/``quiz_questions`` store each point as bare text
    (``mark_scheme_points: list[str]``) with no per-point mark breakdown —
    ``docs/quiz-model.md`` §4.2 step 3 leaves this as ``marks=…``. Splits
    ``total_marks`` by floor division, adding the remainder one point at a
    time starting from the first, so the sum always equals ``total_marks``
    exactly (never exceeds it, which
    :meth:`~lemely.core.loose_schemas.Question.validate_mark_point_sum` would
    reject) without fabricating any finer-grained information than "credit is
    spread evenly" — which does not change what a student can actually score:
    ``AICorrector.mark_question``'s ``awarded_marks`` comes from the model's
    own independent judgement of the whole answer, not a sum of point marks,
    so this split only shapes the mark-scheme text a marker reads, never a
    student's mark.

    Returns ``[]`` when ``point_count`` is 0 (a question with no
    mark-scheme-point text, e.g. many MCQ rows).
    """
    if point_count <= 0:
        return []
    base, remainder = divmod(total_marks, point_count)
    return [base + (1 if i < remainder else 0) for i in range(point_count)]


def quiz_question_to_scheme_question(qq: QuizQuestion) -> Question:
    """Adapt one materialized quiz question into a core marking :class:`Question`.

    The pure adapter named in ``docs/quiz-model.md`` §4.2 step 3 — a
    module-level function over the ORM row (not a method, not a DB session),
    so it is unit-testable in isolation:

    * ``id=qq.question_ref`` — becomes ``Question.id`` and therefore
      ``question_results.question_id``, one identifier end to end.
    * ``marks=qq.total_marks``, ``type=QuestionType(qq.question_type)``,
      ``topic_hint=qq.topic``.
    * ``answer_points`` — one :class:`~lemely.core.loose_schemas.AnswerPoint`
      per ``qq.mark_scheme_points`` entry, ``id=f"p{i+1}"``, ``point=<text>``,
      ``marks=`` :func:`_split_marks_evenly`'s per-point share.
    * ``mcq_answer`` — set (as :class:`~lemely.core.loose_schemas.MCQAnswer`)
      only when ``type == QuestionType.MCQ``; the
      :class:`~lemely.core.loose_schemas.Question` validator rejects an
      ``mcq_answer`` on any other type, so this must not be set
      unconditionally.

    Raises:
        pydantic.ValidationError: ``qq``'s snapshot does not describe a valid
            :class:`Question` for its type (e.g. an MCQ row with no
            ``mcq_answer``, or a ``levels_based`` row with no descriptors —
            neither of which any current writer produces, but this adapter
            does not special-case around a malformed row; the caller treats
            this as a marking failure, see the module docstring).
    """
    question_type = QuestionType(qq.question_type)
    marks_per_point = _split_marks_evenly(qq.total_marks, len(qq.mark_scheme_points))
    answer_points = [
        AnswerPoint(id=f"p{i + 1}", point=text, marks=marks_per_point[i])
        for i, text in enumerate(qq.mark_scheme_points)
    ]
    mcq_answer = (
        MCQAnswer(qq.mcq_answer)
        if question_type == QuestionType.MCQ and qq.mcq_answer is not None
        else None
    )
    return Question(
        id=qq.question_ref,
        marks=qq.total_marks,
        type=question_type,
        topic_hint=qq.topic,
        answer_points=answer_points,
        mcq_answer=mcq_answer,
    )


def _build_mark_scheme(subject_code: str, questions: list[Question]) -> MarkScheme:
    """Synthesize the in-memory :class:`MarkScheme` the marking call needs.

    ``docs/quiz-model.md`` §4.3, the synthetic-metadata trap:
    :class:`~lemely.core.schemas.ExamMetadata` (which ``correct_paper``
    derives from this scheme's metadata) requires a 4-digit subject code and
    ``paper_number``/``paper_variant`` in 1..9 — a quiz has a subject code and
    nothing else. ``paper_number=1``, ``paper_variant=1``,
    ``session_month="Specimen"`` are pure fictions that exist **only** to
    satisfy this in-memory call; the caller
    (:meth:`QuizMarkingService.mark_submission`) hands the resulting
    :class:`~lemely.core.schemas.CorrectionResult` to
    ``AttemptRepository.persist_quiz_correction``, which never reads them
    (see that method's docstring). ``paper_type``/``scheme_format`` are
    generic placeholders with no marking-relevant effect: ``paper_type`` is
    deliberately not ``PaperType.MCQ`` (which would trigger
    :meth:`MarkScheme.validate_maximum_mark`'s MCQ-only "every mark must sum
    to the paper total" check against a quiz that may mix MCQ and non-MCQ
    questions).
    """
    # `or 1`: MarkSchemeMetadata.maximum_mark requires >=1; a real quiz always
    # has at least one positive-mark question, but this guards the
    # defensive edge case of an all-zero-mark set without ever persisting
    # the fallback value (see module docstring).
    maximum_mark = sum(q.marks for q in questions) or 1
    metadata = MarkSchemeMetadata(
        subject=subject_code,
        subject_code=subject_code,
        paper_number=1,
        paper_variant=1,
        session_month=LooseSessionMonth.SPECIMEN,
        session_year=None,
        paper_type=PaperType.THEORY_CORE,
        maximum_mark=maximum_mark,
        scheme_format=SchemeFormat.MIXED,
    )
    return MarkScheme(metadata=metadata, questions=questions)


#: Public name for the practice run's one-question check (L3,
#: ``lemely.db.practice_run_repo``). Same function, so a check and the final
#: submit build their in-memory schemes identically.
build_quiz_mark_scheme = _build_mark_scheme


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Coerce a str/UUID to :class:`uuid.UUID`, raising ``ValueError`` if invalid."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Identifier must be a UUID, got {value!r}") from exc


__all__ = [
    "STUDENT_FLAG_REVIEW_REASON",
    "MarkSubmissionResult",
    "QuizMarkingError",
    "QuizMarkingNotFoundError",
    "QuizMarkingService",
    "QuizMarkingValidationError",
    "build_quiz_mark_scheme",
    "quiz_question_to_scheme_question",
]
