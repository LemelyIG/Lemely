"""Full-report persistence for the student self-mark and quiz marking pipelines.

Where :class:`~lemely.db.history_repo.DbHistoryStore` persists the *totals-only*
:class:`~lemely.core.history.PaperRecord`, this repository persists the complete
marking output — one :class:`~lemely.db.models.attempts.Attempt` plus a
:class:`~lemely.db.models.attempts.QuestionResult` per marked question, a
:class:`~lemely.db.models.attempts.WeaknessRecord` per weak area, and a
:class:`~lemely.db.models.ops.ReviewQueueItem` for every question that needs a
teacher's eyes. Everything lands in a single transaction so a partially-written
attempt is never observable.

**One writer, not two** (``docs/quiz-model.md`` §4.4). :meth:`persist_correction`
(a self-marked past paper, with a :class:`~lemely.core.schemas.GradePrediction`)
and :meth:`persist_quiz_correction` (a marked quiz, P3.5 chunk F1 — no
prediction, a quiz has no grade boundaries) are both thin wrappers around the
private :meth:`_persist`, which is where the row assembly and the review-queue
fan-out (low_confidence / plagiarism_flag) actually live. Copying that fan-out
into a second method — rather than sharing it — is exactly how one of the two
reasons for flagging would quietly stop firing for quizzes; see
``docs/quiz-model.md`` §4.4.

Core→DB enum mapping is by ``.value`` (the core :class:`StrEnum`s and the DB
:class:`enum.Enum`s share their string members), reusing
:func:`~lemely.db.history_repo.parse_user_id` / ``month_to_enum`` for the two
impedance mismatches (str id → UUID FK, month label → enum).

**P4.4 — filling ``CorrectedQuestion.topic`` on the marking side.** D4.4 §6:
``CorrectedQuestion.topic`` comes from ``topic_hint`` on the parsed mark
scheme, which was measured ``None`` on every one of the 637 questions across
the 33 deterministically-parsed 0625 schemes in ``outputs/schemes/`` — so the
weakness engine grouped every real-paper question under ``"unknown"``.
:func:`fill_correction_topics` closes that gap by running the same
deterministic keyword classifier the bank side uses
(:func:`~lemely.db.question_bank_repo.classify_bank_topics`) against the
marking side's own text. It lives here — in ``lemely.db``, which (unlike
``lemely.core``) has no import-linter layering contract — because it must
compose :mod:`lemely.core.topics` (the pure classifier) with
:mod:`lemely.io.syllabus_topics` (the taxonomy loader), and ``core.correction``
cannot reach the loader without either a signature change through every
marking caller or a layering violation.

Both marking paths — :func:`~lemely.web.services.grading.grade_paper` (past
paper) and :meth:`~lemely.db.quiz_marking_repo.QuizMarkingService.mark_submission`
(quiz) — call :func:`fill_correction_topics` immediately after
``apply_integrity_checks`` and **before** ``summarize_weaknesses``, not inside
:meth:`AttemptRepository._persist`. Both already computed a ``WeaknessReport``
before calling ``persist_correction``/``persist_quiz_correction``, so filling
the topic only at ``_persist`` time would have corrected the topic written
onto each ``QuestionResult`` row without ever changing the topic **grouping**
``summarize_weaknesses`` already committed to — which is the entire point of
this fill (P4.5 practice-targets-weakness needs the grouping, not just the
column).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import object_session

from lemely.core.binding_review import has_binding_doubt, is_unbound_question
from lemely.core.schemas import (
    REVIEW_CONFIDENCE_THRESHOLD,
    AccuracyReport,
    dedupe_point_verdicts,
    has_integrity_finding,
)
from lemely.core.topics import classify, is_writable
from lemely.db.history_repo import month_to_enum, parse_user_id
from lemely.db.models.attempts import (
    Attempt,
    QuestionResult,
    QuestionResultPoint,
    QuestionResultRevision,
    Upload,
    WeaknessRecord,
)
from lemely.db.models.enums import (
    AttemptOrigin,
    BoundarySource,
    MarkerSource,
    ReviewReason,
    ReviewStatus,
    RevisionSource,
    UploadStatus,
)
from lemely.db.models.enums import ConfidenceBand as DBConfidenceBand
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.question_points import derive_point_rows
from lemely.db.review_queue_rules import low_confidence_review_needed, review_reasons_for
from lemely.db.review_repo import attempt_has_reviewer
from lemely.db.session import INCLUDE_DELETED
from lemely.io.syllabus_topics import get_taxonomy

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Iterable, Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.loose_schemas import MarkScheme, Question
    from lemely.core.schemas import (
        CorrectedQuestion,
        CorrectionResult,
        GradePrediction,
        WeaknessReport,
    )
    from lemely.core.topics import SyllabusTaxonomy

log = structlog.get_logger(__name__)

# The review threshold now has exactly one definition, in
# :mod:`lemely.core.schemas` (D2.2) — the marking layer, this repository and the
# teacher console all read that constant, so the persist-time review gate can no
# longer drift from the flag the marker set or from what the accuracy harness
# measures. Re-exported here because this module's name for it is part of its
# public surface.

#: Explicit weakest-to-strongest ordering for :class:`DBConfidenceBand`, used
#: by :meth:`AttemptRepository._persist` to derive a paper-level confidence
#: band when there is no :class:`~lemely.core.schemas.GradePrediction` to
#: carry one (a quiz, ``docs/quiz-model.md`` §4.4). Written out explicitly
#: rather than relying on enum declaration order, which happens to agree
#: today but is not a contract — the same implicit-coupling trap D3.6 warns
#: against elsewhere in this build.
_CONFIDENCE_BAND_WEAKNESS_ORDER: dict[DBConfidenceBand, int] = {
    DBConfidenceBand.low: 0,
    DBConfidenceBand.medium: 1,
    DBConfidenceBand.high: 2,
}


#: The student-facing sentence for :class:`UploadDeletedError`.
UPLOAD_DELETED_MESSAGE = "This paper was deleted while it was being marked."


class UploadDeletedError(Exception):
    """The upload was soft-deleted before this marking run could be persisted.

    Raised by :meth:`AttemptRepository.persist_correction` in place of writing
    an attempt: no live attempt may reference a deleted upload (paper deletion
    design, §13).
    """


#: The student-facing sentence for :class:`RunSupersededError`.
RUN_SUPERSEDED_MESSAGE = "This paper was marked again, so this run was stopped."


class RunSupersededError(Exception):
    """A newer marking run took over this upload before this run could persist.

    Raised by :meth:`AttemptRepository.persist_correction` in place of writing an
    attempt when the caller's ``run_attempt`` is no longer the paper's current progress
    attempt: the current run owns the paper's result, and a run it superseded must not
    save a second one over it.
    """


class AttemptRepository:
    """Persist marking output as relational attempt rows (past paper or quiz)."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Bind the repository to a ``sessionmaker`` (one op = one transaction)."""
        self._sm = session_factory

    def persist_correction(
        self,
        *,
        user_id: str,
        report: AccuracyReport,
        upload_id: uuid.UUID | None = None,
        recorded_at: str | None = None,
        mark_scheme: MarkScheme | None = None,
        run_attempt: int | None = None,
        complete_upload: bool = False,
    ) -> uuid.UUID:
        """Persist a self-marked past paper's :class:`AccuracyReport`.

        Thin wrapper around :meth:`_persist`: carries the report's
        :class:`~lemely.core.schemas.GradePrediction` and tags the attempt
        ``origin=past_paper``. Public signature and behaviour unchanged from
        before the P3.5 chunk F1 refactor.

        Args:
            user_id: Owning user's id — must be a UUID string already present in
                ``users`` (the FK is enforced).
            report: The assembled marking report to persist.
            upload_id: The source upload row, when the attempt came from one.
            recorded_at: ISO timestamp for the attempt; defaults to now (UTC).
            mark_scheme: The parsed scheme this report was marked against, used
                to derive the per-point ledger (spec 2026-09-17). ``None`` when
                the caller has none — every existing caller, until Task 6 wires
                one through — in which case no point rows are written.
            run_attempt: The marking-progress attempt the calling run owns (what
                :meth:`MarkingProgressRepository.reset` returned). When given, the
                attempt is written only if it is still the upload's current one, checked
                under a ``FOR UPDATE`` lock on the progress row in the same transaction
                as the insert, so a run a retry has superseded cannot save a second
                result over the current run's. ``None`` skips the check.
            complete_upload: Also write ``UploadStatus.complete`` on ``upload_id`` in the same
                transaction, so the result and the terminal status commit together or not at
                all (a run superseded between two separate writes could otherwise leave a
                committed result under a status another run now owns). Needs ``upload_id``.

        Returns:
            The id of the newly-created :class:`Attempt`.

        Raises:
            ValueError: ``user_id`` is not a valid UUID, ``session_month`` is
                not a recognised CAIE label, or ``complete_upload`` has no ``upload_id``.
            RunSupersededError: ``run_attempt`` is no longer the upload's current
                progress attempt (or the row is gone); nothing is written.
        """
        if complete_upload and upload_id is None:
            raise ValueError("complete_upload needs an upload_id")
        return self._persist(
            owner=parse_user_id(user_id),
            correction=report.correction,
            weaknesses=report.weaknesses,
            prediction=report.grade_prediction,
            origin=AttemptOrigin.past_paper,
            upload_id=upload_id,
            recorded_at=recorded_at,
            mark_scheme=mark_scheme,
            run_attempt=run_attempt,
            before_commit=_complete_upload_hook(upload_id) if complete_upload else None,
        )

    def persist_quiz_correction(
        self,
        *,
        user_id: str,
        correction: CorrectionResult,
        weaknesses: WeaknessReport,
        recorded_at: str | None = None,
        before_commit: Callable[[Session, uuid.UUID], None] | None = None,
    ) -> uuid.UUID:
        """Persist a marked quiz submission (P3.5 chunk F1, ``docs/quiz-model.md`` §4).

        Thin wrapper around :meth:`_persist`: no
        :class:`~lemely.core.schemas.GradePrediction` (a quiz has no grade
        boundaries) and tags the attempt ``origin=quiz``.

        **The synthetic-metadata trap (§4.3).** ``correction.metadata`` was
        built with a *synthetic* ``paper_number=1``/``paper_variant=1``/
        ``session_month="Specimen"`` purely to satisfy
        :class:`~lemely.core.schemas.ExamMetadata`'s validators for the
        in-memory marking call (see
        :func:`~lemely.db.quiz_marking_repo.quiz_question_to_scheme_question`'s
        caller). ``_persist`` never reads those three fields (nor
        ``session_year``) when ``prediction is None`` — only
        ``subject_code`` is persisted. This is what stops a quiz from
        inventing a bogus "Paper 1/1" row in ``per_paper_comparison``.

        Args:
            user_id: Owning student's id — must be a UUID string already
                present in ``users`` (the FK is enforced).
            correction: The marked result from ``correct_paper``, run against
                the quiz's questions.
            weaknesses: The weakness summary for this submission.
            recorded_at: ISO timestamp for the attempt; defaults to now (UTC).
            before_commit: Called with the session and the new attempt id inside the same
                transaction, after every row is added. Quiz marking advances the submission
                here under its claim token; raising rolls the attempt back with it.

        Returns:
            The id of the newly-created :class:`Attempt`.

        Raises:
            ValueError: ``user_id`` is not a valid UUID.
        """
        return self._persist(
            owner=parse_user_id(user_id),
            correction=correction,
            weaknesses=weaknesses,
            prediction=None,
            origin=AttemptOrigin.quiz,
            upload_id=None,
            recorded_at=recorded_at,
            before_commit=before_commit,
        )

    def question_result_ids(self, attempt_id: uuid.UUID) -> dict[str, uuid.UUID]:
        """``question_id -> question_results.id`` for one attempt.

        The student self-review routes (spec 2026-09-17) address a question
        by its ``question_results`` row id, so the ``/student/correct``
        complete frame carries one per question. A paper that repeats a
        question id gets one row of the several, picked by
        ``(created_at, id)``: rows of one attempt are written in a single
        flush and so usually share ``created_at``, which leaves the row id as
        the tie-break — stable for a given attempt, but not "the first one
        marked". Empty for an unknown attempt. A question whose self-review is
        withheld (:func:`self_review_withheld`) is left out, so the frame carries
        ``questionResultId=None`` and the student is not offered the panel.
        """
        ids: dict[str, uuid.UUID] = {}
        with self._sm() as session:
            withheld = self_review_withheld_ids(session, attempt_id)
            rows = session.execute(
                select(QuestionResult.question_id, QuestionResult.id)
                .where(QuestionResult.attempt_id == attempt_id)
                .order_by(QuestionResult.created_at, QuestionResult.id)
            ).all()
        for question_id, row_id in rows:
            if row_id not in withheld:
                ids.setdefault(question_id, row_id)
        return ids

    def _persist(
        self,
        *,
        owner: uuid.UUID,
        correction: CorrectionResult,
        weaknesses: WeaknessReport,
        prediction: GradePrediction | None,
        origin: AttemptOrigin,
        upload_id: uuid.UUID | None,
        recorded_at: str | None,
        mark_scheme: MarkScheme | None = None,
        run_attempt: int | None = None,
        before_commit: Callable[[Session, uuid.UUID], None] | None = None,
    ) -> uuid.UUID:
        """Write one attempt in its own transaction; see :meth:`_persist_in`."""
        with self._sm.begin() as session:
            return self._persist_in(
                session,
                owner=owner,
                correction=correction,
                weaknesses=weaknesses,
                prediction=prediction,
                origin=origin,
                upload_id=upload_id,
                recorded_at=recorded_at,
                mark_scheme=mark_scheme,
                run_attempt=run_attempt,
                before_commit=before_commit,
            )

    def _persist_in(
        self,
        session: Session,
        *,
        owner: uuid.UUID,
        correction: CorrectionResult,
        weaknesses: WeaknessReport,
        prediction: GradePrediction | None,
        origin: AttemptOrigin,
        upload_id: uuid.UUID | None,
        recorded_at: str | None,
        mark_scheme: MarkScheme | None = None,
        run_attempt: int | None = None,
        review_items: bool = True,
        before_commit: Callable[[Session, uuid.UUID], None] | None = None,
    ) -> uuid.UUID:
        """Assemble and write one :class:`Attempt` + its child rows.

        ``review_items=False`` writes no :class:`ReviewQueueItem`: the released-attempt writer
        passes it, because the teacher's console items are the only review copy of a teacher
        paper.

        The single writer both :meth:`persist_correction` and
        :meth:`persist_quiz_correction` call (``docs/quiz-model.md`` §4.4) —
        including the review-queue fan-out, so a low-confidence / plagiarism
        / AI-detection flag fires identically for a past paper and a quiz.

        ``mark_scheme`` drives the per-point ledger (spec 2026-09-17): each
        question result gets one :class:`QuestionResultPoint` row per point
        derived by :func:`~lemely.db.question_points.derive_point_rows`, plus
        a revision-1 :class:`QuestionResultRevision` snapshot. ``None`` (a
        quiz, or any caller that hasn't threaded a scheme through yet) writes
        no point rows — the attempt and its question results persist exactly
        as before.

        When ``prediction is None`` (a quiz, no grade boundaries exist):

        * ``percentage`` is computed straight from the correction's own
          totals — ``round((awarded / maximum) * 100.0, 2)``, guarded to
          ``0.0`` when ``maximum`` is 0 — using the exact same expression
          :meth:`~lemely.db.review_repo.ReviewService._recompute_attempt_totals`
          uses, so a fresh quiz attempt and one just recomputed after a
          teacher override can never round differently for the same marks.
        * ``grade``, ``predicted_grade``, ``boundary_source``,
          ``session_month``, ``session_year``, ``paper_number``,
          ``paper_variant`` are all NULL — a quiz has no boundaries and no
          real paper/session (see :meth:`persist_quiz_correction`'s
          docstring on the synthetic-metadata trap).
        * ``confidence_band`` is the *weakest* per-question confidence band
          (:func:`_weakest_confidence_band`) — the paper-level confidence for
          an assessment with no grade prediction is only as strong as its
          weakest question.
        """
        meta = correction.metadata
        if prediction is not None:
            percentage = prediction.percentage
            grade: str | None = prediction.grade
            predicted_grade: str | None = prediction.grade
            boundary_source: BoundarySource | None = BoundarySource(prediction.boundary_source)
            confidence_band = DBConfidenceBand(prediction.confidence.value)
            session_month = month_to_enum(meta.session_month)
            session_year = meta.session_year
            paper_number: int | None = meta.paper_number
            paper_variant: int | None = meta.paper_variant
        else:
            maximum = correction.maximum_marks
            percentage = round((correction.awarded_marks / maximum) * 100.0, 2) if maximum else 0.0
            grade = None
            predicted_grade = None
            boundary_source = None
            confidence_band = _weakest_confidence_band(correction.questions)
            # The synthetic-metadata trap (§4.3): never persist the fictional
            # paper/session the in-memory marking call needed.
            session_month = None
            session_year = None
            paper_number = None
            paper_variant = None

        attempt = Attempt(
            user_id=owner,
            upload_id=upload_id,
            subject_code=meta.subject_code,
            session_month=session_month,
            session_year=session_year,
            paper_number=paper_number,
            paper_variant=paper_variant,
            awarded_marks=correction.awarded_marks,
            maximum_marks=correction.maximum_marks,
            percentage=percentage,
            grade=grade,
            predicted_grade=predicted_grade,
            boundary_source=boundary_source,
            confidence_band=confidence_band,
            needs_teacher_review=correction.needs_teacher_review,
            recorded_at=_parse_recorded_at(recorded_at),
            origin=origin,
        )
        attempt.question_results = [_to_question_result(cq) for cq in correction.questions]
        attempt.weakness_records = [
            WeaknessRecord(
                user_id=owner,
                topic=wa.topic,
                lost_marks=wa.lost_marks,
                maximum_marks=wa.maximum_marks,
                accuracy=wa.accuracy,
                question_ids=list(wa.question_ids),
            )
            for wa in weaknesses.weak_areas
        ]

        if upload_id is not None:
            # Progress row first, then the upload row: the order every fenced
            # writer takes, and nothing takes them the other way round.
            if run_attempt is not None:
                _lock_current_run(session, upload_id, run_attempt)
            _lock_live_upload(session, upload_id)
        session.add(attempt)
        # Flush so ``attempt.id`` and every ``question_result.id`` are
        # populated before we build the review-queue rows that reference them.
        session.flush()
        attempt_id = attempt.id
        for qr, cq in zip(attempt.question_results, correction.questions, strict=True):
            point_rows = _safe_derive_point_rows(cq, mark_scheme, qr.id)
            # ``_safe_derive_point_rows`` only guards the pure derivation —
            # a value Postgres itself rejects (an overflowing ``tariff``, a
            # NUL byte in ``point_text``, ...) still reaches the flush, and
            # without this savepoint that would abort the *whole*
            # transaction, taking the attempt, every ``QuestionResult``,
            # ``WeaknessRecord`` and ``ReviewQueueItem`` with it — the
            # student loses their marked paper over a broken ledger row.
            # Nothing on this path may fail a correction (spec
            # 2026-09-17, "Error handling"), so a bad ledger costs only
            # the ledger.
            try:
                with session.begin_nested():
                    for row in point_rows:
                        session.add(QuestionResultPoint(question_result_id=qr.id, **row))
                    session.add(
                        QuestionResultRevision(
                            question_result_id=qr.id,
                            revision=1,
                            source=RevisionSource.ai,
                            awarded_marks=qr.awarded_marks,
                            points_snapshot=point_rows,
                        )
                    )
            except SQLAlchemyError as exc:
                log.warning(
                    "question_point_write_failed",
                    question_result_id=str(qr.id),
                    error=type(exc).__name__,
                )

            # The predicate itself is
            # ``lemely.db.review_queue_rules.review_reasons_for`` — the
            # *same* function ``TeacherPaperRepository``'s
            # ``_review_items_for`` calls for a console-graded paper, so
            # the two review-queue producers cannot disagree about what
            # "needs review" means (including the US-039 unflagged-blank
            # exemption; see that function's docstring for the full
            # rule). ``qr`` and ``cq`` carry identical
            # confidence/flag/marker_source/review_reason values here —
            # ``_to_question_result`` is a straight field copy — so
            # passing ``cq`` is equivalent to passing ``qr``.
            #
            # This replaced develop's three explicit `if`s
            # (``is_marking_low_confidence(qr)`` /
            # ``cq.plagiarism_flagged`` / ``cq.ai_detection_flagged``),
            # which were the fourth hand-written copy of the rule. Both
            # reasons it can still yield come out of the one function;
            # the third is gone with the detector. The gate
            # ``is_marking_low_confidence`` still exists for self-review
            # authority and now reads the same shared verdict.
            for reason in review_reasons_for(cq) if review_items else ():
                session.add(
                    ReviewQueueItem(
                        attempt_id=attempt_id,
                        question_result_id=qr.id,
                        reason=reason,
                    )
                )
        if before_commit is not None:
            before_commit(session, attempt_id)
        return attempt_id


def _complete_upload_hook(
    upload_id: uuid.UUID | None,
) -> Callable[[Session, uuid.UUID], None]:
    """A ``before_commit`` step that marks ``upload_id`` ``complete`` in the attempt's transaction.

    ``_persist_in`` has already locked the upload row (and the progress row, for a fenced run),
    so this write lands only for the run that holds both.
    """

    def complete(session: Session, _attempt_id: uuid.UUID) -> None:
        upload = session.get(Upload, upload_id)
        if upload is not None:
            upload.status = UploadStatus.complete

    return complete


def _lock_current_run(session: Session, upload_id: uuid.UUID, run_attempt: int) -> None:
    """Lock the upload's progress row ``FOR UPDATE`` and refuse a superseded run.

    ``MarkingProgressRepository.reset`` raises the row's attempt in one statement, so
    holding this lock to the end of the transaction means the run cannot be superseded
    between this check and the insert: a ``reset`` waits for the commit (the superseding
    run then saves its own result after this one), or committed first and this raises.

    Raises:
        RunSupersededError: the row's attempt is not ``run_attempt``, or the row is gone.
    """
    current = session.scalars(
        select(MarkingProgress.attempt)
        .where(MarkingProgress.paper_id == upload_id)
        .with_for_update()
    ).one_or_none()
    if current != run_attempt:
        raise RunSupersededError(RUN_SUPERSEDED_MESSAGE)


def _lock_live_upload(session: Session, upload_id: uuid.UUID) -> None:
    """Lock the upload row ``FOR UPDATE`` and refuse if it is soft-deleted.

    Holds the invariant that no live attempt references a deleted upload. A
    marking run checks ownership, spends a minute in Gemini, then persists; a
    student can delete the paper in between. The row lock serializes this
    insert with :meth:`~lemely.db.deletion_repo.PaperDeletionService.delete`,
    which locks the same row **before** it reads the upload's attempts:

    * the insert locks first — the delete waits, then reads the siblings in a
      fresh statement, sees the committed attempt and stamps it with the rest;
    * the delete locks first — this lock waits, then reads the row as the
      delete committed it (Postgres re-reads a locked row's latest version),
      finds ``deleted_at`` set, and nothing is inserted.

    No deadlock: this transaction locks the upload and then only inserts, so
    it never waits on an existing attempt row, and the delete takes the upload
    before any attempt. ``INCLUDE_DELETED`` is required — the loader criterion
    would otherwise hide exactly the row this must see — and
    ``populate_existing`` keeps a warm identity-map copy from answering.

    Raises:
        UploadDeletedError: the upload is soft-deleted (or gone).
    """
    upload = session.scalars(
        select(Upload)
        .where(Upload.id == upload_id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True}, populate_existing=True)
    ).one_or_none()
    if upload is None or upload.deleted_at is not None:
        raise UploadDeletedError(UPLOAD_DELETED_MESSAGE)


def _weakest_confidence_band(questions: Sequence[CorrectedQuestion]) -> DBConfidenceBand:
    """The minimum (weakest) confidence band across a set of question results.

    Used by :meth:`AttemptRepository._persist` when there is no
    :class:`~lemely.core.schemas.GradePrediction` to carry a paper-level
    confidence (a quiz, ``docs/quiz-model.md`` §4.4): the attempt's overall
    confidence is only as strong as its weakest question. Ordering is
    :data:`_CONFIDENCE_BAND_WEAKNESS_ORDER`, not enum declaration order.

    Finding I (US-039 consumer-fixes brief), narrowed by triage F7: a genuine
    student blank (``marker_source == "blank"``) does not enter the minimum.
    ``_build_blank_corrected`` sets ``confidence=ConfidenceBand.LOW`` on it
    explicitly, so one unattempted part out of ten used to force the whole
    attempt's ``confidence_band`` to LOW alongside
    ``needs_teacher_review=False`` -- the same changed-meaning-of-0.0 bug as
    Finding E, on the band rather than the score. A ``"missing"`` or
    ``"dropped"`` question is NOT exempt: its LOW is a marking failure, and
    hiding it behind nine HIGH siblings mislabels the attempt.

    Raises:
        ValueError: ``questions`` is empty — an attempt must always carry at
            least one question result, so there is nothing to derive a band
            from otherwise (a real invariant violation, not a defensive
            no-op; ``python -O`` strips ``assert``, so this is a ``raise``).
    """
    if not questions:
        raise ValueError("Cannot derive a confidence band from zero question results")
    # Triage F7: only a genuine student blank (`"blank"`, task #36) is exempt.
    # `marker_scored` also drops "missing" (nothing was attempted: an AI call
    # that raised, or --mcq-only) and "dropped" (extraction discarded the
    # answer), but those are failures a teacher should see in the label, and
    # excluding them made a ten-question attempt with one "AI marking failed:
    # 503" read HIGH.
    scored = [q for q in questions if q.marker_source != "blank"]
    # Every question was unscored (e.g. a fully-blank quiz attempt) — fall
    # back to the full set rather than raising, so a real attempt still gets
    # a band instead of a 500.
    population = scored or questions
    return min(
        (DBConfidenceBand(cq.confidence.value) for cq in population),
        key=lambda band: _CONFIDENCE_BAND_WEAKNESS_ORDER[band],
    )


def _integrity_flagged(qr: QuestionResult) -> bool:
    """Was this question integrity-flagged at marking time?

    Reads the ``review_queue`` rows, because that is where the flag lives.
    ``0040_marker_source_blank`` dropped ``question_results.plagiarism_flagged``
    (task #36 ruling 2: the plagiarism signal is dead end to end and was already
    dead at the fork point, so a new persisted column on it is the wrong
    direction), and :func:`~lemely.db.review_queue_rules.review_reasons_for` was
    already opening a :attr:`ReviewReason.plagiarism_flag` row from the same
    ``CorrectedQuestion.plagiarism_flagged`` the column was copied from. The row
    IS the flag for a student's own attempt.

    A student's copy of a released teacher paper has no such rows
    (``_persist_in(review_items=False)``: the teacher's console rows are the only
    copy), so this returns False for every question of it, flagged or not. It is
    not the answer there. :func:`released_integrity_flags` reads the fact from the
    teacher paper's stored report instead, and :func:`self_review_withheld` closes
    self-review on those questions before any authority rule is asked.

    Why not the two alternatives, since
    :func:`is_marking_low_confidence` reads a PERSISTED row months later and so
    needs the fact persisted somehow:

    * **Derive it from ``review_reason``'s segments.** Prose parsing — the exact
      defect task #36 removed from this predicate. (Binding doubt IS now read
      from the reason's ``binding unverified:`` prefix, on purpose: it is a
      fixed prefix owned by one module, ``lemely.core.binding_review``, with a
      test pinning every writer to it, and no column or queue reason exists for
      it yet. A dedicated column or queue reason is planned with the hold flow
      and should replace the prefix then. The plagiarism signal stays on queue
      rows for the reasons below.) It would delete one instance
      and add another, on a field ``correct_paper``'s AI-failure branch rewrites
      outright and ``core.schemas.student_safe_review_reason`` strips per
      audience.
    * **Drop the term.** It needs ``plagiarism_flagged=True`` to be
      unreachable, and it is not: measured through real ``correct_paper`` ->
      real ``apply_integrity_checks`` on a malformed scheme (a non-MCQ
      question's id shadowing an MCQ leaf's, defeating the MCQ exemption's
      first-match DFS at ``loose_schemas.get_question_by_id``), a
      ``marker_source="deterministic"`` row comes out ``plagiarism_flagged=True``
      with the plagiarism segment ALONE on ``review_reason``, and real
      ``derive_point_rows`` gives it settleable points, so it reaches this gate.
      Evaluated, not read: dropping the term flips that row's
      ``evidence_required`` from True to False — a student self-marking an
      integrity-flagged question with no evidence and no judge. The claim that
      it is unreachable is exactly the claim this branch has been wrong about
      six times, and ``test_integrity_flag_reaches_the_authority_gate`` fails if
      anyone reinstates it.

    Deliberately unfiltered by :class:`~lemely.db.models.enums.ReviewStatus`:
    the question is what the marking side found, which a teacher's later
    dismissal does not change. Attempt-sourced rows are never deleted —
    ``self_review_repo`` only moves ``status``, and
    ``teacher_paper_repo.finish``'s one ``DELETE`` is scoped to
    ``teacher_paper_id`` rows, which the ``one_source`` check constraint
    guarantees carry no ``question_result_id``.

    On a transient (not yet flushed) ``QuestionResult`` the collection is empty
    and this is False, which is correct — an unpersisted row has no findings —
    but it is why the contract below says *persisted*.
    """
    return any(item.reason is ReviewReason.plagiarism_flag for item in qr.review_queue_items)


def is_marking_low_confidence(qr: QuestionResult) -> bool:
    """Whether a question was flagged for a *marking* reason — the one definition.

    True when the marker's own score is below ``REVIEW_CONFIDENCE_THRESHOLD`` or
    when review was forced by a marking-side structural signal rather than
    *only* by an integrity check. This is exactly the condition under which
    :meth:`AttemptRepository._persist` opens a ``low_confidence`` review-queue
    row, and also the condition under which a student's self-mark carries
    authority (self-review spec, "Authority"). Both read the same
    :func:`~lemely.db.review_queue_rules.low_confidence_review_needed`. That is
    the QUEUE question; the authority question is :func:`grants_self_mark_authority`,
    which narrows it on purpose in two places (the US-039 blank below, and a
    binding doubt). A question flagged purely
    ``plagiarism_flag`` is *not* low-confidence — integrity flags grant no
    authority and are never shown to a student.

    **Reads a PERSISTED row**, whose columns :func:`_to_question_result` filled
    from the same ``CorrectedQuestion`` fields ``persist_correction`` reads
    through ``review_reasons_for``, plus its queue rows via
    :func:`_integrity_flagged`. Both inputs are recorded in the same
    transaction, so a row loaded months later answers as it did at marking time.
    A freshly constructed, unflushed ``QuestionResult`` answers identically
    except on an integrity-flagged question, whose queue row does not exist yet.

    **The US-039 blank, and why this function is where it matters.** This is an
    *authority gate*, not a queue predicate: ``self_review_repo._to_view`` sets
    ``evidence_required = not is_marking_low_confidence(qr)``, and
    ``core.self_review.decide_point`` tests ``low_confidence`` **above**
    ``has_evidence`` — so on a question this returns ``True`` for, evidence is
    never read, the lenient judge is never called, and the student's self-mark
    is granted outright.

    A genuine blank has ``confidence_score == 0.0``, which satisfies the bare
    ``< REVIEW_CONFIDENCE_THRESHOLD`` disjunct, so before the US-039 exemption
    reached here a student could self-award every mark on a question they left
    empty, with no evidence and no judge. Measured on the merged tree: 0 of 4 to
    4 of 4. ``derive_point_rows`` builds the ledger from the mark scheme whether
    or not a marker ran and ``points_are_settleable`` does not withhold a blank,
    so the panel really is offered — the exemption is what makes the claim face
    the judge. Since task #36 that exemption is ``marker_source == "blank"``
    (migration ``0040_marker_source_blank``) rather than a substring search over
    ``review_reason``.

    ``marker_source`` is passed as ``.value`` because the persisted column is a
    :class:`~lemely.db.models.enums.MarkerSource` member while the predicate
    compares against the ``CorrectedQuestion`` spelling.
    """
    return low_confidence_review_needed(
        marker_source=qr.marker_source.value,
        review_reason=qr.review_reason,
        needs_teacher_review=qr.needs_teacher_review,
        confidence_score=qr.confidence_score,
        plagiarism_flagged=_integrity_flagged(qr),
    )


def grants_self_mark_authority(qr: QuestionResult) -> bool:
    """Whether a student's self-mark on this question is applied without evidence.

    The AUTHORITY rule, which is :func:`is_marking_low_confidence` (the marker
    doubted its own mark, so the student gets the benefit of the doubt) minus a
    binding doubt. When the transcription itself is in doubt (the answer may
    belong to another question, or was never read) the marker's confidence says
    nothing about what the student wrote, so a claim goes the ordinary way:
    evidence and the judge, or no change. That holds whatever else is true of
    the row: a low marker confidence plus a binding doubt grants nothing.

    Two deliberate exceptions to "authority is what the queue rule says": the
    US-039 blank, which the shared verdict already exempts (neither queued nor
    granted), and this binding doubt, which only the authority side withholds.

    The queue side is untouched: :func:`is_marking_low_confidence` still opens
    the teacher's row for such a question. While that row is open the question
    is not offered for self-review at all (:func:`self_review_withheld`), so
    this rule is the second line of defence if that refusal is ever bypassed;
    it applies in practice once a teacher has resolved the row and the question
    is offered again, where a claim then needs evidence and the judge.
    """
    return is_marking_low_confidence(qr) and not has_binding_doubt(qr.review_reason)


@dataclass(frozen=True, slots=True)
class ReleasedFlags:
    """The questions of a released teacher copy that the marker integrity-flagged.

    ``unreadable`` means the stored report could not be read: every question counts as
    flagged (fail closed).
    """

    question_ids: frozenset[str]
    unreadable: bool = False

    def __contains__(self, question_id: object) -> bool:
        """Whether this question is closed to self-review."""
        return self.unreadable or question_id in self.question_ids


def released_integrity_flags(session: Session, attempt_id: uuid.UUID) -> ReleasedFlags | None:
    """What was integrity-flagged on this attempt, if it is a released teacher copy.

    ``None`` for any attempt a student marked from an upload, or that is not a past paper: nothing
    changes for them. A released copy is a past-paper attempt with no upload (only the
    released-attempt writer makes one today). While a batch paper points at it through
    ``result_attempt_id``, the fact is read from that paper's stored report
    (``CorrectedQuestion.plagiarism_flagged``), not from the paper's console review rows. The report
    is replaced only by a finished run, in the transaction that replaces the copy, so it always
    describes the copy the student holds: it is unchanged while a rerun is processing, and after a
    failed rerun that keeps the last result. A teacher resolving or dismissing a console row does
    not touch it. The console rows do not have those properties: a rerun recreates the open ones,
    and a resolved row outlives the run that made it. A paper that is deleted is still read, and a
    report that is missing or does not parse closes every question of the copy.

    **When no paper points at the copy** (its teacher's account was purged, which cascades the
    paper away) the copy's own stored ``review_reason`` is the fallback: a question whose reason
    carries an integrity finding (:func:`~lemely.core.schemas.has_integrity_finding`, the one
    definition) is closed. That works because the marker writes the finding into the reason in
    the same step that sets the flag, the writer copies the reason unchanged, and nothing rewrites
    a stored reason afterwards. The limit: with the paper gone there is no report to be unreadable,
    so a reason that was damaged some other way is read as it stands. An upload-less attempt that
    is not a released copy and has no integrity wording is not affected; one that has such
    wording cannot be told from a copy and is closed.
    """
    attempt = session.get(Attempt, attempt_id)
    if (
        attempt is None
        or attempt.upload_id is not None
        or attempt.origin is not AttemptOrigin.past_paper
    ):
        return None  # only the released-attempt writer makes an attempt with no upload
    from_paper = _paper_report_flags(session, attempt_id)
    if from_paper is not None:
        return from_paper
    rows = (
        session.execute(
            select(QuestionResult.question_id, QuestionResult.review_reason)
            .where(QuestionResult.attempt_id == attempt_id)
            .execution_options(**{INCLUDE_DELETED: True})
        )
        .tuples()
        .all()
    )
    return ReleasedFlags(_flagged_by_reason(rows))


def _paper_report_flags(session: Session, attempt_id: uuid.UUID) -> ReleasedFlags | None:
    """What the stored report of the batch paper that points at this attempt flagged.

    ``None`` when no batch paper points at it. A report that is missing or does not parse
    closes every question (fail closed).
    """
    stored = session.execute(
        select(TeacherPaper.report_json)
        .where(TeacherPaper.result_attempt_id == attempt_id, TeacherPaper.batch_id.is_not(None))
        .limit(1)
        .execution_options(**{INCLUDE_DELETED: True})
    ).first()
    if stored is None:
        return None
    try:
        report = AccuracyReport.model_validate(stored[0])
    except ValueError:
        return ReleasedFlags(frozenset(), unreadable=True)
    return ReleasedFlags(
        frozenset(q.question_id for q in report.correction.questions if q.plagiarism_flagged)
    )


def _flagged_by_reason(rows: Iterable[tuple[str, str | None]]) -> frozenset[str]:
    """The ids, of ``(question_id, review_reason)`` rows, whose reason has an integrity finding."""
    return frozenset(qid for qid, reason in rows if has_integrity_finding(reason))


def self_review_withheld(qr: QuestionResult) -> bool:
    """Whether self-review is not offered on this question.

    Three cases, all skipped once the student has already self-marked (their
    recorded claim stays readable):

    * A question the marker integrity-flagged on a student's copy of a released teacher
      paper (:func:`released_integrity_flags`) is never offered, and a claim made anyway is
      refused like any other ineligible question. The student is not told why. A student's
      own upload is not affected: there the flag reads as before and grants no authority.
    * A question that was never read (:func:`~lemely.core.binding_review.is_unbound_question`)
      is never offered, to anyone: no answer was read, so a claim cannot change
      anything and the panel can only say untrue things about it.
    * A question with a binding doubt whose teacher ``low_confidence`` row is
      still open, while someone can see and resolve it
      (:func:`~lemely.db.review_repo.attempt_has_reviewer`, the review queue's own
      visibility rule). Once a teacher resolves the row the question is ordinary
      again. A student no one can see is not withheld there: nothing would ever
      resolve the row, so they are offered it, and the authority rule still sends
      the claim through evidence and the judge.
    """
    if qr.is_self_marked:
        return False
    session = object_session(qr)
    if session is not None:
        flags = released_integrity_flags(session, qr.attempt_id)
        if flags is not None and qr.question_id in flags:
            return True
    if not has_binding_doubt(qr.review_reason):
        return False
    if is_unbound_question(qr.review_reason, qr.student_answer, qr.marker_source.value):
        return True
    if not any(
        item.reason is ReviewReason.low_confidence and item.status is ReviewStatus.open
        for item in qr.review_queue_items
    ):
        return False
    if session is None:
        return False  # not persisted: there is no queue row to wait on
    attempt = session.get(Attempt, qr.attempt_id)
    return attempt is not None and attempt_has_reviewer(session, attempt)


def self_review_withheld_ids(session: Session, attempt_id: uuid.UUID) -> set[uuid.UUID]:
    """The ids of one attempt's questions for which :func:`self_review_withheld` holds.

    One query for the whole attempt (plus the visibility rule once), for the callers
    that list questions.
    """
    # One statement for every question of the attempt (the self-marked ones too: a flagged question
    # id closes every row that carries it), with whether a batch paper points at this attempt (then
    # the paper's stored report is read, one more query, see released_integrity_flags) and whether
    # the attempt has the shape of a released copy (then, with no paper, the stored reasons of these
    # same rows are read: no second query).
    behind_a_paper = (
        select(TeacherPaper.id)
        .where(TeacherPaper.result_attempt_id == attempt_id, TeacherPaper.batch_id.is_not(None))
        .exists()
    )
    copy_shaped = (
        select(Attempt.id)
        .where(
            Attempt.id == attempt_id,
            Attempt.upload_id.is_(None),
            Attempt.origin == AttemptOrigin.past_paper,
        )
        .exists()
    )
    all_rows = session.execute(
        select(
            QuestionResult.id,
            QuestionResult.question_id,
            QuestionResult.review_reason,
            QuestionResult.student_answer,
            QuestionResult.marker_source,
            QuestionResult.student_selfmarked_at.is_(None),
            behind_a_paper,
            copy_shaped,
        )
        .where(QuestionResult.attempt_id == attempt_id)
        .execution_options(**{INCLUDE_DELETED: True})
    ).all()
    rows = [row for row in all_rows if row[5]]
    closed: set[uuid.UUID] = set()
    if rows and rows[0][7]:
        # One rule for both cases, so the list agrees with the submit gate: every row of a
        # flagged question id is closed, paper or no paper.
        flags = _paper_report_flags(session, attempt_id) if rows[0][6] else None
        if flags is None:
            flags = ReleasedFlags(_flagged_by_reason((row[1], row[2]) for row in all_rows))
        closed = {row[0] for row in rows if row[1] in flags}
    doubted = {
        rid: (reason, answer, source.value)
        for rid, _question_id, reason, answer, source, _unmarked, _paper, _shape in rows
        if has_binding_doubt(reason)
    }
    if not doubted:
        return closed
    never_read = {
        rid
        for rid, (reason, answer, source) in doubted.items()
        if is_unbound_question(reason, answer, source)
    }
    open_rows = session.scalars(
        select(ReviewQueueItem.question_result_id).where(
            ReviewQueueItem.question_result_id.in_(list(doubted)),
            ReviewQueueItem.reason == ReviewReason.low_confidence,
            ReviewQueueItem.status == ReviewStatus.open,
        )
    ).all()
    waiting = {rid for rid in open_rows if rid is not None}
    if waiting:
        attempt = session.get(Attempt, attempt_id)
        if attempt is None or not attempt_has_reviewer(session, attempt):
            waiting = set()
    return closed | never_read | waiting


def _source_box_columns(cq: CorrectedQuestion) -> dict[str, int | None]:
    """Map `cq.source_box` onto the five `question_results` columns, or all `None`.

    A pure guard rather than a savepoint, and deliberately so.
    `_safe_derive_point_rows` can wrap its write in `session.begin_nested()`
    because `question_result_points` rows are added separately, after a flush.
    These columns live on the `question_results` row itself, which is attached
    to the attempt before `session.add(attempt)` -- inside the outer
    transaction, with no savepoint available. A value Postgres rejects there
    would abort the whole transaction and take the attempt, every
    `QuestionResult`, every `WeaknessRecord` and every `ReviewQueueItem` with
    it: the student would lose their marked paper over a bounding box. Nothing
    on this path may fail a correction (spec 2026-09-17, "Error handling"), so
    the value is checked before it ever becomes a column.

    `SourceBox`'s own validator already enforces range and positive area, so a
    box that reached here through pydantic is sound. This re-checks anyway,
    because the cost of being wrong is asymmetric and the check is four
    comparisons.

    Guarded end to end by ``try``/``except``, not just the comparisons below:
    ``SourceBox.model_construct`` (the one legitimate way past pydantic's own
    validation -- a real producer can never emit these) can hand this a
    ``page`` or ``box`` of ``None``, or a ``box`` whose elements are not
    numbers at all. A `TypeError` out of ``box.page < 0`` or ``len(box.box)``
    used to propagate to the caller, and this row is built and attached to
    the attempt *before* ``session.add(attempt)`` -- outside the savepoint
    ``_safe_derive_point_rows`` gets, so it took the whole attempt down with
    it. A bad box costs the box, never the attempt.

    Also rejects a non-``int`` (e.g. a ``float`` like ``1.7``) ``page`` or
    coordinate outright rather than let it flow into an ``Integer`` column:
    Postgres would silently coerce it, storing the wrong page and cropping
    from the wrong part of a student's script.
    """
    empty: dict[str, int | None] = {
        "source_box_page": None,
        "source_box_ymin": None,
        "source_box_xmin": None,
        "source_box_ymax": None,
        "source_box_xmax": None,
    }
    box = cq.source_box
    if box is None:
        return empty

    def _is_int(value: object) -> bool:
        # `bool` is an `int` subclass; a box coordinate is never a boolean.
        return isinstance(value, int) and not isinstance(value, bool)

    try:
        if not _is_int(box.page) or box.page < 0 or len(box.box) != 4:
            return empty
        ymin, xmin, ymax, xmax = box.box
        if not all(_is_int(coord) for coord in box.box):
            return empty
        if not all(0 <= coord <= 1000 for coord in box.box):
            return empty
        if ymax <= ymin or xmax <= xmin:
            return empty
    except (TypeError, ValueError):
        return empty
    return {
        "source_box_page": box.page,
        "source_box_ymin": ymin,
        "source_box_xmin": xmin,
        "source_box_ymax": ymax,
        "source_box_xmax": xmax,
    }


def _pg_text(text: str | None) -> str | None:
    """Drop NUL bytes, which Postgres text and JSONB columns reject.

    Model output can carry one (a reader once transcribed a degree sign as
    U+0000), and an unstripped NUL aborts the flush and loses the whole
    correction.
    """
    return None if text is None else text.replace("\x00", "")


def _to_question_result(cq: CorrectedQuestion) -> QuestionResult:
    """Map one core :class:`CorrectedQuestion` onto a :class:`QuestionResult` row."""
    return QuestionResult(
        question_id=cq.question_id,
        awarded_marks=cq.awarded_marks,
        maximum_marks=cq.maximum_marks,
        confidence_band=DBConfidenceBand(cq.confidence.value),
        confidence_score=cq.confidence_score,
        needs_teacher_review=cq.needs_teacher_review,
        # US-038: `MarkerSource` (migration 0038_marker_source_dropped) now
        # carries `dropped` alongside `deterministic`/`ai`/`missing`, so
        # core's marker_source literal round-trips unmapped -- see the
        # semantics decision recorded on `MarkerSource` itself in
        # `lemely/db/models/enums.py` for why a dropped answer still counts
        # as "not marked" for confidence/review purposes even though it now
        # has its own label.
        marker_source=MarkerSource(cq.marker_source),
        topic=_pg_text(cq.topic),
        student_answer=_pg_text(cq.student_answer),
        expected_answer=_pg_text(cq.expected_answer),
        review_reason=_pg_text(cq.review_reason),
        feedback=_pg_text(cq.feedback),
        # The matched mark-scheme point ids ARE the method-mark breakdown.
        matched_point_ids=[pid.replace("\x00", "") for pid in cq.matched_point_ids],
        extraction_confidence=cq.extraction_confidence,
        # `cq.plagiarism_flagged` is deliberately NOT copied: there is no such
        # column any more (`0040_marker_source_blank`). `review_reasons_for`
        # persists the flag as a `ReviewReason.plagiarism_flag` queue row
        # instead, which `_integrity_flagged` reads back.
        rationale=_pg_text(cq.rationale),
        **_source_box_columns(cq),
    )


def _safe_derive_point_rows(
    cq: CorrectedQuestion,
    mark_scheme: MarkScheme | None,
    question_result_id: uuid.UUID,
) -> list[dict[str, object]]:
    """Derive point rows, or none at all if the scheme is unusable.

    A malformed mark scheme must never fail a correction: a student losing
    their marked paper because a breakdown could not be derived is strictly
    worse than a missing breakdown (spec 2026-09-17, "Error handling").
    """
    try:
        rows = derive_point_rows(cq, mark_scheme)
    except Exception as exc:
        log.warning(
            "question_point_derivation_failed",
            question_result_id=str(question_result_id),
            question_id=cq.question_id,
            error=type(exc).__name__,
        )
        return []

    # Resolve the question once here and hand it down, rather than making
    # ``_warn_if_point_ids_were_deduplicated`` repeat the same depth-first
    # ``get_question_by_id`` search ``derive_point_rows`` already just did.
    question = None
    if mark_scheme is not None:
        try:
            question = mark_scheme.get_question_by_id(cq.question_id)
        except Exception:
            question = None
    _warn_if_point_ids_were_deduplicated(cq, question, question_result_id, len(rows))
    _warn_if_point_verdicts_were_deduplicated(cq, question_result_id)
    return rows


def _warn_if_point_ids_were_deduplicated(
    cq: CorrectedQuestion,
    question: Question | None,
    question_result_id: uuid.UUID,
    row_count: int,
) -> None:
    """Log when ``derive_point_rows`` silently dropped duplicate mark-point ids.

    ``derive_point_rows`` (``lemely/db/question_points.py``) drops a
    duplicate ``mark_point_id`` (first wins) rather than aborting the whole
    ledger — that is what keeps a malformed scheme from failing a student's
    correction. But an ``AnswerPoint.id`` is an LLM-parsed loose field, so a
    duplicate is a real data-quality signal worth recording. Comparing the
    row count to the scheme's own ``answer_points`` count for the same
    question is enough to detect it without duplicating any of
    ``derive_point_rows``'s dedup logic. ``question`` is the caller's
    already-resolved lookup, not looked up again here.

    Guarded end-to-end: nothing on this path may ever fail a correction
    (spec 2026-09-17, "Error handling"), so a failure while comparing is
    swallowed, not raised.
    """
    try:
        if question is None:
            return
        scheme_count = len(question.answer_points)
        if row_count != scheme_count:
            log.warning(
                "question_point_ids_deduplicated",
                question_result_id=str(question_result_id),
                question_id=cq.question_id,
                row_count=row_count,
                scheme_count=scheme_count,
            )
    except Exception:
        return


def _warn_if_point_verdicts_were_deduplicated(
    cq: CorrectedQuestion, question_result_id: uuid.UUID
) -> None:
    """Log when ``derive_point_rows`` silently dropped a duplicate ``point_id``.

    Same shape as :func:`_warn_if_point_ids_were_deduplicated` right above --
    ``derive_point_rows`` (``lemely/db/question_points.py``) must stay pure
    (module docstring: "no session, no I/O"), so it dedupes silently via
    :func:`lemely.core.schemas.dedupe_point_verdicts` and this function does
    the logging on its behalf, re-running the SAME dedupe over the SAME
    ``cq.point_verdicts`` it read -- not duplicating its logic, just its
    input, which is cheap (the list is at most one entry per mark point).

    A duplicate ``point_id`` here is the marker's own output repeating
    itself, not a scheme defect, so this is a separate signal from the
    mark-point-id one above -- one can fire without the other.

    ``_awarded_from_verdicts`` (``lemely/io/correction_ai.py``) already logs
    ``point_verdict_duplicate_dropped`` for this exact same duplicate, one
    layer up, when a ``CorrectedQuestion`` reaches here via
    ``_build_ai_corrected``. This function emits under the distinct name
    ``point_verdict_duplicate_dropped_at_persist`` instead of reusing that
    name, because a ``CorrectedQuestion`` can also reach ``persist_correction``
    without having just come through ``_build_ai_corrected`` (a replayed or
    stored report) -- in that case this is the only emission -- and a naive
    log-derived count must not have to know to group by a discriminator key
    to stay correct.

    Guarded end-to-end, same as the sibling function: nothing on this path
    may ever fail a correction (spec 2026-09-17, "Error handling").
    """
    try:
        _kept, dropped = dedupe_point_verdicts(cq.point_verdicts)
        for pv in dropped:
            log.warning(
                "point_verdict_duplicate_dropped_at_persist",
                question_result_id=str(question_result_id),
                question_id=cq.question_id,
                point_id=pv.point_id,
                verdict=pv.verdict,
            )
    except Exception:
        return


def _parse_recorded_at(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return datetime.fromisoformat(value)


def fill_correction_topics(correction: CorrectionResult, mark_scheme: MarkScheme) -> None:
    """Fill missing ``CorrectedQuestion.topic`` labels via the P4.2 classifier (P4.4).

    Must be called **before** ``summarize_weaknesses`` — see the module
    docstring's P4.4 section for why the fill has to happen there rather than
    in :meth:`AttemptRepository._persist`. Mutates ``correction.questions`` in
    place: ``CorrectedQuestion`` is not a frozen model, and every downstream
    reader (``summarize_weaknesses``, ``_persist``) reads these same objects.

    Text signal: a mark scheme carries no question stem or MCQ option text
    (that lives in the question paper, which this function never sees) — see
    :func:`_classification_text` for what it uses instead. Deliberately
    **not** ``CorrectedQuestion.student_answer``/``expected_answer``: those
    are the *answer's* wording, and classifying on it would point a topic
    label at whatever vocabulary the student happened to use rather than at
    the question itself (D4.4's "MCQ options carry the signal" finding is
    about the question's own options, not a candidate's free text).

    Honours the P4.2 write policy (``lemely.core.topics``) exactly:

    * a question that already carries a non-empty ``topic`` (real
      ``topic_hint`` ground truth from the mark scheme) is never overwritten;
    * only a ``high``/``medium``-band match (:func:`~lemely.core.topics.is_writable`)
      is written; a ``low``-band match is discarded, not written — D4.4 §5's
      reasoning applies identically here: there is no per-question topic
      confidence column, so writing a guess would launder it into apparent
      fact;
    * a subject with no bundled taxonomy, a question absent from the mark
      scheme, or a question with no confident match is left with
      ``topic=None`` — never a fallback label.

    Evidence for one question is its **whole subtree**, and a node with no
    confident match of its own inherits from its nearest ancestor that has
    one — see :func:`_resolve_topic_labels` for why both are needed and what
    each is measured to be worth.
    """
    taxonomy = get_taxonomy(correction.metadata.subject_code)
    if taxonomy is None:
        return
    labels = _resolve_topic_labels(mark_scheme, taxonomy)
    for cq in correction.questions:
        if cq.topic:
            continue
        label = labels.get(cq.question_id)
        if label is not None:
            cq.topic = label


def _resolve_topic_labels(mark_scheme: MarkScheme, taxonomy: SyllabusTaxonomy) -> dict[str, str]:
    """Map every mark-scheme question id to a writable topic label, or omit it.

    ``correct_paper`` marks **every node** of the scheme tree
    (``all_questions_flat``), parents and leaves alike, so this resolves the
    same set. Two structural rules, both measured against the 33
    deterministically-parsed 0625 schemes in ``outputs/schemes`` (1329 marked
    nodes) rather than assumed:

    1. **A question is classified from its own subtree**, not from its own
       fields alone. A parent node carries almost no prose of its own — the
       marking content hangs off its ``parts`` — so classifying the node
       in isolation scores 8.1% of nodes and classifying its subtree scores
       14.9%.
    2. **A node with no confident match of its own inherits the nearest
       ancestor's label** (32.2% of all nodes; 52.9% of the non-MCQ ones).
       This is inheritance, not guesswork: ``3(b)(ii)`` whose own mark points
       read "correct substitution" *is structurally part of* question 3, and
       the ancestor's evidence is a superset of the child's. It is still
       gated by :func:`~lemely.core.topics.is_writable`, so a topic no
       ancestor could confidently place stays ``None``.

    **The ceiling is structural and is not a defect here.** 520 of those 1329
    nodes are MCQ, and a CAIE MCQ mark scheme carries exactly one datum — the
    answer letter. There is no text to classify at any depth, so those nodes
    are unclassifiable from a mark scheme by construction; their stems live in
    the question paper (D3.7's wall, the same one P4.1's stem extractor exists
    to climb). The reachable population is the 809 non-MCQ nodes.
    """
    labels: dict[str, str] = {}

    def visit(question: Question, inherited: str | None) -> None:
        match = classify(_subtree_text(question), taxonomy)
        label = match.label if match is not None and is_writable(match) else inherited
        if label is not None:
            # First occurrence wins, mirroring ``get_question_by_id``'s
            # depth-first "first match" semantics on duplicated ids.
            labels.setdefault(question.id, label)
        for part in question.parts or []:
            visit(part, label)

    for question in mark_scheme.questions:
        visit(question, None)
    return labels


def _subtree_text(question: Question) -> str:
    """:func:`_classification_text` for ``question`` and all of its parts."""
    texts = [_classification_text(question)]
    texts.extend(_subtree_text(part) for part in question.parts or [])
    return "\n".join(text for text in texts if text)


def _classification_text(question: Question) -> str:
    """Everything a mark-scheme ``Question`` carries that signals its topic.

    Mirrors :func:`~lemely.db.question_bank_repo.classification_text`'s shape
    for the marking side's own source data. A mark scheme has no question
    stem or MCQ option text — those live in the question paper, which
    :func:`fill_correction_topics` never has access to — so the signal here is
    the mark-scheme's own prose: the command word, marking guidance, examiner
    notes, point-based mark points, indicative-content points, and
    levels-based descriptor text.
    """
    parts: list[str] = []
    if question.question_command:
        parts.append(question.question_command)
    if question.marking_guidance:
        parts.append(question.marking_guidance)
    if question.notes:
        parts.append(question.notes)
    parts.extend(point.point for point in question.answer_points)
    for content_point in question.indicative_content or []:
        parts.append(content_point.point)
    for level in question.level_descriptors or []:
        parts.extend(descriptor.text for descriptor in level.descriptors)
    return "\n".join(p for p in parts if p)


__all__ = [
    "REVIEW_CONFIDENCE_THRESHOLD",
    "RUN_SUPERSEDED_MESSAGE",
    "AttemptRepository",
    "RunSupersededError",
    "UploadDeletedError",
    "fill_correction_topics",
    "grants_self_mark_authority",
    "is_marking_low_confidence",
    "self_review_withheld",
    "self_review_withheld_ids",
]
