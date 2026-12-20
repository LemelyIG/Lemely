#!/usr/bin/env python3
"""Shared multi-role seed fixture for E2E/audit harnesses (P3.10 chunks a/e1).

Seeds the **live local Supabase stack** (real GoTrue + real Postgres, wired
through the exact same singletons ``lemely.web.deps`` hands the FastAPI app —
:class:`~lemely.auth.service.AuthService`, :class:`~lemely.db.class_repo.ClassService`,
:class:`~lemely.db.attempt_repo.AttemptRepository`,
:class:`~lemely.db.parent_repo.ParentLinkService`) with every account and
scenario the Playwright/Puppeteer harnesses need across all 5 roles:

* a **teacher** owning two classes (see ``belowTarget`` below for why the
  second one exists),
* a **roster** of 3 students in the first class covering two of the three
  at-risk rules plus a healthy control:
    - ``declining``  — 3 past-paper attempts, strictly decreasing, >=5pp drop
      (D3.3 rule 1). All 3 are the **same subject** deliberately: rule 1 reads
      the last 3 grade-bearing records across ALL subjects, so a second
      subject interleaved into this run would stop the flag firing.
    - ``inactive``   — 1 past-paper attempt recorded >=14 days ago (rule 3).
    - ``control``    — 3 past-paper attempts, not declining, all recent.
      Must NOT be flagged by any rule.
* (P4.11 chunk D) a ``belowTarget`` student exercising **rule 2** ("predicted
  >= 2 grades below target", D3.3). This rule was un-seedable in Phase 3 —
  there was no target-grade column until Phase 4's onboarding questionnaire
  shipped ``student_subject_enrolments.target_grade`` (P4.3, D4.5) — so the
  seed described it instead of pinning it. It is now real: one recent
  past-paper attempt graded ``D`` against a target of ``A``, three ladder
  positions apart on ``GRADE_ORDER``, which is >= the rule's 2-position gap.
  Nothing is faked; the flag comes out of the unmodified ``assess_at_risk``.
  **The account sits in its own second class**, not in the roster above, and
  that placement is load-bearing rather than cosmetic: every class-scoped
  number in ``web/e2e/teacher-journey.spec.ts`` (3 students, 69% average mark,
  2 at risk) is derived from exactly the three-student roster, so a fourth
  grade-bearing student enrolled there would move all three. ``GET
  /api/teacher/at-risk`` is scoped across *all* the caller's classes
  (``teacher.py``'s ``list_classes`` + per-class roster), so a second class
  still makes the student visible to T-06 while leaving the first class's
  derived figures untouched.
* a standalone **student** (``correctedPaper``, not enrolled in the class)
  with one persisted past-paper attempt, so grade/percentage surfaces on the
  student portal are non-empty without entangling the at-risk assertions.
* a **parent**, an ordinary email/password account
  (:meth:`~lemely.auth.service.AuthService.signup` with ``role=Role.parent``,
  ``email_verified=True`` — a real invite redemption verifies the parent's
  address before the account exists at all, spec §2, so this seed's account
  matches that shape rather than the unverified default every other role
  here signs up with) linked to the ``declining`` student through
  :meth:`~lemely.db.parent_repo.ParentLinkService.link_in_session` — the same
  method a redeemed invite's server call uses (spec §3), called here inside
  this script's own single-purpose transaction since there is no invite
  redemption in the loop to piggyback on. The ``declining`` student's reusable
  parent code (:meth:`~lemely.db.invite_repo.InviteService.get_or_create_parent_code`)
  is minted and emitted too, as is the ``inviteOnly`` student's (a student with
  no linked parent): ``web/e2e/parent-journey.spec.ts`` drives the real
  join-by-code flow through the ``inviteOnly`` code, so the seeded parent is
  never told that another parent was added to its child.
* a **school_admin**, minted directly via :meth:`AuthService.signup` (self-
  service signup is student-only; teacher/school_admin only ever come from a
  direct service call — this is what P3.7 chunk d did).
* (P3.10 chunk e1) a **review-queue item** (T-08): the ``inactive`` student's
  own single attempt is persisted deliberately LOW-confidence instead of
  HIGH — same score/date/subject as always, so at-risk rule 2 and every
  Playwright-pinned roster number are untouched — which makes
  :meth:`~lemely.db.attempt_repo.AttemptRepository._persist`'s real fan-out
  queue it for review, through the same single writer every attempt in this
  script goes through. Never a hand-inserted ``review_queue`` row.
* (task #67) a SECOND review-queue item, on its own dedicated student/class,
  carrying a mark scheme but neither a verdict nor a rationale on any point —
  the legacy shape ``MarkerVerdicts``' section-suppression guard exists to
  hide (``web/src/portals/teacher/screens/ReviewItem.tsx``), and the only
  shape production sees today. See ``legacy_review_scheme()`` and
  ``reviewItem.legacyItemId``/``legacyAttemptId`` below.
* (final review) a THIRD review-queue item, on its own dedicated
  student/class, carrying a mark scheme and a marker's ``rationale``
  (``point_notes``) but no ``verdict`` on any point — the shape production
  ships whenever a marker writes a note without ``equivalence_gate`` on, and
  the shape ``MarkerVerdicts``' guard was widened
  (``p.verdict !== null || p.rationale``) to keep visible. See
  ``rationale_only_review_scheme()`` and
  ``reviewItem.rationaleOnlyItemId``/``rationaleOnlyAttemptId`` below.
* (P3.10 chunk e1) a **quiz** (T-09/T-10): 5 MCQ ``question_bank`` rows
  (:func:`build_quiz_bank_questions`, D3.7's empty-bank workaround), built
  into a quiz, assigned to the seeded class, and submitted — every answer
  deliberately wrong (:func:`wrong_mcq_answer`; see its docstring for the
  plagiarism-false-positive defect this sidesteps) — by the ``control``
  student, then marked through :class:`~lemely.db.quiz_marking_repo.QuizMarkingService`'s
  real, unmodified path. All-MCQ means :func:`~lemely.core.correction.correct_paper`
  takes its deterministic branch and never touches Gemini — see "Zero Gemini
  calls" below.
* (P3.10 chunk e1) two **genuinely empty** accounts for the ``empty``-state
  screenshot captures: a second teacher with no classes at all, and a second
  parent (its own email/password signup, exactly like the linked parent
  above) never linked to any child.

Every scenario/corrected-paper attempt is persisted as ``origin=past_paper``
(D3.9): every grade/percentage/paper claim in this codebase filters on
grade-bearing origin, so a quiz attempt would silently fail to back any of
these scenarios. The seeded quiz submission is the one deliberate exception —
it is ``origin=quiz`` by construction (via ``persist_quiz_correction``) and is
excluded from those same claims, which is exactly why it is attached to the
``control`` student rather than a new roster entry: it cannot change a single
number ``teacher-journey.spec.ts`` already pins (3 students, 69% average
mark, 2 at-risk).

**Zero Gemini calls, by construction.** Every seeded question is MCQ, so
:func:`~lemely.core.correction.correct_paper` never builds an ``AICorrector``
call, and ``apply_integrity_checks``'s only remaining check (plagiarism,
since F4 removed the Gemini-backed AI-generated-answer detector) runs pure
``difflib`` — the Gemini client's lazy ``_client`` property is never touched,
so no API key is required and no request reaches the network. Verified
against the live stack's real cost ledger before/after a seed run, not
merely asserted (see the P3.10 chunk e1 report).

Idempotent-friendly: every email (including both parents') is namespaced under
a per-run ``runTag`` (default: 12 random hex chars), so repeated runs never
collide. Reruns do not delete previous runs' rows — there is no teardown
here, by design (this is a seed script, not a fixture cleaner).

Output contract
----------------
A single JSON object, written to stdout (nothing else touches stdout — all
progress goes to stderr) and, when ``--json-out`` is given, also to that
path::

    {
      "runTag": "a1b2c3d4e5f6",
      "generatedAt": "2026-08-07T12:00:00+00:00",
      "teacher": {"userId": "...", "email": "...", "password": "...",
                  "accessToken": "..."},
      "schoolAdmin": {"userId": "...", "email": "...", "password": "...",
                      "accessToken": "..."},
      "class": {"classId": "...", "name": "...", "joinCode": "ABC123"},
      "students": {
        "declining": {"userId": "...", "email": "...", "password": "...",
                      "displayName": "...", "accessToken": "...",
                      "expectedAtRiskReasons": ["declining_trend"],
                      "parentInviteCode": "ABC123"},
        "inviteOnly": {"userId": "...", "email": "...", "password": "...",
                       "displayName": "...", "accessToken": "...",
                       "parentInviteCode": "ABC123"},
        "inactive":  {..., "expectedAtRiskReasons": ["inactive"]},
        "control":   {..., "expectedAtRiskReasons": []},
        "correctedPaper": {..., "expectedAtRiskReasons": [],
                            "correctedPaperId": "<attempt uuid>"},
        "belowTarget": {..., "expectedAtRiskReasons": ["below_target"],
                        "targetGrade": "A", "predictedGrade": "D",
                        "positionsBelow": 3,
                        "classId": "...", "className": "..."}
      },
      "parent": {"userId": "...", "email": "...", "password": "...",
                 "accessToken": "...", "linkedStudent": "declining"},
      "reviewItem": {"itemId": "<review_queue.id>", "attemptId": "<attempt uuid>",
                     "studentKey": "inactive",
                     "legacyItemId": "<review_queue.id>", "legacyAttemptId": "<attempt uuid>",
                     "rationaleOnlyItemId": "<review_queue.id>",
                     "rationaleOnlyAttemptId": "<attempt uuid>"},
      "quiz": {"quizId": "...", "assignmentId": "...", "submissionId": "...",
               "submittedBy": "control", "status": "marked"},
      "emptyTeacher": {"userId": "...", "email": "...", "password": "...",
                        "displayName": "...", "accessToken": "..."},
      "emptyParent": {"userId": "...", "email": "...", "password": "...",
                      "accessToken": "..."},
      "placement": {
        "subjectCode": "0625",
        "paperNumber": 2,
        "bankQuestionCount": 24,
        "students": {
          "unonboarded": {"userId": "...", "email": "...", "password": "...",
                          "displayName": "...", "accessToken": "..."},
          "available":   {..., },
          "inProgress":  {..., "quizId": "...", "assignmentId": "...",
                          "questionCount": 7},
          "completed":   {..., "quizId": "...", "assignmentId": "...",
                          "submissionId": "...", "awardedMarks": 12,
                          "maximumMarks": 14}
        }
      },
      "practice": {
        "subjectCode": "0625",
        "students": {
          "active":  {..., "unsubmittedAssignmentId": "...",
                      "markingAssignmentId": "...", "markedAssignmentId": "...",
                      "deckId": "..."},
          "settled": {..., "deckId": "..."},
          "bare":    {...}
        }
      },
      "studyPlan": {
        "subjectCode": "0625",
        "activeSessionId": "...", "activeSessionTopic": "1.2 Motion",
        "activeSessionCount": 3, "completedSessionCount": 3
      }
    }

The four S-24/S-25 states are carried by accounts documented above rather than
by ``studyPlan`` keys: ``practice.students.active`` holds the populated week,
``practice.students.settled`` the persisted ``no_signal`` refusal,
``practice.students.bare`` the ungenerated week, and
``placement.students.completed`` the fully-completed one.
``activeSessionId`` exists because S-25's route needs a real session id and no
other key carries one.

``expectedAtRiskReasons`` values are :class:`~lemely.core.at_risk.AtRiskReason`
string values — later chunks assert ``GET /api/teacher/at-risk`` (or
``assess_at_risk`` directly) reproduces exactly these reasons per student, and
nothing for ``control``/``correctedPaper``.

``reviewItem``/``quiz``/``emptyTeacher``/``emptyParent`` (P3.10 chunk e1) are
purely additive — every key documented above them is unchanged since chunk a.
``quiz.status`` is ``"marked"`` on a successful run; see :func:`seed`'s
marking-failure branch for the (not expected, never faked) alternative.

``placement`` (P4.8 chunk C) is additive on top of those. Its four student
accounts are deliberately distinct (never one account reused across states)
because :meth:`~lemely.db.placement_repo.PlacementService.availability`
excludes a student's own prior placement questions for the same subject
(D4.6 §4) — reusing one would report the pool exhausted on the very screen
meant to show it available:

* ``unonboarded`` — signed up, no profile, no enrolment: S-01/S-02's genuine
  first-run state.
* ``available`` — onboarded and enrolled in 0625, no placement taken yet:
  S-03 renders ``available``. Calling
  ``PlacementService.availability(userId, "0580")`` or ``"0606"`` for this
  (or any placement) account still returns ``no_questions`` — those subjects
  have zero ingested questions, an honest refusal this seed does not paper
  over.
* ``inProgress`` — a placement created (``PlacementService.create``) but
  never submitted: S-04 has a real ``assignmentId`` with zero submitted
  answers.
* ``completed`` — a placement created, taken (first answer deliberately
  wrong so a real ``WeaknessRecord`` exists), submitted, and marked through
  the unmodified quiz-taking/marking repos: S-05 has a real
  ``awardedMarks``/``maximumMarks`` produced by the marking engine, never a
  hand-inserted mark.

All three onboarded accounts have their ``student_enrolment_papers`` pinned to
0625 **Paper 2**, which is what keeps the assembled placement drawn purely from
this seed's own 24 synthetic MCQ rows. That is load-bearing, not cosmetic: it
is what makes the run deterministic, keeps every question on the deterministic
MCQ marking path, and holds this script's Gemini spend at **$0.00**. See
:data:`PLACEMENT_PAPER_NUMBER` for the measured failure it fixes, and
:func:`placement_answer_key` for the per-run guard that re-checks it instead of
assuming it.

The ``questionCount``/``awardedMarks``/``maximumMarks`` figures shown above are
the measured result of a real run against the live stack (7 questions x 2 marks,
one deliberate mistake), not a target. Placement assembles **7** questions here
rather than the 9-10 the real 0625 corpus yields because Paper 2's transcribed
rate (45 min / 40 marks) is slower per mark than Paper 4's (75 / 80), so the
same ~15-minute target buys fewer 2-mark questions. That is above
``lemely.core.placement.MIN_QUESTIONS`` and spans all four
:data:`PLACEMENT_TOPICS`; a change that drops it below the floor should be
treated as a regression in this seed, not as a new baseline to write down.

``practice`` (P4.9 chunk C) is additive on top of all of the above, backing
S-20/S-21 (practice) and S-22/S-23 (flashcards). Unlike ``placement`` it
needs no new bank — it draws from the exact same hermetic 0625 Paper 2 pool
:data:`PLACEMENT_PAPER_NUMBER` already seeded. Three accounts, not four,
because the trap here is different from placement's: a student with
recorded weaknesses cannot also demonstrate the honest ``no_weaknesses``
refusal, and a student with cards due today cannot also demonstrate
flashcards' "nothing due today" — so no account wears two hats:

* ``active`` — onboarded, enrolled in 0625 (papers pinned to
  :data:`PLACEMENT_PAPER_NUMBER`), with three practice sets covering S-21's
  three submission states plus one manual flashcard deck due now:

  - a **marked** set (one deliberately wrong answer, then submitted and
    marked through the unmodified quiz-taking/marking repos) — S-21's
    ``marked`` capture, and the same trick :data:`PLACEMENT_MCQ_ANSWER`'s
    placement ``completed`` account uses to produce a real
    ``WeaknessRecord``, which is what S-20's weak-topic prefill needs.
  - an **unsubmitted** set (created, never touched) — S-21's working view
    and its ``not_submitted`` result.
  - a **submitted-but-unmarked** set (answered and submitted, but
    :meth:`~lemely.db.quiz_marking_repo.QuizMarkingService.mark_submission`
    deliberately never called) — S-21's ``marking`` state. Seedable at all
    only because :meth:`~lemely.db.quiz_taking_repo.QuizTakingService.submit`
    does not mark; the real HTTP route marks on a background thread, which
    is a race this direct service call sidesteps.
* ``settled`` — onboarded, enrolled in 0625, one manual deck whose every
  card has been reviewed :attr:`~lemely.db.models.flashcards.ReviewGrade.good`
  through :meth:`~lemely.db.flashcard_repo.FlashcardService.record_review` —
  a real SM-2 scheduler outcome that pushes ``due_at`` into the future,
  never a hand-written date. :func:`seed` asserts
  :meth:`~lemely.db.flashcard_repo.FlashcardService.due_session` reports zero
  due and a real ``next_due_at`` immediately afterward. S-22/S-23's "nothing
  due today".
* ``bare`` — onboarded, enrolled in 0625, and nothing else: no weakness
  rows, no decks. S-20's honest ``no_weaknesses`` refusal, S-22's genuinely
  empty deck list, and S-22's weakness-generate 409 (free — ``generate_deck``
  resolves the topic, and raises, before ever calling the generator).

``tutoring`` (tutoring marketplace, T29) is additive on top of all of the
above and is written by :func:`seed_tutoring_fixture`; its pure inputs
(:data:`TUTORING_SUFFICIENT_COHORT`, :data:`TUTORING_INSUFFICIENT_COHORT`,
:data:`TUTORING_BOOKING_PLAN`) are tested without a database:

* ``tutors.sufficient`` -- listed and indexable, with five past students whose
  windows have closed and exact-boundary grades, so its outcome figure shows;
  ``tutors.insufficient`` -- listed, opted out of indexing, three past
  students, so its figure stays hidden; ``tutors.draft`` -- a complete draft
  the tutor can submit. All three are verified teacher accounts.
* ``student`` -- the booking student (verified, safety notice acknowledged)
  with one booking in every effective state with the sufficient tutor
  (``bookings``), a live grant to revoke (``grants.revocable``) and the
  reporter of ``reports``. ``discover.student`` and ``discover.rival`` are
  fresh verified students with nothing booked, for the discovery and
  double-booking journeys.
* ``bookings.child`` -- the seeded parent's child (``students.declining``):
  a request the child made, a parent-booked accepted session and a
  parent-booked session awaiting its outcome. ``grants.live`` is the child's
  live grant to the sufficient tutor with ``accessLogCount`` audit rows and
  ``grants.ended`` an ended one to the other tutor.
* ``reports.openSafety`` is the one open ``safety_concern`` (on
  ``bookings.completed``, notes frozen) and ``reports.resolved`` a dismissed
  one; ``platformAdmin`` is the account that resolved it. ``outcomes`` is what
  each tutor's figure must read, computed by ``core.tutor_outcomes``.

Usage::

    python scripts/seed_e2e.py [--json-out PATH] [--run-tag TAG]

Requires the local Supabase stack up (``supabase status``) and
``lemely.toml``/env configured exactly as the real app needs (no Gemini key
required — nothing here touches Gemini). The two per-stack secrets
(``LEMELY_SUPABASE__SERVICE_ROLE_KEY``/``__ANON_KEY``) do NOT need exporting:
:func:`ensure_supabase_env` reads them from ``supabase status -o json`` when
absent, so this runs bare from any shell. An exported value still wins.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa
from sqlalchemy import delete as sa_delete

from lemely.core.analytics import summarize_weaknesses
from lemely.core.at_risk import AtRiskReason
from lemely.core.booking import AvailabilityRule
from lemely.core.history import PaperRecord
from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    PaperType,
    SchemeFormat,
)
from lemely.core.loose_schemas import Question as SchemeQuestion
from lemely.core.loose_schemas import QuestionType as SchemeQuestionType
from lemely.core.loose_schemas import SessionMonth as LooseSessionMonth
from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    GradePrediction,
    PointVerdict,
    SourceBox,
    WeaknessReport,
)
from lemely.core.tutor_directory import public_name
from lemely.core.tutor_outcomes import (
    CohortMember,
    GradeObservation,
    is_member_eligible,
    outcome_for_subject,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models import PlanTier, Subscription
from lemely.db.models.academic import Subject
from lemely.db.models.attempts import Upload
from lemely.db.models.billing import PlanAudience
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import (
    BookingParty,
    BookingState,
    DifficultySource,
    PlanInterval,
    QuestionSource,
    QuizQuestionStatus,
    ReportReason,
    ReportResolution,
    ReportTargetType,
    Role,
    SubscriptionStatus,
    TutorAccessAction,
    TutoringMode,
    UploadStatus,
    XpSource,
)
from lemely.db.models.flashcards import DeckOrigin, ReviewGrade
from lemely.db.models.quizzes import QuestionBank
from lemely.db.models.tutoring import (
    StudentTutoringPreferences,
    TutorAccessAudit,
    TutorBooking,
    TutorBookingNote,
)
from lemely.db.models.users import Device, User
from lemely.db.practice_repo import PracticeRequest
from lemely.db.question_bank_repo import NewBankQuestion
from lemely.db.session import get_sessionmaker
from lemely.db.tutor_approval_repo import TutorApprovalRepository
from lemely.db.tutor_grant_repo import TutorGrantRepository
from lemely.db.tutor_outcomes_repo import TutorOutcomesRepository
from lemely.db.tutor_profile_repo import ProfileChanges, ProfileFields, TutorProfileRepository
from lemely.db.tutor_review_repo import TutorReviewRepository, text_revision
from lemely.db.tutoring_reports_repo import Reporter, TutoringReportsRepository
from lemely.runtime.supabase_env import ensure_supabase_env
from lemely.web import deps

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session, sessionmaker
    from sqlalchemy.sql.dml import ReturningDelete

    from lemely.auth.service import AuthResult
    from lemely.core.booking import BookingStateLit
    from lemely.core.difficulty import Band
    from lemely.core.tutor_outcomes import SubjectOutcome
    from lemely.db.class_repo import ClassService
    from lemely.db.review_repo import ReviewService
    from lemely.db.student_profile_repo import StudentProfileService

# ---------------------------------------------------------------------------
# Scenario constants — the single source of truth for both the real seed and
# the pure unit tests that prove each scenario fires without touching
# Postgres (see tests/test_seed_e2e.py). Do not fork these.
# ---------------------------------------------------------------------------

#: Deliberately one subject for the whole module: rule 1 (declining trend)
#: reads the last 3 grade-bearing records across ALL subjects, so a second
#: subject's paper interleaved into the declining run would stop it firing.
SUBJECT_CODE = "0625"

#: (percentage, grade) pairs, oldest attempt first. Strictly decreasing with
#: a 27pp total drop — comfortably clears the 5pp floor (D3.3 rule 1).
DECLINING_SCORES: list[tuple[float, str]] = [(82.0, "A"), (68.0, "C"), (55.0, "D")]
#: Days before "now" each declining attempt was recorded, oldest first.
DECLINING_DAYS_AGO: list[int] = [6, 3, 1]

#: Improving, not declining — must never fire rule 1.
CONTROL_SCORES: list[tuple[float, str]] = [(55.0, "D"), (65.0, "C"), (78.0, "B")]
CONTROL_DAYS_AGO: list[int] = [6, 3, 1]

#: A single attempt, recorded well past the 14-day inactivity threshold.
INACTIVE_SCORE: tuple[float, str] = (75.0, "B")
INACTIVE_DAYS_AGO = 20

#: The standalone student's one corrected paper (grade/percentage surfaces).
CORRECTED_SCORE: tuple[float, str] = (88.0, "A")
CORRECTED_DAYS_AGO = 1

# --- P4.11 chunk D: at-risk rule 2 ("predicted >= 2 grades below target") ---
# Deliberately ONE attempt, not three: rule 1 needs a 3-record window, so a
# single record cannot fire it and this account's flag list stays exactly
# ``["below_target"]``. Deliberately RECENT, so rule 3 (>=14 days) cannot fire
# either — including in `at-risk-flags.spec.ts`'s one exhaustive assertion,
# `?reason=inactive` -> exactly `[inactive.userId]`, which this account must
# not join.
#: One recent past-paper attempt graded ``D``…
BELOW_TARGET_SCORE: tuple[float, str] = (52.0, "D")
BELOW_TARGET_DAYS_AGO = 1
#: …against this target on ``lemely.core.history.GRADE_ORDER``
#: (``["A*", "A", "B", "C", "D", "E", "F", "G", "U"]``). ``D`` is index 4, ``A`` index 1,
#: so the gap is 3 positions — clear of ``_TARGET_GAP_POSITIONS`` (2) rather
#: than sitting exactly on it, which keeps the fixture from silently going
#: not-fired if that threshold is ever nudged. The subject is
#: :data:`SUBJECT_CODE`, matching the attempt's own metadata: `assess_at_risk`
#: resolves the target for the subject of the *latest grade-bearing record*
#: only, so a target keyed on any other subject yields ``NOT_EVALUABLE`` and
#: the seed would fail silently as an unflagged student.
BELOW_TARGET_GRADE = "A"
#: The expected gap, asserted rather than recomputed by the consuming spec.
BELOW_TARGET_POSITIONS_BELOW = 3

EMAIL_DOMAIN = "e2e.lemely.local"

# ---------------------------------------------------------------------------
# P3.10 chunk e1 additions: a review-queue item (T-08), a quiz + assignment +
# marked submission (T-09/T-10), and two genuinely-empty accounts. See this
# module's docstring for the full contract these additions extend.
# ---------------------------------------------------------------------------

#: Below `lemely.core.schemas.REVIEW_CONFIDENCE_THRESHOLD` (0.90) — the ONE
#: thing that makes `AttemptRepository._persist`'s real fan-out queue this
#: question for review (`qr.confidence_score < REVIEW_CONFIDENCE_THRESHOLD`),
#: never a hand-inserted `review_queue` row. Deliberately reused on the
#: `inactive` student's own single attempt (same score/date/subject as
#: `INACTIVE_SCORE`/`inactive_recorded_at`) rather than a new attempt or a new
#: student: `assess_at_risk` never reads confidence at all, so this cannot
#: change `expectedAtRiskReasons`, and the Playwright suite's hardcoded roster
#: numbers (teacher-journey.spec.ts: 3 students, 69% average, 2 at-risk) never
#: see a 4th enrolled student or a 4th grade-bearing attempt.
REVIEW_ITEM_CONFIDENCE_SCORE = 0.55

#: Task #66: `matched_point_ids` for the review-queue item's own question,
#: paired with `review_item_point_verdicts()` below -- only `p1`'s verdict is
#: `"awarded"`, so this is the one list both `derive_point_rows`'s `awarded`
#: column and `_awarded_from_verdicts`'s real-pipeline invariant agree on
#: (`derive_point_rows`'s `awarded` comes from `matched_point_ids`, never from
#: `verdict`, so the two are supplied separately here and must be kept in
#: step by hand).
REVIEW_ITEM_MATCHED_POINT_IDS = ["p1"]

#: Task #72: the review-queue item's own question also carries a persisted
#: `source_box`, so `web/e2e/teacher-review.spec.ts` has a real crop to load.
#: `[ymin, xmin, ymax, xmax]`, 0-1000 scale (`SourceBox`'s own doc) -- well
#: inside a single page, not near an edge, so `crop_and_upscale`'s 8% padding
#: never clips against the page bounds.
REVIEW_ITEM_SOURCE_BOX = SourceBox(page=0, box=[100, 100, 400, 400])


#: Box fill colour per `review_item_source_scan` variant, drawn EXACTLY
#: box-aligned to `REVIEW_ITEM_SOURCE_BOX` (never a whole-page fill -- see
#: that function's own doc for why a whole-page fill cannot prove the crop
#: route cropped the right region at all). Two boxed items (the `inactive`
#: student's, and the rationale-only student's, both below) need to be
#: tellable apart by their rendered crop alone, for the C1 navigation test
#: (`web/e2e/teacher-review.spec.ts`): open boxed item A, boxed item B, back
#: to A, assert the crop shown is A's colour, never B's.
_REVIEW_ITEM_SCAN_BOX_FILL: dict[str, tuple[int, int, int]] = {
    "a": (255, 0, 0),  # red
    "b": (0, 200, 0),  # green
}

#: A scheme similar to `tests/test_web_review.py`'s `_synthetic_scan`, not the
#: same one (that test draws a small rectangle well outside the box; this seed
#: fills the whole page background): a colour OUTSIDE the box, distinct from
#: either variant's box colour, so a crop of the wrong region (or the whole
#: uncropped page) reads as neither pure red nor pure green -- it is a mix of
#: this and the box colour, or this alone.
_REVIEW_ITEM_SCAN_OUTSIDE_FILL: tuple[int, int, int] = (0, 0, 255)  # blue


def _fill(rgb: tuple[int, int, int]) -> list[float]:
    """`draw_rect(fill=...)` wants 0-1 floats; `rgb` is documented in 0-255."""
    return [channel / 255 for channel in rgb]


def review_item_source_scan(variant: str = "a") -> bytes:
    """A one-page PDF standing in for a boxed review item's scan.

    Only `GET /teacher/review/{itemId}/crop` (task #71) ever opens this file:
    it renders page 0 with PyMuPDF and crops `REVIEW_ITEM_SOURCE_BOX` out of
    it. A whole-page-uniform fill (this function's first version) cannot
    prove that happened correctly: `naturalWidth > 0` passes identically for
    the right region, the wrong region, the wrong page, and a blank image of
    the right size, since every one of those renders SOME PNG the browser can
    decode. So the fill is box-ALIGNED, not page-uniform: a colour EXACTLY at
    `REVIEW_ITEM_SOURCE_BOX`'s coordinates (`_REVIEW_ITEM_SCAN_BOX_FILL`),
    a DIFFERENT colour everywhere else (`_REVIEW_ITEM_SCAN_OUTSIDE_FILL`) --
    the same scheme `tests/test_web_review.py`'s `_synthetic_scan` already
    uses for exactly this reason. A correctly-cropped, correctly-padded
    region samples as the box colour at its centre; the wrong region, the
    whole page, or a blank image do not.

    The label text sits at the bottom of the page (`y=800` on an 842pt-tall
    page), well clear of `REVIEW_ITEM_SOURCE_BOX`'s `[100, 100, 400, 400]`
    (0-1000 scale, so roughly the page's own top-left third) -- it labels the
    page for anyone opening the PDF directly, and must never fall inside the
    box itself, which needs to stay a pure, unbroken fill for the pixel
    sample above to be deterministic.

    **This repository is public and this is the seed everyone runs.** The
    page is generated colour blocks plus machine-set label text, not a
    render of anything resembling handwriting on a real script -- no
    scanned-paper texture, no simulated ruled lines, nothing a screenshot of
    this fixture could be mistaken for a student's actual work. Team-lead
    review of task #72's seed extension named this explicitly: synthetic
    shapes are fine, anything incidentally script-like is not.
    """
    import pymupdf

    doc = pymupdf.open()
    try:
        page = doc.new_page(width=595, height=842)  # A4 at 72 dpi
        page.draw_rect(page.rect, color=None, fill=_fill(_REVIEW_ITEM_SCAN_OUTSIDE_FILL))
        ymin, xmin, ymax, xmax = REVIEW_ITEM_SOURCE_BOX.box
        page.draw_rect(
            pymupdf.Rect(
                xmin / 1000 * page.rect.width,
                ymin / 1000 * page.rect.height,
                xmax / 1000 * page.rect.width,
                ymax / 1000 * page.rect.height,
            ),
            color=None,
            fill=_fill(_REVIEW_ITEM_SCAN_BOX_FILL[variant]),
        )
        page.insert_text(
            (40, 800),
            f"SEED FIXTURE {variant.upper()} -- NOT A REAL SCAN",
            fontsize=14,
            color=(1, 1, 1),
        )
        return doc.tobytes()
    finally:
        doc.close()


def review_item_scheme() -> MarkScheme:
    """The point-based scheme behind the review-queue item's own question (T-08).

    The reviewed question has three independent points, one mark each -- deliberately not the same
    scheme object as :func:`self_review_scheme` (a different question, a
    different student's attempt, and a different paper number): confusing
    the two would mean a Playwright spec against ``/teacher/review`` and one
    against the self-review panel could pass against each other's fixture by
    accident.
    """
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code=SUBJECT_CODE,
            paper_number=1,
            paper_variant=1,
            session_month=LooseSessionMonth.MAY_JUNE,
            session_year=2024,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=12,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            SchemeQuestion(
                id="1",
                marks=3,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="Correct method shown", marks=1),
                    AnswerPoint(id="p2", point="Correct substitution", marks=1),
                    AnswerPoint(id="p3", point="Final answer to correct precision", marks=1),
                ],
            ),
            SchemeQuestion(
                id="2",
                marks=9,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="Correct working", marks=8),
                    AnswerPoint(id="p2", point="Correct units", marks=1),
                ],
            ),
        ],
    )


def inactive_review_report() -> AccuracyReport:
    """Three verdicts on question 1; question 2 keeps the paper at the roster's 75%."""
    return accuracy_report_for_score(
        INACTIVE_SCORE,
        paper_number=1,
        confidence=ConfidenceBand.LOW,
        confidence_score=REVIEW_ITEM_CONFIDENCE_SCORE,
        needs_teacher_review=True,
        matched_point_ids=REVIEW_ITEM_MATCHED_POINT_IDS,
        point_verdicts=review_item_point_verdicts(),
        source_box=REVIEW_ITEM_SOURCE_BOX,
        extra_question=CorrectedQuestion(
            question_id="2",
            awarded_marks=8,
            maximum_marks=9,
            confidence=ConfidenceBand.HIGH,
            confidence_score=1.0,
            needs_teacher_review=False,
            marker_source="deterministic",
            matched_point_ids=["p1"],
        ),
    )


def review_item_point_verdicts() -> list[PointVerdict]:
    """All three I6 verdicts (US-013) on the review-queue item's one question.

    Exactly what T-08's review-queue row needed and never had before task
    #66: a first Playwright spec against ``/teacher/review`` (task #7) can
    now assert the "Marker's per-point verdicts" section renders one chip per
    verdict, a quoted evidence span on ``p1``, and an ECF chip on ``p3``
    (``web/src/portals/teacher/screens/ReviewItem.tsx``'s ``POINT_VERDICT_LABEL``).
    """
    return [
        PointVerdict(
            point_id="p1",
            verdict="awarded",
            evidence_span="a = (v - u) / t = (20 - 0) / 4 = 5 m/s^2",
        ),
        PointVerdict(
            point_id="p2",
            verdict="withheld",
            note="No substitution shown",
        ),
        PointVerdict(
            point_id="p3",
            verdict="unverifiable",
            note="Carried forward from p2's substituted value; final figure illegible",
            ecf_applied=True,
        ),
    ]


# ---------------------------------------------------------------------------
# Task #67: a SECOND review-queue row, deliberately carrying NEITHER a verdict
# NOR a rationale on any point -- the legacy shape `MarkerVerdicts`' section
# guard exists to suppress (`web/src/portals/teacher/screens/ReviewItem.tsx`),
# and the ONLY shape production sees today (`equivalence_gate` defaults off).
# `review_item_scheme()`/`review_item_point_verdicts()` above cannot stand in
# for this: every point there carries a verdict. This is a separate student,
# in a separate (THIRD) class of the same teacher's -- never the roster class
# (`class_row`, whose 3-student/69%-average/2-at-risk figures
# `teacher-journey.spec.ts` hardcodes) and never the below-target class
# (`below_target_class_row`, whose own single-purpose docstring this would
# muddy) -- so this addition cannot move a number any existing spec asserts.
# ---------------------------------------------------------------------------

#: A recent, unremarkable single attempt -- recent so it can never fire the
#: inactive rule (>=14 days), and the student's only attempt so it can never
#: fire the declining-trend rule (needs 3). No target grade is ever set for
#: this student, so the below-target rule has nothing to evaluate either.
#: This account is intentionally NOT exposed under the contract's `students`
#: key -- nothing needs to log in as it, only to read the review-queue row
#: its attempt produced.
LEGACY_REVIEW_SCORE: tuple[float, str] = (60.0, "C")
LEGACY_REVIEW_DAYS_AGO = 1

#: Below `REVIEW_CONFIDENCE_THRESHOLD` (0.90), same as `REVIEW_ITEM_CONFIDENCE_SCORE`
#: -- the one thing that makes this attempt's real fan-out queue it for review.
LEGACY_REVIEW_CONFIDENCE_SCORE = 0.5


def legacy_review_scheme() -> MarkScheme:
    """A second, independent point-based scheme for the legacy review row.

    Deliberately its own question text -- distinct from `review_item_scheme()`
    -- so a Playwright spec that opened the wrong item id could never pass by
    accident against the other row's fixture. `accuracy_report_for_score` is
    called for this row with neither `matched_point_ids` nor `point_verdicts`
    (both default to empty) and no `point_notes` either, so
    `derive_point_rows` leaves every point's `verdict` AND `rationale` `None`
    -- an ordinary legacy shape (the marker returning no per-point
    commentary), not a contrived one.
    """
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code=SUBJECT_CODE,
            paper_number=1,
            paper_variant=1,
            session_month=LooseSessionMonth.MAY_JUNE,
            session_year=2024,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=2,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            SchemeQuestion(
                id="1",
                marks=2,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="States the correct formula", marks=1),
                    AnswerPoint(id="p2", point="Gives the answer to the correct unit", marks=1),
                ],
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Final-review coverage gap: a THIRD review-queue row, carrying a marker's
# per-point `rationale` (`point_notes`) but no `verdict` on any point --
# exactly the shape production ships today whenever a marker writes a note
# without `equivalence_gate` on. Neither `review_item_scheme()` (every point
# has a verdict) nor `legacy_review_scheme()` (no point has anything) can
# stand in for this: `MarkerVerdicts`' section guard
# (`web/src/portals/teacher/screens/ReviewItem.tsx`) was widened to
# `p.verdict !== null || p.rationale` specifically so a rationale-only point
# still renders, and that widening had no seeded row to prove it against
# until now. A separate (FOURTH) class of the same teacher's, like
# `legacy_review_class_row` -- never the roster class, the below-target
# class, or the legacy-review class -- so this addition cannot move a number
# any existing spec asserts.
# ---------------------------------------------------------------------------

#: A recent, unremarkable single attempt -- same reasoning as
#: `LEGACY_REVIEW_SCORE`: recent so the inactive rule can never fire, and the
#: student's only attempt so the declining-trend rule can never fire either.
RATIONALE_ONLY_REVIEW_SCORE: tuple[float, str] = (58.0, "D")
RATIONALE_ONLY_REVIEW_DAYS_AGO = 2

#: Below `REVIEW_CONFIDENCE_THRESHOLD` (0.90), same reasoning as
#: `REVIEW_ITEM_CONFIDENCE_SCORE`/`LEGACY_REVIEW_CONFIDENCE_SCORE` -- the one
#: thing that makes this attempt's real fan-out queue it for review.
RATIONALE_ONLY_REVIEW_CONFIDENCE_SCORE = 0.6

#: The marker's per-point note on `p1` only -- `p2` gets none, so this
#: fixture cannot be confused with one where every point carries commentary.
#: Hardcoded, verbatim, in `web/e2e/teacher-review.spec.ts` too (the two are
#: kept in lockstep by hand, same as every other seeded string this suite
#: asserts on).
RATIONALE_ONLY_REVIEW_NOTE = (
    "Working shown but the final line is illegible; benefit of the doubt given."
)


def rationale_only_review_recorded_at(now: datetime) -> datetime:
    """The single, deliberately RECENT timestamp for the rationale-only-review student.

    Recent, and this student's only attempt, so neither the inactive rule
    (>=14 days) nor the declining-trend rule (needs 3 records) can ever fire
    on it -- this account carries no `expectedAtRiskReasons` at all and is
    not exposed under the contract's `students` key, exactly like
    `legacy_review_recorded_at`'s account.
    """
    return now - timedelta(days=RATIONALE_ONLY_REVIEW_DAYS_AGO)


def rationale_only_review_scheme() -> MarkScheme:
    """A third, independent point-based scheme for the rationale-only review row.

    Deliberately its own question text -- distinct from `review_item_scheme()`
    and `legacy_review_scheme()` -- so a Playwright spec that opened the wrong
    item id could never pass by accident against another row's fixture.
    """
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code=SUBJECT_CODE,
            paper_number=1,
            paper_variant=1,
            session_month=LooseSessionMonth.MAY_JUNE,
            session_year=2024,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=2,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            SchemeQuestion(
                id="1",
                marks=2,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="Shows the correct working", marks=1),
                    AnswerPoint(
                        id="p2", point="States the final answer with correct unit", marks=1
                    ),
                ],
            ),
        ],
    )


def rationale_only_review_point_notes() -> dict[str, str]:
    """`point_notes` for the rationale-only review row.

    Passed to `accuracy_report_for_score` with neither `matched_point_ids`
    nor `point_verdicts` -- the whole point of this row is the legacy path
    (`equivalence_gate` off) where a marker's per-point note is the only
    thing ever recorded: `derive_point_rows` leaves `verdict` `None` on every
    point and falls back to `point_notes` for `rationale` (see that
    function's own docstring, the `pv is None` branch), exactly the shape
    `MarkerVerdicts`' widened guard exists to keep visible.
    """
    return {"p1": RATIONALE_ONLY_REVIEW_NOTE}


#: `allocate_difficulty(None, 5)` (`lemely.core.difficulty`) for an untargeted
#: quiz, worked out by hand: the balanced (0.2, 0.6, 0.2) mix * 5 questions =
#: (1.0, 3.0, 1.0) exactly, no remainder to break a tie over. If either of
#: these two constants changes, re-derive the allocation by hand again —
#: `generate_questions` treats a supply/allocation mismatch as an honest
#: shortfall, not an error, so a drift here would silently materialize fewer
#: than 5 questions rather than raising.
QUIZ_REQUESTED_COUNT = 5
QUIZ_BANK_BANDS: list[Band] = ["foundation", "standard", "standard", "standard", "challenge"]
#: One MCQ answer letter per bank row above, distinct only so a human
#: skimming the seeded bank can tell the rows apart — never read by the
#: allocator or the marker.
QUIZ_BANK_ANSWERS: list[str] = ["A", "B", "C", "D", "A"]

_MCQ_LETTERS: tuple[str, ...] = ("A", "B", "C", "D")


# ---------------------------------------------------------------------------
# P4.8 chunk C additions: a placement-eligible 0625 past-paper bank, plus four
# distinct student accounts covering S-01..S-05's real, un-faked states. See
# this module's docstring for the full contract these additions extend.
#
# **The trap this whole section exists to avoid (D4.6 §4):**
# ``PlacementService.availability`` excludes a student's OWN prior placement
# questions for the same subject from the eligible pool. Reusing one student
# for both "invite available" and "already completed a 0625 placement" would
# report the pool exhausted (``no_eligible_questions``) on the invite screen
# instead of ``available`` — so this seed uses four distinct student accounts,
# one per S-01..S-05 state, never one account wearing two hats.
# ---------------------------------------------------------------------------

#: Same subject as the at-risk roster (:data:`SUBJECT_CODE`) — reused rather
#: than restated, since both need a bank that already has a syllabus taxonomy
#: (:mod:`lemely.io.syllabus_topics`, backed by ``subject_topics``) and a
#: transcribed paper timing entry (:mod:`lemely.io.paper_timing`, backed by
#: ``syllabus_papers``).
PLACEMENT_SUBJECT_CODE = SUBJECT_CODE

#: 0625's real top-level syllabus labels (the ``subject_topics`` table), the
#: exact "<code> <name>" vocabulary D4.2's classifier writes — copied from
#: ``tests/test_placement_repo.py``'s viable-0625-bank fixture (its
#: ``_PHYSICS_TOPICS``) rather than invented, per this chunk's brief.
PLACEMENT_TOPICS: list[str] = [
    "1 Motion, forces and energy",
    "2 Thermal physics",
    "3 Waves",
    "4 Electricity and magnetism",
]

#: 0625 Paper 2 (Multiple Choice, Extended) — a real, non-practical paper
#: carried in the ``syllabus_papers`` table (45 min / 40 marks; Papers 5/6
#: are practical and excluded from placement by
#: :func:`~lemely.io.paper_timing.get_paper_timings`'s default).
#:
#: **Paper 2 is chosen to make this seed hermetic, and that is the whole
#: point — do not "restore" it to Paper 4.** An earlier revision used Paper 4
#: (copying ``tests/test_placement_repo.py``'s fixture) and was measured
#: against the live stack: the assembled placement drew **5 of its 8 questions
#: from the real ingested 0625 corpus**, not from this seed at all, because
#: ``PlacementService._load_candidates`` selects every ``source='past_paper'``
#: row for the subject and this dev database also holds P4.1's 273 real ones.
#: Two concrete failures followed, both invisible to the suite:
#:
#: 1. Three drawn questions were **theory** questions with no ``mcq_answer``,
#:    so marking routed them to the AI marker — **a live, billed Gemini call
#:    on every single seed run** (~$0.014 measured, against the hard $8 cap),
#:    and a hard dependency on a network and an API key in what must be an
#:    offline-reproducible seeding step.
#: 2. The uniform :data:`PLACEMENT_MCQ_ANSWER` was simply wrong for the drawn
#:    corpus questions, so the "one deliberate mistake" student scored
#:    **6/16 instead of the documented 14/16** and S-05 would have
#:    screenshotted a near-fail baseline built out of noise, with a weakness
#:    profile spread across topics the seed never intended to fail.
#:
#: Paper 2 has **zero** rows in the real corpus (measured: the ingested 0625
#: papers are 1, 3, 4, 5 and 6), so pinning both this bank and the seeded
#: students' ``student_enrolment_papers`` to Paper 2 narrows the eligible pool
#: to exactly this seed's own MCQ rows. Deterministic, all-MCQ, **$0.00**.
#: :func:`seed` additionally *verifies* that hermeticity per run rather than
#: trusting it — see the assembled-pool guard there, which fails loudly the
#: day someone ingests real Paper 2 questions.
PLACEMENT_PAPER_NUMBER = 2
PLACEMENT_PAPER_NUMBER_VARIANT = "21"


def build_placement_paper_stem(run_tag: str) -> str:
    """A per-run CAIE-shaped question-paper filename stem for 0625 Paper 2.

    Feeding this stem through ``source_question_id`` is what lets
    :meth:`~lemely.db.question_bank_repo.QuestionBankService.link_past_paper_rows`
    create the real ``Paper``/``Subject`` rows the placement loader joins
    against — never a hand-inserted ``papers`` row.

    **Why this is a function of ``run_tag`` rather than a constant.** A *fixed*
    stem would put every run's rows on one ``papers`` row; hashing ``run_tag``
    into the session-year digits (each character's ordinal mod 10, the same
    technique the retired phone-based fixtures used) usually mints a distinct
    one per run. The resulting year is filename shape only, never a claim
    about a real CAIE sitting — see
    :func:`build_placement_bank_questions` for why the question text itself is
    honestly synthetic regardless.

    **This function is NOT what makes a rerun safe, and an earlier version of
    this docstring wrongly claimed it was.** It reads only ``run_tag``'s first
    two characters, so the year has a 100-value namespace: by the birthday
    bound two runs land on the same ``papers`` row roughly every dozen runs,
    and then their identical ``#1..#24`` suffixes trip
    ``uq_question_bank_paper_question (paper_id, source_question_id)`` on the
    second run's ``link_past_paper_rows()``. That is not hypothetical — it
    fired for real on ``0625_s88_qp_21#12`` after a day of repeated gate runs,
    failing ``playwright-e2e``. Uniqueness now lives in the
    ``source_question_id`` **suffix**, which carries the whole 12-character
    tag; see :func:`build_placement_bank_questions`. Sharing a ``papers`` row
    across runs is harmless once the suffixes differ.
    """
    digits = "".join(str(ord(ch) % 10) for ch in run_tag)
    year = (digits[:2] or "00").ljust(2, "0")
    return f"0625_s{year}_qp_{PLACEMENT_PAPER_NUMBER_VARIANT}"


#: One 2-mark MCQ per (topic, index) pair, 4 topics x 6 = 24 rows — the exact
#: per-topic count ``tests/test_placement_repo.py``'s
#: ``test_availability_true_for_a_viable_0625_bank`` already proves clears
#: ``assemble``'s 6-question/4-topic floor. Copied rather than re-derived
#: (this chunk's brief).
PLACEMENT_QUESTIONS_PER_TOPIC = 6
PLACEMENT_QUESTION_MARKS = 2
#: Every seeded placement question's correct MCQ answer — uniform, like
#: :func:`build_quiz_bank_questions`' quiz bank, so :func:`wrong_mcq_answer`
#: can produce a deliberately-wrong first answer for the "completed" student
#: (see its use in :func:`seed`) without per-row bookkeeping.
#:
#: Uniformity is only safe *because* :data:`PLACEMENT_PAPER_NUMBER` makes the
#: assembled pool hermetic. :func:`seed` never relies on that assumption
#: blind: it resolves each served question's expected answer through
#: :func:`placement_answer_key` and refuses to answer a question this seed
#: did not author.
PLACEMENT_MCQ_ANSWER = "B"

#: Embedded verbatim in every seeded placement prompt, and the thing
#: :func:`is_placement_seed_prompt` recognises. It does double duty: it is the
#: honesty label a human reading the bank sees (this text is not real CAIE
#: content), and it is the machine-checkable marker that separates this seed's
#: rows from the real ingested corpus.
PLACEMENT_PROMPT_MARKER = "P4.8 chunk C fixture text — not real CAIE content"

#: Appended to every seeded placement prompt so the screenshot corpus contains
#: the two rendering properties MISSION §4 requires be *verified visually, not
#: assumed*: Unicode maths notation (here a multiplication sign and a
#: superscript five) and the embedded newlines that ``white-space: pre-line``
#: is responsible for preserving.
#:
#: **Copied verbatim from a real banked stem** (``0625_w23_qp_42#1c``) rather
#: than authored by hand. That is the whole point: a screenshot of maths
#: written to make the screenshot pass proves nothing about how the product
#: renders *corpus* text. P4.8 measured the corpus at 21 distinct non-ASCII
#: characters across 273 stems (1 LaTeX-shaped), so plain Unicode is the real
#: case and no KaTeX/MathJax is involved — see D4.24.
#:
#: This sample was picked figure-free and checked against the real
#: :data:`~lemely.db.question_bank_repo._FIGURE_DEPENDENT_PATTERN`, not
#: eyeballed. A careless pick matching that pattern would be dropped by chunk
#: 0's :func:`~lemely.db.question_bank_repo.renderable_bank_filter`, silently
#: emptying the very placement pool this seed exists to fill — and the failure
#: surfaces as a ``no_eligible_questions`` refusal on S-03, not as an error.
PLACEMENT_MATHS_SAMPLE = (
    "A car accelerates uniformly in a straight line from rest at time t = 0. "
    "At t = 3.2 s, the speed of the car\nis 13.0 m / s.\n"
    "The car decelerates from 13.0 m / s to 0 m / s at a constant "
    "deceleration. The mass of the car is\n1350 kg. The car travels 13 m in "
    "2.0 s as it decelerates.\n"
    "Show that the work done by the car as it decelerates is approximately "
    # RUF001: the MULTIPLICATION SIGN is the point of this constant, not a typo
    # for the letter x — swapping it for ASCII would delete the very glyph the
    # screenshot inspection exists to look at. Same rationale as the per-file
    # ignore on `lemely/io/det/symbols.py`.
    "1.1 × 10⁵ J."  # noqa: RUF001
)


# ---------------------------------------------------------------------------
# P4.9 chunk C additions: three student accounts for S-20/S-21 (practice) and
# S-22/S-23 (flashcards). No new bank — these accounts draw from the same
# hermetic 0625 Paper 2 pool PLACEMENT_PAPER_NUMBER already seeds. See this
# module's docstring for the full contract these additions extend.
# ---------------------------------------------------------------------------

#: How many questions each of ``practice-active``'s three sets requests —
#: comfortably inside the hermetic 24-row Paper 2 bank (6 rows/topic x 4
#: topics), so ``PracticeService.create`` never reports ``insufficient_pool``
#: for a set *this seed* builds. That reason IS deliberately exercised — but
#: through S-20's own live preview query at its frontend default count,
#: against the single weak topic set A's own marking narrows the pool to,
#: never through what this script requests here.
PRACTICE_SET_COUNT = 6


# ---------------------------------------------------------------------------
# Pure helpers — no I/O, no clock of their own except an injected ``now``.
# ---------------------------------------------------------------------------


def default_run_tag() -> str:
    """A fresh 12-hex-char tag, unique enough per process run to never collide."""
    return uuid.uuid4().hex[:12]


def build_email(role_label: str, run_tag: str) -> str:
    """A deterministic, per-run-unique synthetic email for ``role_label``."""
    return f"{role_label}-{run_tag}@{EMAIL_DOMAIN}"


def build_password(run_tag: str) -> str:
    """A deterministic, per-run-unique password (not a literal secret)."""
    return f"Seed-{run_tag}-Aa1!"


def seeded_xp_purge_statement(user_ids: Collection[uuid.UUID]) -> ReturningDelete[tuple[uuid.UUID]]:
    """The ``DELETE`` that clears XP for ``user_ids`` only, returning the deleted ids.

    Scoped by user id so a seed run never removes another e2e session's XP on the
    same stack (issue #251). An empty list is refused: ``IN ()`` would delete
    nothing, and a caller that passes no ids has lost track of its own students.
    """
    if not user_ids:
        raise ValueError("The XP purge needs at least one seeded user id.")
    return sa_delete(XpEvent).where(XpEvent.user_id.in_(list(user_ids))).returning(XpEvent.id)


def purge_seeded_xp(session: Session, user_ids: Collection[uuid.UUID]) -> int:
    """Delete the XP rows of ``user_ids`` in ``session`` and return how many went."""
    return len(session.execute(seeded_xp_purge_statement(user_ids)).all())


def declining_recorded_ats(now: datetime) -> list[datetime]:
    """Oldest-first timestamps for the declining student's 3 attempts."""
    return [now - timedelta(days=d) for d in DECLINING_DAYS_AGO]


def control_recorded_ats(now: datetime) -> list[datetime]:
    """Oldest-first timestamps for the control student's 3 attempts."""
    return [now - timedelta(days=d) for d in CONTROL_DAYS_AGO]


def inactive_recorded_at(now: datetime) -> datetime:
    """The single, >=14-day-old timestamp for the inactive student."""
    return now - timedelta(days=INACTIVE_DAYS_AGO)


def corrected_recorded_at(now: datetime) -> datetime:
    """The timestamp for the standalone corrected-paper student's attempt."""
    return now - timedelta(days=CORRECTED_DAYS_AGO)


def below_target_recorded_at(now: datetime) -> datetime:
    """The single, deliberately RECENT timestamp for the below-target student.

    Recent is load-bearing, not incidental: rule 3 flags >=14 days of silence,
    and a second reason on this account would break both the exact
    ``expectedAtRiskReasons`` assertion and ``at-risk-flags.spec.ts``'s
    ``?reason=inactive`` list, which is exhaustive.
    """
    return now - timedelta(days=BELOW_TARGET_DAYS_AGO)


def legacy_review_recorded_at(now: datetime) -> datetime:
    """The single, deliberately RECENT timestamp for the legacy-review student.

    Recent, and this student's only attempt, so neither the inactive rule
    (>=14 days) nor the declining-trend rule (needs 3 records) can ever fire
    on it -- this account carries no `expectedAtRiskReasons` at all and is
    not exposed under the contract's `students` key.
    """
    return now - timedelta(days=LEGACY_REVIEW_DAYS_AGO)


def paper_record_for_scenario(
    student_id: str, score: tuple[float, str], recorded_at: datetime, *, paper_number: int
) -> PaperRecord:
    """Build a :class:`~lemely.core.history.PaperRecord` for the given score/date.

    Never used for persistence — only so unit tests can feed a scenario
    straight into :func:`~lemely.core.at_risk.assess_at_risk` and prove it
    fires (or doesn't) without a live Postgres, using exactly the same
    scores/dates the real seed persists via :func:`accuracy_report_for_score`.
    """
    percentage, grade = score
    return PaperRecord(
        student_id=student_id,
        metadata=_exam_metadata(paper_number),
        awarded_marks=round(percentage),
        maximum_marks=100,
        percentage=percentage,
        grade=grade,
        weak_areas=[],
        recorded_at=recorded_at.isoformat(),
        origin="past_paper",
    )


def _exam_metadata(paper_number: int) -> ExamMetadata:
    return ExamMetadata(
        subject_code=SUBJECT_CODE,
        paper_number=paper_number,
        paper_variant=1,
        session_month="May/June",
        session_year=2024,
    )


def accuracy_report_for_score(
    score: tuple[float, str],
    *,
    paper_number: int,
    confidence: ConfidenceBand = ConfidenceBand.HIGH,
    confidence_score: float = 0.95,
    needs_teacher_review: bool = False,
    matched_point_ids: list[str] | None = None,
    point_verdicts: list[PointVerdict] | None = None,
    point_notes: dict[str, str] | None = None,
    source_box: SourceBox | None = None,
    plagiarism_flagged: bool = False,
    boundary_source: Literal["exact", "subject_default", "global_default"] = "subject_default",
    extra_question: CorrectedQuestion | None = None,
) -> AccuracyReport:
    """Build a minimal, valid :class:`AccuracyReport` carrying ``score``.

    One question whose marks approximate the target percentage, wrapped in a
    :class:`GradePrediction` that carries the exact ``(percentage, grade)``
    pair — :meth:`AttemptRepository.persist_correction` stores
    ``prediction.percentage``/``prediction.grade`` verbatim onto the
    ``Attempt`` row, so this is the only pair that actually matters for
    at-risk assessment.

    ``confidence``/``confidence_score``/``needs_teacher_review`` default to
    the HIGH-confidence, review-suppressing shape every original scenario
    attempt needs (a seed attempt must never accidentally land in the review
    queue — see ``TestAccuracyReportForScore.test_never_needs_teacher_review``).
    P3.10 chunk e1 overrides them exactly once, for the ``inactive`` student's
    own attempt, to produce T-08's one *genuine* low-confidence review-queue
    row through :class:`~lemely.db.attempt_repo.AttemptRepository`'s real
    fan-out (never a hand-inserted ``review_queue`` row) — see
    ``REVIEW_ITEM_CONFIDENCE_SCORE``'s docstring for why the score/date/subject
    stay untouched.

    ``matched_point_ids``/``point_verdicts``/``point_notes`` default to empty
    (``None`` for the last, exactly like :class:`CorrectedQuestion`'s own
    field), and every original caller is unaffected. Task #66 passes the
    first two, alongside ``mark_scheme=`` at the ``persist_correction`` call
    site, so the review-queue item's own question (still ``question_id="1"``)
    gets a real per-point verdict ledger through
    :func:`~lemely.db.question_points.derive_point_rows`, the same as
    :func:`self_review_report`. ``marker_source`` becomes ``"ai"`` whenever
    verdicts are attached — I6 verdicts are an AI-marking concept, and a seed
    row claiming ``"deterministic"`` marking while carrying them would be a
    lie the real pipeline never tells. ``point_notes`` alone (no verdicts) is
    the legacy path instead — :func:`rationale_only_review_point_notes` uses
    it to seed a row with a marker's ``rationale`` but no ``verdict`` on any
    point, and ``marker_source`` correctly stays ``"deterministic"`` for it.

    ``source_box`` (task #72) defaults to ``None``, same as
    :class:`CorrectedQuestion`'s own field -- every original caller is
    unaffected. Set only for the ``inactive`` student's attempt, alongside a
    real ``upload_id`` (see ``seed()``): a box with no upload behind it is a
    box the crop route is certain to 404 on, which would test nothing.

    ``plagiarism_flagged`` (Task 18 e2e) is the same kind of override, for the
    D8 integrity hold: ``AttemptRepository._persist``'s real fan-out queues a
    genuine ``plagiarism_flag`` review item off this one flag, never a
    hand-inserted row — see the paper-deletion student's own seeding below.

    ``boundary_source`` (T29) defaults to ``"subject_default"``, what every
    scenario above has always carried. The tutoring fixture's past students pass
    ``"exact"``: only an exact-boundary grade feeds a tutor's outcome figure
    (``core.tutor_outcomes.is_outcome_eligible``).
    """
    percentage, grade = score
    awarded = round(percentage)
    maximum = 100
    # A question carrying per-point verdicts is marked out of its scheme's points, so the
    # review screen's ticks can add up to Lemely's mark.
    question_awarded = len(matched_point_ids or []) if point_verdicts else awarded
    question_maximum = len(point_verdicts) if point_verdicts else maximum
    question = CorrectedQuestion(
        question_id="1",
        awarded_marks=question_awarded,
        maximum_marks=question_maximum,
        confidence=confidence,
        confidence_score=confidence_score,
        needs_teacher_review=needs_teacher_review,
        review_reason=(
            f"confidence {confidence_score:.2f} below review threshold"
            if needs_teacher_review
            else None
        ),
        student_answer="seeded",
        expected_answer="seeded",
        topic="Seed topic",
        marker_source="deterministic" if point_verdicts is None else "ai",
        matched_point_ids=matched_point_ids or [],
        point_verdicts=point_verdicts or [],
        point_notes=point_notes,
        source_box=source_box,
        plagiarism_flagged=plagiarism_flagged,
    )
    questions = [question] if extra_question is None else [question, extra_question]
    correction = CorrectionResult(metadata=_exam_metadata(paper_number), questions=questions)
    if point_verdicts or extra_question is not None:
        awarded = correction.awarded_marks
        maximum = correction.maximum_marks
        percentage = round(100 * awarded / maximum, 2) if maximum else 0.0
    weaknesses = WeaknessReport(weak_areas=[])
    prediction = GradePrediction(
        awarded_marks=awarded,
        maximum_marks=maximum,
        percentage=percentage,
        grade=grade,
        confidence=confidence,
        needs_teacher_review=needs_teacher_review,
        boundary_source=boundary_source,
    )
    return AccuracyReport(correction=correction, weaknesses=weaknesses, grade_prediction=prediction)


#: Below ``REVIEW_CONFIDENCE_THRESHOLD`` (0.90): question "2" of the
#: self-review paper is genuinely low-confidence, so the student's verdict
#: carries authority there (self-review spec D2) with no judge and no key.
SELF_REVIEW_LOW_CONFIDENCE_SCORE = 0.55


def self_review_scheme() -> MarkScheme:
    """The point-based scheme the self-review student's paper was marked against.

    Two questions, five marks, every point tariff 1 — small enough to assert
    on by eye in ``web/e2e/self-review.spec.ts``.
    """
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code=SUBJECT_CODE,
            paper_number=3,
            paper_variant=1,
            session_month=LooseSessionMonth.MAY_JUNE,
            session_year=2023,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=5,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            SchemeQuestion(
                id="1",
                marks=2,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="States that speed is distance over time", marks=1),
                    AnswerPoint(id="p2", point="Gives the unit m/s", marks=1),
                ],
            ),
            SchemeQuestion(
                id="2",
                marks=3,
                type=SchemeQuestionType.RECALL,
                answer_points=[
                    AnswerPoint(id="p1", point="Correct method", marks=1),
                    AnswerPoint(id="p2", point="Correct substitution", marks=1),
                    AnswerPoint(id="p3", point="Answer to 2 significant figures", marks=1),
                ],
            ),
        ],
    )


def self_review_report() -> AccuracyReport:
    """A 3/5 paper: "1" fully earned and confident; "2" 1/3 and low-confidence.

    Task #66: "2"'s three points carry all three I6 verdicts (``p1``
    ``"awarded"``, ``p2`` ``"withheld"``, ``p3`` ``"unverifiable"``), matching
    its existing ``matched_point_ids=["p1"]`` exactly (only ``p1``'s verdict
    is ``"awarded"``) so the "1 to 3 out of 3" self-mark story
    ``web/e2e/self-review.spec.ts`` already tells stays true. Before this, the
    verdict column was NULL for every seeded row and the spec's post-reveal
    verdict-chip assertion could not be written.
    """
    questions = [
        CorrectedQuestion(
            question_id="1",
            awarded_marks=2,
            maximum_marks=2,
            confidence=ConfidenceBand.HIGH,
            confidence_score=0.97,
            needs_teacher_review=False,
            student_answer="speed = distance / time = 10 / 2 = 5 m/s",
            expected_answer="5 m/s",
            topic="Motion",
            marker_source="ai",
            matched_point_ids=["p1", "p2"],
        ),
        CorrectedQuestion(
            question_id="2",
            awarded_marks=1,
            maximum_marks=3,
            confidence=ConfidenceBand.LOW,
            confidence_score=SELF_REVIEW_LOW_CONFIDENCE_SCORE,
            needs_teacher_review=True,
            student_answer="F = ma = 2 x 6 = 12",
            expected_answer="12 N",
            topic="Forces",
            marker_source="ai",
            review_reason="Working hard to read",
            feedback="Method shown, but the substitution and rounding were not clear.",
            matched_point_ids=["p1"],
            point_verdicts=[
                PointVerdict(
                    point_id="p1",
                    verdict="awarded",
                    evidence_span="F = ma = 2 x 6 = 12",
                ),
                PointVerdict(
                    point_id="p2",
                    verdict="withheld",
                    note="Substitution not shown",
                ),
                PointVerdict(
                    point_id="p3",
                    verdict="unverifiable",
                    note=(
                        "Carried forward from p2's substituted value; "
                        "rounding to 2 s.f. not confirmed"
                    ),
                    ecf_applied=True,
                ),
            ],
        ),
    ]
    correction = CorrectionResult(
        metadata=ExamMetadata(
            subject_code=SUBJECT_CODE,
            paper_number=3,
            paper_variant=1,
            session_month="May/June",
            session_year=2023,
        ),
        questions=questions,
    )
    return AccuracyReport(
        correction=correction,
        weaknesses=summarize_weaknesses(correction),
        grade_prediction=GradePrediction(
            awarded_marks=3,
            maximum_marks=5,
            percentage=60.0,
            grade="C",
            confidence=ConfidenceBand.LOW,
            needs_teacher_review=True,
            boundary_source="subject_default",
        ),
    )


#: At or above ``lemely.db.paper_result_repo.LOW_CONFIDENCE`` (0.70) the marker
#: was sure: a challenge on question "3" takes the confirm step, a 40-character
#: reason and the scheme tick. Below ``REVIEW_CONFIDENCE_THRESHOLD`` (0.90), so
#: persisting it still opens a marker review row (see :func:`settle_s1_review_rows`).
S1_HIGH_CONFIDENCE_SCORE = 0.82


def s1_report() -> AccuracyReport:
    """A 4/9 paper for ``paper-result-s1.spec.ts`` (lane L7).

    "1" full marks; "2" a low-confidence loss with scheme points (scheme wording,
    no confirm step); "3" a confident loss without points (confirm step, 40
    characters and the tick). Persisting opens a ``low_confidence`` row when
    :func:`lemely.db.review_queue_rules.low_confidence_review_needed` holds, on
    either of its two disjuncts: ``needs_teacher_review``, or a
    ``confidence_score`` below ``REVIEW_CONFIDENCE_THRESHOLD`` (0.90). For S1
    the flag is False on every question and none is a ``blank`` marker, so no
    exemption applies and only the score disjunct fires: "2" (0.55) and "3"
    (0.82) each open a row and "1" (0.97) does not. An open marker row makes
    its question ``pending_teacher`` and refuses a challenge, so
    :func:`settle_s1_review_rows` closes both rows (:func:`seed_s1_student`
    runs it) before the paper is challengeable.
    """
    base = self_review_report()
    one, two = base.correction.questions
    questions = [
        one,
        two.model_copy(update={"needs_teacher_review": False, "review_reason": None}),
        CorrectedQuestion(
            question_id="3",
            awarded_marks=1,
            maximum_marks=4,
            confidence=ConfidenceBand.MEDIUM,
            confidence_score=S1_HIGH_CONFIDENCE_SCORE,
            needs_teacher_review=False,
            student_answer="rho = m / V = 54 / 20 = 2.7",
            expected_answer="2.7 g/cm3",
            topic="Density and units",
            marker_source="ai",
            feedback="Unit missing in the final answer",
            matched_point_ids=[],
        ),
    ]
    correction = base.correction.model_copy(update={"questions": questions})
    return AccuracyReport(
        correction=correction,
        weaknesses=summarize_weaknesses(correction),
        grade_prediction=GradePrediction(
            awarded_marks=4,
            maximum_marks=9,
            percentage=44.44,
            grade="D",
            confidence=ConfidenceBand.LOW,
            needs_teacher_review=False,
            boundary_source="subject_default",
        ),
    )


def settle_s1_review_rows(
    review_service: ReviewService,
    teacher_id: uuid.UUID,
    class_id: uuid.UUID,
    attempt_id: uuid.UUID,
) -> int:
    """Accept-as-is the marker review rows persisting the S1 paper opened.

    A sub-0.90 mark opens a ``low_confidence`` row, and an open marker row makes
    its question ``pending_teacher``, which refuses a challenge ("Your teacher is
    already checking this one."). ``paper-result-s1.spec.ts`` must be able to
    challenge question "3", and to see "2" without that notice, so the S1
    teacher resolves both rows without moving a mark. After this the only row
    that can reach the teacher's queue is the challenge the spec sends itself.

    Returns:
        How many rows were closed (always 2).

    Raises:
        RuntimeError: The paper did not open exactly two open ``low_confidence``
            rows, which means a threshold moved under the fixture.
    """
    rows = [
        row
        for row in review_service.list_queue(
            teacher_id, Role.teacher, class_id=class_id, reason="low_confidence"
        ).rows
        if row.attempt_id == attempt_id
    ]
    if len(rows) != 2:
        raise RuntimeError(
            f"Expected exactly 2 open low_confidence review-queue rows for the S1 attempt "
            f"{attempt_id}, found {len(rows)} -- REVIEW_CONFIDENCE_THRESHOLD or the S1 "
            "confidence scores may have moved."
        )
    for row in rows:
        review_service.resolve(teacher_id, Role.teacher, row.item_id)
    return len(rows)


def seed_s1_student(
    *,
    student: dict[str, Any],
    teacher: dict[str, Any],
    run_tag: str,
    recorded_at: datetime,
    class_service: ClassService,
    attempt_repo: AttemptRepository,
    review_service: ReviewService,
    student_profile_service: StudentProfileService,
) -> dict[str, Any]:
    """Seed lane L7's S1 result student and return its ``students.s1`` payload.

    The student joins a class of its own teacher's, persists :func:`s1_report`,
    and the teacher settles the two marker rows (:func:`settle_s1_review_rows`)
    so both losses can be challenged. ``student`` and ``teacher`` are the
    already-signed-up account dicts :func:`_signup_account` returns.

    Returns:
        The account dict plus ``expectedAtRiskReasons`` and ``s1AttemptId``,
        which is exactly what ``web/e2e/seed.ts``'s ``SeedStudent`` reads.
    """
    student_uuid = uuid.UUID(student["userId"])
    teacher_uuid = uuid.UUID(teacher["userId"])
    student_profile_service.mark_onboarding_complete(student_uuid)
    class_row = class_service.create_class(
        teacher_uuid, f"L7 S1 Class {run_tag}", subject_code=SUBJECT_CODE
    )
    assert class_row.join_code is not None  # noqa: S101 - always generated, see create_class
    class_service.join_by_code(student_uuid, class_row.join_code)
    _log("Persisting the S1 student's three-question paper")
    attempt_id = attempt_repo.persist_correction(
        user_id=student["userId"],
        report=s1_report(),
        recorded_at=recorded_at.isoformat(),
        mark_scheme=self_review_scheme(),
    )
    _log("Settling the S1 paper's two marker review rows so its losses can be challenged")
    settle_s1_review_rows(review_service, teacher_uuid, class_row.class_id, attempt_id)
    return {
        **student,
        "expectedAtRiskReasons": [],
        "s1AttemptId": str(attempt_id),
    }


def build_quiz_bank_questions(teacher_id: uuid.UUID) -> list[NewBankQuestion]:
    """The quiz's ``question_bank`` rows: generated/teacher-authored, ``paper_id=None``.

    D3.7's empty-bank trap: mark schemes carry marking points but no question
    stems, and no stem extractor exists, so ``POST /questions/generate`` has
    nothing to draw from for this seed. Seeding ``question_bank`` rows
    directly (through :meth:`~lemely.db.question_bank_repo.QuestionBankService.add_questions`
    — never a raw INSERT) is the intended path for exactly this reason: these
    rows carry no ``paper_id``, which the partial unique index
    ``uq_question_bank_paper_question`` deliberately does not cover.

    ``owner_id=teacher_id`` is what makes these rows visible to
    :meth:`~lemely.db.question_bank_repo.QuestionBankService.select_questions`
    for exactly this seed run's teacher (``question_bank_repo.visible_bank_filter``)
    — never the platform-shared pool, so one run's rows can never be selected
    into another run's quiz.

    One row per ``(band, answer)`` pair in ``QUIZ_BANK_BANDS``/``QUIZ_BANK_ANSWERS``
    — exactly the ``{foundation: 1, standard: 3, challenge: 1}`` supply
    ``QUIZ_REQUESTED_COUNT``'s allocation needs (see that constant's
    docstring); every row is MCQ so :func:`~lemely.core.correction.correct_paper`
    takes its deterministic path and never touches Gemini (module docstring's
    hard cost constraint).
    """
    return [
        NewBankQuestion(
            subject_code=SUBJECT_CODE,
            source=QuestionSource.generated,
            difficulty=band,
            difficulty_source=DifficultySource.declared_by_generator,
            question_type="mcq",
            prompt=f"Seed MCQ question {i + 1} ({band})",
            total_marks=1,
            owner_id=teacher_id,
            topic="Seed quiz topic",
            mark_scheme_points=[],
            mcq_options=["Option A", "Option B", "Option C", "Option D"],
            mcq_answer=answer,
            created_by=teacher_id,
        )
        for i, (band, answer) in enumerate(zip(QUIZ_BANK_BANDS, QUIZ_BANK_ANSWERS, strict=True))
    ]


def wrong_mcq_answer(correct: str) -> str:
    """Any MCQ letter other than ``correct`` — deterministic, first mismatch in ``ABCD``.

    Used to build the seeded quiz submission's answers. **Deliberately never
    correct:** a *correct* MCQ answer's ``student_answer`` is, by
    construction, character-identical to the mark scheme's
    ``expected_answer`` (both are the same one-letter string) —
    ``lemely.io.integrity.apply_integrity_checks``'s plagiarism check (on by
    default, ``IntegritySettings.plagiarism_enabled``) runs
    ``difflib.SequenceMatcher.ratio()`` over exactly that pair and scores an
    identical string 1.0, comfortably over its 0.85 threshold — so every
    correctly-answered MCQ question in every quiz submission is, today, a
    false-positive plagiarism flag (verified directly against
    ``PlagiarismChecker`` — a real defect, not a seed artifact; see the P3.10
    chunk e1 report). Answering every question wrong sidesteps it: this seed
    must not paper over a defect with a hand-picked "safe" score, and must not
    trip it either, so the submission is a genuine (if unflattering) 0/N —
    still `QuizMarkingService.mark_submission`'s real, unmodified path.
    """
    for letter in _MCQ_LETTERS:
        if letter != correct:
            return letter
    raise AssertionError("unreachable: _MCQ_LETTERS always has an alternative")


def build_placement_bank_questions(run_tag: str) -> list[NewBankQuestion]:
    """Synthetic ``source=past_paper`` 0625 rows placement can actually assemble from.

    **Honestly synthetic** (P4.8 chunk C's hard constraint): the prompts below
    are seed fixture text, never real CAIE past-paper content — every prompt
    says so plainly. What *is* real: the topic labels
    (:data:`PLACEMENT_TOPICS`, verified against the bundled syllabus
    taxonomy), the paper this bank links to (:data:`PLACEMENT_PAPER_STEM` ->
    Paper 4, Theory Extended, 75 min / 80 marks — the transcribed rate D4.8
    calls "the measurement that stands"), and the resulting assembly
    behaviour (:func:`~lemely.core.placement.assemble` is exercised for real,
    never stubbed).

    ``paper_id`` is left ``None`` here, exactly like the P4.1 past-paper
    importer's own rows — :func:`seed` calls
    :meth:`~lemely.db.question_bank_repo.QuestionBankService.link_past_paper_rows`
    immediately after inserting these, which is the one real path that
    resolves ``source_question_id`` into a ``Paper``/``Subject`` row pair
    (never a hand-inserted one).

    No prompt here matches
    :data:`~lemely.db.question_bank_repo._FIGURE_DEPENDENT_PATTERN` (no
    "diagram"/"figure ... shows"), so none is dropped by chunk 0's
    :func:`~lemely.db.question_bank_repo.renderable_bank_filter` — the point
    of this seed is a placement test that actually assembles, not one that
    silently loses rows to the same filter it exists to prove works. That
    promise now covers the appended :data:`PLACEMENT_MATHS_SAMPLE` too, and it
    was checked rather than asserted: the pattern uses **Postgres** POSIX
    word-boundary escapes and is not valid Python :mod:`re`, so it was
    evaluated in Postgres against the assembled prompt, with a positive
    control (``"The diagram shows a circuit."`` → match) proving the check
    itself was not vacuous.
    """
    stem = build_placement_paper_stem(run_tag)
    rows: list[NewBankQuestion] = []
    ref = 1
    for topic in PLACEMENT_TOPICS:
        for _ in range(PLACEMENT_QUESTIONS_PER_TOPIC):
            rows.append(
                NewBankQuestion(
                    subject_code=PLACEMENT_SUBJECT_CODE,
                    source=QuestionSource.past_paper,
                    difficulty="standard",
                    difficulty_source=DifficultySource.inferred_from_marks,
                    question_type="mcq",
                    prompt=(
                        f"Synthetic placement seed item {ref} for topic {topic!r} "
                        f"({PLACEMENT_PROMPT_MARKER}).\n"
                        f"{PLACEMENT_MATHS_SAMPLE}"
                    ),
                    total_marks=PLACEMENT_QUESTION_MARKS,
                    topic=topic,
                    # The `#` suffix carries the FULL run_tag, and that is what
                    # actually makes a rerun safe. `build_placement_paper_stem`
                    # hashes only the tag's first two characters into the
                    # session-year digits, so it has a 100-value namespace — two
                    # runs collide on the same `papers` row roughly every dozen
                    # runs (birthday bound), which is exactly what happened here
                    # after a day of repeated gate runs: a real
                    # `uq_question_bank_paper_question` IntegrityError on
                    # `0625_s88_qp_21#12`. `_paper_identity` splits on the first
                    # `#` and parses only the stem, so the suffix is opaque to
                    # the linker and free to carry all 12 hex characters.
                    source_question_id=f"{stem}#{run_tag}-{ref}",
                    mcq_options=["A", "B", "C", "D"],
                    mcq_answer=PLACEMENT_MCQ_ANSWER,
                )
            )
            ref += 1
    return rows


def is_placement_seed_prompt(prompt: str) -> bool:
    """Was this question authored by :func:`build_placement_bank_questions`?

    Pure, and deliberately keyed on ``prompt``: that is the only identifying
    field of a question which reaches the student-facing take payload —
    :class:`~lemely.db.quiz_taking_repo.QuizTakeQuestionRow` has no
    ``mcq_answer`` field at all, so a seed script cannot (and must not) ask the
    take endpoint what the right answer is. Recognising our own prompt keeps
    the answer flowing from this module's own data rather than from a
    privileged read-back.

    **Matches any run's rows, not just the current one, and that is correct.**
    Prompts carry no run tag. Since P4.9 chunk C :func:`seed` purges earlier
    runs' fixture rows before seeding its own, so in practice only one run's
    rows are ever in the bank — but this staying run-agnostic is still the
    right shape, because every seeded row shares :data:`PLACEMENT_MCQ_ANSWER`
    and a prompt-exact match would couple this guard to that purge holding.
    The failure worth catching is a **real corpus** question, whose
    prompt carries no such marker; :func:`seed` treats that as a hard error
    rather than guessing, because it is exactly what previously spent live
    Gemini budget and produced a meaningless S-05 baseline.
    """
    return PLACEMENT_PROMPT_MARKER in prompt


# ---------------------------------------------------------------------------
# Tutoring marketplace fixture (T29) -- the pure half.
#
# `seed_tutoring_fixture` (below `_persist_attempts`) writes everything these
# tables describe. They are plain data so `tests/test_seed_e2e.py` can prove,
# without Postgres, that the outcome figure is sufficient where it must be and
# that every effective booking state is present, using the same core functions
# the product uses (`core.tutor_outcomes`, `core.booking`) rather than a literal.
# ---------------------------------------------------------------------------

#: The one subject every tutoring row is in (it is `SUBJECT_CODE`, IGCSE Physics).
TUTORING_SUBJECT_CODE = SUBJECT_CODE
TUTORING_SUBJECT_NAME = "Physics"

#: Exact-boundary percentage written for each ladder rung a past student holds.
TUTORING_GRADE_PERCENTAGES: dict[str, float] = {"A": 82.0, "B": 70.0, "C": 58.0, "D": 45.0}

#: A past student's grade before the first session is recorded this long before it...
TUTORING_BEFORE_DAYS = 45
#: ...and the grade during is recorded this long after it. Both sit inside
#: `core.tutor_outcomes`' lookback (180 d) and window (120 d) with room to spare.
TUTORING_DURING_DAYS = 30
#: A past student's account is this old at the first session, and verified this
#: many days before it, so `is_member_eligible` holds with 30-day-rule margin.
TUTORING_ACCOUNT_AGE_DAYS = 90
TUTORING_VERIFIED_DAYS_BEFORE = 80
#: Every past session lasts an hour (`ALLOWED_DURATIONS` holds 60).
TUTORING_SESSION_MINUTES = 60


@dataclass(frozen=True, slots=True)
class PastStudentSpec:
    """One past student of a tutor: when they started and the grades either side."""

    key: str
    first_session_days_ago: int
    before_grade: str | None
    during_grade: str | None


#: Five eligible students whose 120-day windows have all closed (the newest
#: first session is 130 days back), exact-boundary grades before and during,
#: nobody ever granted (so the never-granted count is 5, at least k), during
#: grades A,B,B,C,C (largest bucket 2 <= n - 2 = 3) and a change of two higher,
#: two same, one lower. Exactly k students: dropping one turns the figure off.
TUTORING_SUFFICIENT_COHORT: tuple[PastStudentSpec, ...] = (
    PastStudentSpec("s1", 150, "B", "A"),
    PastStudentSpec("s2", 145, "C", "B"),
    PastStudentSpec("s3", 140, "B", "B"),
    PastStudentSpec("s4", 135, "B", "C"),
    PastStudentSpec("s5", 130, "C", "C"),
)

#: Three eligible, closed students: fewer than k, so both figures stay hidden.
TUTORING_INSUFFICIENT_COHORT: tuple[PastStudentSpec, ...] = (
    PastStudentSpec("i1", 160, "C", "B"),
    PastStudentSpec("i2", 150, "D", "C"),
    PastStudentSpec("i3", 140, "C", "C"),
)


def tutoring_session_start(spec: PastStudentSpec, now: datetime) -> datetime:
    """S for ``spec``: the top of the hour ``first_session_days_ago`` days before ``now``."""
    return now.replace(minute=0, second=0, microsecond=0) - timedelta(
        days=spec.first_session_days_ago
    )


def tutoring_cohort_inputs(
    cohort: tuple[PastStudentSpec, ...], now: datetime
) -> tuple[list[CohortMember], list[GradeObservation]]:
    """The inputs `outcome_for_subject` takes for ``cohort``, derived the way the product does.

    Eligibility is `is_member_eligible`'s verdict on the instants the seed writes
    (first verification, account creation), never a literal ``True``. ``ref`` is
    the position in ``cohort``.
    """
    members: list[CohortMember] = []
    observations: list[GradeObservation] = []
    for ref, spec in enumerate(cohort):
        start = tutoring_session_start(spec, now)
        members.append(
            CohortMember(
                ref=ref,
                first_session_start=start,
                eligible=is_member_eligible(
                    first_session_start=start,
                    email_verified_at=start - timedelta(days=TUTORING_VERIFIED_DAYS_BEFORE),
                    account_created_at=start - timedelta(days=TUTORING_ACCOUNT_AGE_DAYS),
                    opted_out=False,
                    ever_blocked_tutor=False,
                ),
                ever_granted=False,
                recent_change=False,
            )
        )
        if spec.before_grade is not None:
            observations.append(
                GradeObservation(
                    ref=ref,
                    grade=spec.before_grade,
                    recorded_at=start - timedelta(days=TUTORING_BEFORE_DAYS),
                )
            )
        if spec.during_grade is not None:
            observations.append(
                GradeObservation(
                    ref=ref,
                    grade=spec.during_grade,
                    recorded_at=start + timedelta(days=TUTORING_DURING_DAYS),
                )
            )
    return members, observations


def tutoring_expected_outcome(cohort: tuple[PastStudentSpec, ...], now: datetime) -> SubjectOutcome:
    """The figures `cohort` must produce at ``now`` (what the database must also report)."""
    members, observations = tutoring_cohort_inputs(cohort, now)
    return outcome_for_subject(members, observations, now=now)


@dataclass(frozen=True, slots=True)
class BookingPlan:
    """One seeded booking, with times as whole hours from the top of the current hour.

    ``student`` is ``"tutoring"`` (the booking student) or ``"child"`` (the
    seeded parent's child, `students.declining`); ``tutor`` is ``"sufficient"`` or
    ``"insufficient"``. ``cancelled_hours_ago`` is only for a cancelled booking.
    """

    key: str
    student: Literal["tutoring", "child"]
    tutor: Literal["sufficient", "insufficient"]
    state: BookingStateLit
    starts_in_hours: int
    mode: Literal["virtual", "in_person"]
    requested_by: Literal["student", "parent"] = "student"
    cancelled_by: Literal["student", "tutor"] | None = None
    cancelled_hours_ago: int | None = None


#: Bookings in every effective state (SPEC section a.3). Hours are chosen so no two
#: ACTIVE bookings of one tutor or one student come within a day of each other.
TUTORING_BOOKING_PLAN: tuple[BookingPlan, ...] = (
    # The booking student with the sufficient tutor: one of each effective state.
    BookingPlan("requested", "tutoring", "sufficient", "requested", 150, "virtual"),
    BookingPlan("accepted", "tutoring", "sufficient", "accepted", 72, "virtual"),
    BookingPlan("awaitingOutcome", "tutoring", "sufficient", "accepted", -26, "in_person"),
    BookingPlan("completed", "tutoring", "sufficient", "completed", -240, "in_person"),
    BookingPlan("noShow", "tutoring", "sufficient", "no_show", -144, "virtual"),
    BookingPlan("declined", "tutoring", "sufficient", "declined", 200, "virtual"),
    BookingPlan(
        "cancelledByStudent",
        "tutoring",
        "sufficient",
        "cancelled",
        220,
        "virtual",
        cancelled_by="student",
        cancelled_hours_ago=5,
    ),
    # Cancelled two hours ago for a session eight hours away: inside the 24-hour
    # window, so the row carries the tutor's reason (decision row 18).
    BookingPlan(
        "cancelledByTutorLate",
        "tutoring",
        "sufficient",
        "cancelled",
        8,
        "virtual",
        cancelled_by="tutor",
        cancelled_hours_ago=2,
    ),
    BookingPlan("expired", "tutoring", "sufficient", "expired", -48, "virtual"),
    # The seeded parent's child: a request the child made, a session the parent
    # booked and the tutor accepted, and a parent-booked session that ended more
    # than 48 hours ago with no outcome (the parent may now mark it done).
    BookingPlan("childRequested", "child", "sufficient", "requested", 126, "virtual"),
    BookingPlan(
        "parentAccepted", "child", "sufficient", "accepted", 96, "virtual", requested_by="parent"
    ),
    BookingPlan(
        "awaitingOutcome", "child", "sufficient", "accepted", -52, "virtual", requested_by="parent"
    ),
)


def tutoring_booking_times(plan: BookingPlan, now: datetime) -> tuple[datetime, datetime]:
    """``(starts_at, ends_at)`` for ``plan``, on the hour."""
    starts = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=plan.starts_in_hours)
    return starts, starts + timedelta(minutes=TUTORING_SESSION_MINUTES)


def build_result_payload(
    *,
    run_tag: str,
    generated_at: datetime,
    teacher: dict[str, Any],
    school_admin: dict[str, Any],
    school_with_seats: dict[str, Any],
    class_row: dict[str, Any],
    students: dict[str, dict[str, Any]],
    parent: dict[str, Any],
    review_item: dict[str, Any],
    quiz: dict[str, Any],
    empty_teacher: dict[str, Any],
    empty_parent: dict[str, Any],
    placement: dict[str, Any],
    practice: dict[str, Any],
    study_plan: dict[str, Any],
    engagement: dict[str, Any],
    deletion: dict[str, Any],
    mark_papers: dict[str, Any],
    tutoring: dict[str, Any],
) -> dict[str, Any]:
    """Assemble the documented output contract from already-computed pieces.

    Pure — no I/O, so the exact JSON shape is pinned by a unit test that
    feeds fake ids/tokens and asserts the nesting, independent of ever
    touching Postgres or GoTrue. ``reviewItem``/``quiz``/``emptyTeacher``/
    ``emptyParent`` are additive (P3.10 chunk e1); ``placement`` is additive
    on top of those (P4.8 chunk C); ``practice`` is additive on top of all of
    it (P4.9 chunk C); ``studyPlan`` is additive on top of that (P4.10 chunk C);
    ``engagement`` is additive on top of all of it (P5.11) — every key present
    before it is unchanged. ``schoolWithSeats`` is additive on top of THAT
    (issue #10, Task 23 e2e) — the pre-existing ``schoolAdmin`` above has no
    ``SchoolMembership`` (spec §1.1's own finding), so it cannot mint a seat
    invite; this is a second, real school_admin who administers a real school
    with a real quota, via `_provision_school_with_admin`. ``deletion`` is
    additive on top of ``engagement`` (Task 18 e2e) — the paper-deletion
    class and its three dedicated students back `paper-deletion.spec.ts`'s
    eight design scenarios plus R7. ``tutoring`` is additive on top of
    ``deletion`` (tutoring marketplace, T29): the platform admin, three tutors,
    the booking and discovery students and the ids of their bookings, grants,
    reports and reviews, built by :func:`seed_tutoring_fixture`.
    """
    return {
        "runTag": run_tag,
        "generatedAt": generated_at.isoformat(),
        "teacher": teacher,
        "schoolAdmin": school_admin,
        "schoolWithSeats": school_with_seats,
        "class": class_row,
        "students": students,
        "parent": parent,
        "reviewItem": review_item,
        "quiz": quiz,
        "emptyTeacher": empty_teacher,
        "emptyParent": empty_parent,
        "placement": placement,
        "practice": practice,
        "studyPlan": study_plan,
        "engagement": engagement,
        "deletion": deletion,
        "markPapers": mark_papers,
        "tutoring": tutoring,
    }


# ---------------------------------------------------------------------------
# Impure orchestration — real GoTrue/Postgres I/O through lemely.web.deps'
# process-wide singletons, the exact seams the real app uses.
# ---------------------------------------------------------------------------


def _log(message: str) -> None:
    print(message, file=sys.stderr)


#: Every seeded account carries a valid phone (UD-11: a phone is required of every user, and a
#: payer without one is refused at checkout with 422 ``phone_required``). Shared by every
#: seeded account on purpose: phones are not unique, and the e2e suite never reads it back.
SEED_PHONE = "+201012345678"


SEED_TEACHER_SEATS = 50


def _grant_seed_teacher_seats(teacher_id: uuid.UUID) -> None:
    """Give a seed teacher a complimentary plan so class joins can claim seats."""
    tier_id = uuid.uuid4()
    with get_sessionmaker().begin() as session:
        session.add(
            PlanTier(
                id=tier_id,
                code=f"seed_{tier_id.hex[:8]}",
                name="Seed",
                price_minor=0,
                interval=PlanInterval.monthly,
                audience=PlanAudience.teacher,
                allowance_units=0,
                included_seats=SEED_TEACHER_SEATS,
                seat_allowance_units=0,
                extra_seat_price_minor=0,
                is_active=True,
            )
        )
        session.flush()
        session.add(
            Subscription(
                user_id=teacher_id,
                payer_user_id=None,
                plan_tier_id=tier_id,
                status=SubscriptionStatus.active,
                extra_seats=0,
            )
        )


def _signup_account(
    role_label: str, role: Role, run_tag: str, *, email_verified: bool = False
) -> dict[str, Any]:
    """Sign up one seed account.

    ``email_verified`` mirrors a real invite redemption's shape for a parent
    (the parent proves control of the address by verifying a code before the
    account exists at all, spec §2) — every other role here defaults to
    unverified, same as the real self-service signup flow those roles
    actually go through.
    """
    auth_service = deps.get_auth_service()
    email = build_email(role_label, run_tag)
    password = build_password(run_tag)
    _log(f"Signing up {role.value} account: {email}")
    result: AuthResult = auth_service.signup(
        email,
        password,
        role,
        display_name=f"Seed {role_label.replace('-', ' ').title()}",
        phone=SEED_PHONE,
        email_verified=email_verified,
    )
    if role is Role.teacher:
        _grant_seed_teacher_seats(result.user_id)
    return {
        "userId": str(result.user_id),
        "email": email,
        "password": password,
        "displayName": f"Seed {role_label.replace('-', ' ').title()}",
        "accessToken": result.access_token,
    }


# Seat quota for `_provision_school_with_admin` below. Five, not one: the
# invite-redemption e2e journey (Task 23, `web/e2e/signup.spec.ts`) mints one
# seat invite and redeems it, and a quota of exactly one would make that same
# run's *second* pass (Playwright's own retry-on-failure) mint against an
# already-exhausted school — a flake this seed can cheaply not cause.
SCHOOL_WITH_SEATS_QUOTA = 5


def _provision_school_with_admin(run_tag: str) -> dict[str, Any]:
    """Create a real ``School`` with quota and a `school_admin` who administers it.

    Distinct from the bare ``school_admin`` account `seed()` already signs up
    (``_signup_account("admin", Role.school_admin, run_tag)``): that account
    predates issue #10 and carries no ``SchoolMembership`` at all — spec §1.1's
    own finding was that *no* production or seed path had ever constructed one.
    `web/e2e/signup.spec.ts`'s Invite journey needs a school_admin who can
    actually mint a seat invite (``InviteService.mint_seat_invite`` is
    ownership-scoped in the *service*, D7.1/D7.3, so an admin with no
    membership 403s), which is exactly what
    :class:`~lemely.db.school_provisioning_repo.SchoolProvisioningService`
    (D7.8) exists to produce — reusing it here rather than inserting the
    `School`/`SchoolMembership` rows by hand keeps this seed exercising the
    same service the platform-admin Schools screen does, not a second,
    hand-rolled path to the same tables.

    Calling `SchoolProvisioningService` directly, with no platform_admin
    caller in sight, mirrors exactly how `_signup_account` above already calls
    `AuthService.signup` directly for `school_admin`/`teacher` — neither
    service enforces the caller's role itself (that check lives at the router,
    D1.10's "ownership is checked in the service, never the router" applied to
    *role* gates too), so a seed script bypassing the HTTP layer entirely is
    the documented, expected way to construct fixture state this way.

    Returns a dict with the school's id/name/quota plus the admin account
    (mirroring `_signup_account`'s own shape) — NOT via that helper, because
    `SchoolProvisioningService.create_school_admin` both creates the account
    and writes the membership in one unit of work (D7.8's own binding rule),
    so calling `_signup_account` first and then binding it to a school would
    either duplicate that unit of work or leave a moment where the account
    exists with no membership.
    """
    provisioning = deps.get_school_provisioning_service()
    auth_service = deps.get_auth_service()

    school_name = f"P23 Seed School {run_tag}"
    _log(f"Creating school with a seat quota of {SCHOOL_WITH_SEATS_QUOTA}: {school_name}")
    school = provisioning.create_school(school_name, SCHOOL_WITH_SEATS_QUOTA)

    email = build_email("school-owner", run_tag)
    password = build_password(run_tag)
    display_name = "Seed School Owner"
    _log(f"Creating school_admin {email} for school {school.school_id}")
    provisioning.create_school_admin(school.school_id, email, password, display_name)

    # `create_school_admin` returns the account and membership ids, not a
    # session — the real flow's admin never needs one for the account they
    # just created (they hand the temporary password to someone else, per
    # D7.8/Task 12's own "no email provider delivers" reasoning). This script
    # is standing in for that recipient logging in for the first time, which
    # is also the most direct way to prove the account and password this
    # function just minted actually work together, rather than trusting the
    # write.
    login_result: AuthResult = auth_service.login(email, password)

    return {
        "schoolId": str(school.school_id),
        "name": school.name,
        "seatQuota": school.seat_quota,
        "admin": {
            "userId": str(login_result.user_id),
            "email": email,
            "password": password,
            "displayName": display_name,
            "accessToken": login_result.access_token,
        },
    }


def _persist_attempts(
    student_user_id: str,
    scores: list[tuple[float, str]],
    recorded_ats: list[datetime],
) -> list[uuid.UUID]:
    attempt_repo = deps.get_attempt_repo()
    attempt_ids: list[uuid.UUID] = []
    for paper_number, (score, recorded_at) in enumerate(
        zip(scores, recorded_ats, strict=True), start=1
    ):
        report = accuracy_report_for_score(score, paper_number=paper_number)
        attempt_id = attempt_repo.persist_correction(
            user_id=student_user_id,
            report=report,
            recorded_at=recorded_at.isoformat(),
        )
        attempt_ids.append(attempt_id)
    return attempt_ids


@dataclass(frozen=True, slots=True)
class TutoringSeedAccounts:
    """The accounts `seed_tutoring_fixture` builds on: each is `_signup_account`'s dict.

    All but ``child`` and ``parent`` are created for the tutoring fixture; those
    two are the seed's existing linked pair (`students.declining`, `parent`).
    """

    platform_admin: dict[str, Any]
    tutor_sufficient: dict[str, Any]
    tutor_insufficient: dict[str, Any]
    tutor_draft: dict[str, Any]
    student: dict[str, Any]
    discover: dict[str, Any]
    rival: dict[str, Any]
    child: dict[str, Any]
    parent: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _TutorSeed:
    key: Literal["sufficient", "insufficient", "draft"]
    first_name: str
    last_initial: str
    headline: str
    bio: str
    area_code: str
    offers_in_person: bool
    rules: tuple[AvailabilityRule, ...]


_EVERY_DAY_AFTERNOON = tuple(AvailabilityRule(day, 15 * 60, 21 * 60) for day in range(1, 8))
_WEEKDAY_EARLY_EVENING = tuple(AvailabilityRule(day, 16 * 60, 19 * 60) for day in range(1, 6))

_TUTOR_SEEDS: tuple[_TutorSeed, ...] = (
    _TutorSeed(
        key="sufficient",
        first_name="Amira",
        last_initial="K",
        headline="IGCSE Physics: exam technique, past papers and calm revision",
        bio=(
            "I teach IGCSE Physics to students who want to understand the topic and "
            "still finish the paper on time. Sessions start from your last marked paper."
        ),
        area_code="cairo",
        offers_in_person=True,
        rules=_EVERY_DAY_AFTERNOON,
    ),
    _TutorSeed(
        key="insufficient",
        first_name="Omar",
        last_initial="H",
        headline="IGCSE Physics for students catching up before the mock exams",
        bio="Patient, step-by-step help with forces, electricity and waves.",
        area_code="giza",
        offers_in_person=False,
        rules=_WEEKDAY_EARLY_EVENING,
    ),
    _TutorSeed(
        key="draft",
        first_name="Layla",
        last_initial="S",
        headline="IGCSE Physics, small groups and one-to-one",
        bio="",
        area_code="new_cairo",
        offers_in_person=False,
        rules=_WEEKDAY_EARLY_EVENING,
    ),
)

_TUTORING_LINK = "https://meet.google.com/lem-seed-tutor"
_TUTORING_PLACE = "Maadi Library, reading room 2"
_TUTORING_CANCEL_REASONS: dict[str, str] = {
    "student": "A school exam was moved onto that afternoon.",
    "tutor": "I am unwell and cannot teach today. Sorry for the short notice.",
}
_TUTORING_DECLINE_REASON = "I am not free at that time. Please pick another slot."
_TUTORING_REVIEW_TEXTS: dict[str, str] = {
    "first": "Explained circuits clearly and kept me calm before the exam.",
    "third": "Good past-paper technique and useful feedback after every question.",
}
_TUTORING_SAFETY_DETAILS = "The tutor kept asking to continue our lessons on a private chat app."
_TUTORING_SPAM_DETAILS = "This profile repeats the same sentence as another tutor's."
_TUTORING_NOTES: tuple[tuple[Literal["student", "tutor"], str, int], ...] = (
    ("student", "Could we spend the session on forces? My mock is on Thursday.", -2),
    ("tutor", "Yes. Please bring your last two marked papers and a calculator.", -2),
    ("student", "Thank you, see you at the library.", -1),
)


def _ensure_tutoring_subject(sm: sessionmaker[Session]) -> str:
    """The one subject the fixture uses, created only when the catalogue lacks it.

    Returns the name the database holds for it (a seeded catalogue's name wins
    over ``TUTORING_SUBJECT_NAME``), because screens print that name.
    """
    with sm.begin() as session:
        name = session.scalars(
            sa.select(Subject.name).where(Subject.code == TUTORING_SUBJECT_CODE)
        ).first()
        if name is None:
            session.add(Subject(code=TUTORING_SUBJECT_CODE, name=TUTORING_SUBJECT_NAME))
            return TUTORING_SUBJECT_NAME
        return name


def _create_tutor(
    sm: sessionmaker[Session],
    approvals: TutorApprovalRepository,
    spec: _TutorSeed,
    user_id: uuid.UUID,
    admin_id: uuid.UUID,
) -> uuid.UUID:
    """A tutor profile through the real services: create, availability, submit, approve.

    The draft tutor stops after availability, complete enough that the tutor's own
    first Submit works. ``indexable`` is switched off for the insufficient tutor
    afterwards: it is not a moderated field, so the profile stays listed.
    """
    profiles = TutorProfileRepository(sm)
    row = profiles.create(
        user_id,
        ProfileFields(
            public_first_name=spec.first_name,
            public_last_initial=spec.last_initial,
            headline=spec.headline,
            bio=spec.bio,
            qualification_note=None,
            subject_codes=(TUTORING_SUBJECT_CODE,),
            offers_virtual=True,
            offers_in_person=spec.offers_in_person,
            offers_other=False,
            other_mode_note=None,
            area_code=spec.area_code,
        ),
    )
    profiles.replace_availability(row.id, spec.rules)
    if spec.key == "draft":
        return row.id
    profiles.submit(row.id)
    approvals.approve(row.id, admin_user_id=admin_id, documents_seen=False, note=None)
    if spec.key == "insufficient":
        profiles.update(row.id, ProfileChanges(indexable=False))
    return row.id


def _seed_past_students(
    sm: sessionmaker[Session],
    attempts: AttemptRepository,
    *,
    run_tag: str,
    tutor_key: str,
    tutor_profile_id: uuid.UUID,
    cohort: tuple[PastStudentSpec, ...],
    now: datetime,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Each past student's account, completed session and graded attempts; ``(student, booking)``.

    The accounts are rows in ``public.users`` only (no sign-in), created
    ``TUTORING_ACCOUNT_AGE_DAYS`` before their first session and verified shortly
    after, so `tutoring_cohort_inputs` and the SQL cohort agree they are eligible.
    The grades go through `AttemptRepository.persist_correction` with an exact
    boundary, the one writer every other seeded attempt uses.
    """
    written: list[tuple[uuid.UUID, uuid.UUID]] = []
    for spec in cohort:
        start = tutoring_session_start(spec, now)
        student_id = uuid.uuid4()
        booking_id = uuid.uuid4()
        joined = start - timedelta(days=TUTORING_ACCOUNT_AGE_DAYS)
        with sm.begin() as session:
            session.add(
                User(
                    id=student_id,
                    email=f"past-{tutor_key}-{spec.key}-{run_tag}@{EMAIL_DOMAIN}",
                    role=Role.student,
                    display_name=f"Past Student {spec.key.upper()}",
                    email_verified_at=start - timedelta(days=TUTORING_VERIFIED_DAYS_BEFORE),
                    created_at=joined,
                    updated_at=joined,
                )
            )
            session.flush()
            session.add(
                TutorBooking(
                    id=booking_id,
                    tutor_profile_id=tutor_profile_id,
                    student_id=student_id,
                    requested_by_user_id=student_id,
                    requested_by_party=BookingParty.student,
                    subject_code=TUTORING_SUBJECT_CODE,
                    mode=TutoringMode.virtual,
                    starts_at=start,
                    ends_at=start + timedelta(minutes=TUTORING_SESSION_MINUTES),
                    state=BookingState.completed,
                    meeting_link=_TUTORING_LINK,
                    accepted_at=start - timedelta(days=1),
                    completed_at=start + timedelta(minutes=TUTORING_SESSION_MINUTES + 30),
                    completed_by_party=BookingParty.tutor,
                    created_at=start - timedelta(days=2),
                    updated_at=start + timedelta(minutes=TUTORING_SESSION_MINUTES + 30),
                )
            )
        for paper_number, grade, recorded_at in (
            (1, spec.before_grade, start - timedelta(days=TUTORING_BEFORE_DAYS)),
            (2, spec.during_grade, start + timedelta(days=TUTORING_DURING_DAYS)),
        ):
            if grade is None:
                continue
            attempts.persist_correction(
                user_id=str(student_id),
                report=accuracy_report_for_score(
                    (TUTORING_GRADE_PERCENTAGES[grade], grade),
                    paper_number=paper_number,
                    boundary_source="exact",
                ),
                recorded_at=recorded_at.isoformat(),
            )
        written.append((student_id, booking_id))
    return written


def _tutoring_booking_row(
    plan: BookingPlan,
    now: datetime,
    *,
    tutor_profile_id: uuid.UUID,
    tutor_user_id: uuid.UUID,
    student_id: uuid.UUID,
    requester_id: uuid.UUID,
) -> TutorBooking:
    """One planned booking with the timestamps its state needs (the table's CHECKs).

    Times are derived from ``plan`` and ``now`` only, so a re-run on another day
    produces the same shapes: a request made yesterday, an acceptance half an hour
    ago, an outcome half an hour after the session.
    """
    starts, ends = tutoring_booking_times(plan, now)
    created = min(now - timedelta(days=1), starts - timedelta(days=2))
    was_accepted = plan.state in {"accepted", "completed", "no_show"} or (
        plan.state == "cancelled" and plan.cancelled_by == "tutor"
    )
    accepted_at = min(now - timedelta(minutes=30), starts - timedelta(days=1))
    outcome_at = ends + timedelta(minutes=30)
    row = TutorBooking(
        id=uuid.uuid4(),
        tutor_profile_id=tutor_profile_id,
        student_id=student_id,
        requested_by_user_id=requester_id,
        requested_by_party=BookingParty(plan.requested_by),
        subject_code=TUTORING_SUBJECT_CODE,
        mode=TutoringMode(plan.mode),
        starts_at=starts,
        ends_at=ends,
        state=BookingState(plan.state),
        created_at=created,
    )
    latest = created
    if was_accepted:
        row.accepted_at = accepted_at
        latest = max(latest, accepted_at)
        if plan.mode == "virtual":
            row.meeting_link = _TUTORING_LINK
        else:
            row.location_detail = _TUTORING_PLACE
    if plan.state == "completed":
        row.completed_at = outcome_at
        row.completed_by_party = BookingParty.tutor
        latest = max(latest, outcome_at)
    elif plan.state == "no_show":
        row.no_show_marked_at = outcome_at
        latest = max(latest, outcome_at)
    elif plan.state == "declined":
        row.declined_at = accepted_at
        row.decline_reason = _TUTORING_DECLINE_REASON
        latest = max(latest, accepted_at)
    elif plan.state == "cancelled":
        if plan.cancelled_by is None or plan.cancelled_hours_ago is None:
            raise ValueError(f"cancelled plan {plan.key!r} needs cancelled_by and a time")
        cancelled_at = now - timedelta(hours=plan.cancelled_hours_ago)
        row.cancelled_at = cancelled_at
        row.cancelled_by_party = BookingParty(plan.cancelled_by)
        row.cancelled_by_user_id = tutor_user_id if plan.cancelled_by == "tutor" else student_id
        row.cancel_reason = _TUTORING_CANCEL_REASONS[plan.cancelled_by]
        latest = max(latest, cancelled_at)
    elif plan.state == "expired":
        row.expired_at = starts
        latest = max(latest, starts)
    row.updated_at = latest
    return row


def _tutor_view(
    account: dict[str, Any], profile_id: uuid.UUID, spec: _TutorSeed, *, indexable: bool, state: str
) -> dict[str, Any]:
    return {
        **account,
        "tutorProfileId": str(profile_id),
        "publicName": public_name(spec.first_name, spec.last_initial),
        "headline": spec.headline,
        "listingState": state,
        "indexable": indexable,
    }


def _figure_payload(outcome: SubjectOutcome) -> dict[str, Any]:
    """The expected figure as the contract states it (counts only, null when hidden)."""
    distribution, change = outcome.distribution, outcome.change
    return {
        "distributionState": distribution.state,
        "changeState": change.state,
        "nGraded": distribution.n_graded,
        "buckets": {b.grade: b.count for b in distribution.buckets},
        "nPaired": change.n_paired,
        "higher": change.higher,
        "same": change.same,
        "lower": change.lower,
    }


def seed_tutoring_fixture(
    sm: sessionmaker[Session],
    *,
    run_tag: str,
    now: datetime,
    accounts: TutoringSeedAccounts,
) -> dict[str, Any]:
    """Seed the tutoring marketplace and return the contract's ``tutoring`` group.

    ``accounts`` are already-created users (sign-in accounts need GoTrue, which
    this function does not touch, so a test can pass plain ``users`` rows). What
    is written, and how:

    * Three tutor profiles through `TutorProfileRepository` and
      `TutorApprovalRepository` (the real submit and approve, so approval events
      and snapshots exist): ``sufficient`` (listed, indexable), ``insufficient``
      (listed, opted out of indexing) and ``draft``.
    * Past students and their grades for the two outcome cohorts, so the
      sufficient tutor's figure shows and the other's does not
      (`TUTORING_SUFFICIENT_COHORT`, `TUTORING_INSUFFICIENT_COHORT`). The seed
      checks the database's own figures against `core.tutor_outcomes` and
      raises when they disagree, rather than shipping a fixture that quietly
      shows nothing.
    * `TUTORING_BOOKING_PLAN`: bookings in every effective state, written
      directly because the booking service refuses a start in the past.
    * Three reviews of the sufficient tutor, one text approved and one left in
      the moderation queue.
    * Grants through `TutorGrantRepository` (the child's live grant with three
      access-log rows, the child's ended grant, and a second live grant of the
      booking student to revoke), reports through `TutoringReportsRepository`
      (an open safety concern on a booking, a resolved one on a profile).

    Everything is namespaced by ``run_tag`` and the accounts passed in, like the
    rest of this seed; a second call with fresh accounts adds a second set.
    """
    subject_name = _ensure_tutoring_subject(sm)
    admin_id = uuid.UUID(accounts.platform_admin["userId"])
    student_id = uuid.UUID(accounts.student["userId"])
    child_id = uuid.UUID(accounts.child["userId"])
    parent_id = uuid.UUID(accounts.parent["userId"])
    approvals = TutorApprovalRepository(sm)
    attempts = AttemptRepository(sm)

    tutor_accounts = {
        "sufficient": accounts.tutor_sufficient,
        "insufficient": accounts.tutor_insufficient,
        "draft": accounts.tutor_draft,
    }
    profile_ids: dict[str, uuid.UUID] = {}
    for spec in _TUTOR_SEEDS:
        _log(f"Creating the {spec.key} tutor profile")
        profile_ids[spec.key] = _create_tutor(
            sm, approvals, spec, uuid.UUID(tutor_accounts[spec.key]["userId"]), admin_id
        )
    tutor_user_ids = {key: uuid.UUID(acct["userId"]) for key, acct in tutor_accounts.items()}

    _log("Seeding the two outcome cohorts (past students, completed sessions, exact grades)")
    cohort_a = _seed_past_students(
        sm,
        attempts,
        run_tag=run_tag,
        tutor_key="sufficient",
        tutor_profile_id=profile_ids["sufficient"],
        cohort=TUTORING_SUFFICIENT_COHORT,
        now=now,
    )
    _seed_past_students(
        sm,
        attempts,
        run_tag=run_tag,
        tutor_key="insufficient",
        tutor_profile_id=profile_ids["insufficient"],
        cohort=TUTORING_INSUFFICIENT_COHORT,
        now=now,
    )

    _log("Seeding bookings in every effective state")
    students = {"tutoring": student_id, "child": child_id}
    booking_ids: dict[str, str] = {}
    child_booking_ids: dict[str, str] = {}
    with sm.begin() as session:
        for who in (student_id, child_id):
            session.add(
                StudentTutoringPreferences(
                    user_id=who, safety_notice_acknowledged_at=now - timedelta(days=30)
                )
            )
        # The child signs up unverified like every student, but the tutoring routes a
        # student uses (the directory, booking, sharing) all need a verified email, so
        # the child's own journeys (share with a new tutor, shown to the parent on P-08)
        # cannot start without it. Mark it verified, as the booking student already is.
        session.execute(
            sa.update(User)
            .where(User.id == child_id, User.email_verified_at.is_(None))
            .values(email_verified_at=now - timedelta(days=30))
        )
        session.flush()
        rows: dict[str, TutorBooking] = {}
        for plan in TUTORING_BOOKING_PLAN:
            row = _tutoring_booking_row(
                plan,
                now,
                tutor_profile_id=profile_ids[plan.tutor],
                tutor_user_id=tutor_user_ids[plan.tutor],
                student_id=students[plan.student],
                requester_id=parent_id if plan.requested_by == "parent" else students[plan.student],
            )
            session.add(row)
            rows[f"{plan.student}:{plan.key}"] = row
            (booking_ids if plan.student == "tutoring" else child_booking_ids)[plan.key] = str(
                row.id
            )
        session.flush()
        completed = rows["tutoring:completed"]
        for author, body, days in _TUTORING_NOTES:
            at = completed.starts_at + timedelta(days=days)
            session.add(
                TutorBookingNote(
                    booking_id=completed.id,
                    author_user_id=student_id
                    if author == "student"
                    else tutor_user_ids["sufficient"],
                    author_party=BookingParty(author),
                    body=body,
                    created_at=at,
                    updated_at=at,
                )
            )

    _log("Reviewing the sufficient tutor (one text approved, one left to moderate)")
    reviews = TutorReviewRepository(sm)
    first = reviews.create_review(
        cohort_a[0][0], cohort_a[0][1], stars=5, text=_TUTORING_REVIEW_TEXTS["first"]
    )
    reviews.create_review(cohort_a[1][0], cohort_a[1][1], stars=4, text=None)
    third = reviews.create_review(
        cohort_a[2][0], cohort_a[2][1], stars=5, text=_TUTORING_REVIEW_TEXTS["third"]
    )
    reviews.moderate_review(
        first.review_id,
        admin_id,
        "approved",
        revision=text_revision(_TUTORING_REVIEW_TEXTS["first"]),
    )

    _log("Seeding grants and the tutor access log")
    grants = TutorGrantRepository(sm)
    tutor_a, tutor_b = profile_ids["sufficient"], profile_ids["insufficient"]
    live = grants.create(child_id, tutor_a).grant
    ended = grants.create(child_id, tutor_b).grant
    grants.revoke(child_id, ended.id)
    revocable = grants.create(student_id, tutor_a).grant
    name_a = public_name(_TUTOR_SEEDS[0].first_name, _TUTOR_SEEDS[0].last_initial)
    name_b = public_name(_TUTOR_SEEDS[1].first_name, _TUTOR_SEEDS[1].last_initial)
    live_visits: tuple[tuple[TutorAccessAction, int], ...] = (
        (TutorAccessAction.list, 9),
        (TutorAccessAction.detail, 6),
        (TutorAccessAction.detail, 2),
    )
    with sm.begin() as session:
        for grant_id, created_days in ((live.id, 12), (ended.id, 20), (revocable.id, 3)):
            session.execute(
                sa.text(
                    "UPDATE tutor_data_grants SET created_at = :created, updated_at = :created "
                    "WHERE id = :grant_id"
                ),
                {"grant_id": grant_id, "created": now - timedelta(days=created_days)},
            )
        session.execute(
            sa.text(
                "UPDATE tutor_data_grants SET revoked_at = :revoked, updated_at = :revoked "
                "WHERE id = :grant_id AND revoked_at IS NOT NULL"
            ),
            {"grant_id": ended.id, "revoked": now - timedelta(days=5)},
        )
        for grant_id, who, tutor_id, name, action, days in (
            *((live.id, child_id, tutor_a, name_a, a, d) for a, d in live_visits),
            (ended.id, child_id, tutor_b, name_b, TutorAccessAction.detail, 15),
            (ended.id, child_id, tutor_b, name_b, TutorAccessAction.detail, 8),
            (revocable.id, student_id, tutor_a, name_a, TutorAccessAction.detail, 1),
        ):
            at = now - timedelta(days=days)
            session.add(
                TutorAccessAudit(
                    grant_id=grant_id,
                    student_id=who,
                    tutor_profile_id=tutor_id,
                    tutor_public_name=name,
                    action=action,
                    accessed_at=at,
                    created_at=at,
                )
            )

    _log("Filing one open safety concern on a booking and one resolved report on a profile")
    reports = TutoringReportsRepository(sm)
    reporter = Reporter(user_id=student_id, party="student")
    open_report = reports.file(
        reporter,
        target_type=ReportTargetType.booking,
        target_id=uuid.UUID(booking_ids["completed"]),
        reason=ReportReason.safety_concern,
        details=_TUTORING_SAFETY_DETAILS,
    )
    resolved_report = reports.file(
        reporter,
        target_type=ReportTargetType.tutor_profile,
        target_id=tutor_b,
        reason=ReportReason.spam,
        details=_TUTORING_SPAM_DETAILS,
    )
    reports.resolve(
        resolved_report.report_id,
        admin_user_id=admin_id,
        resolution=ReportResolution.dismissed,
        note="Checked the profile. Nothing to action.",
    )

    _log("Checking the database's outcome figures against core.tutor_outcomes")
    outcomes_repo = TutorOutcomesRepository(sm)
    expected = {
        "sufficient": tutoring_expected_outcome(TUTORING_SUFFICIENT_COHORT, now),
        "insufficient": tutoring_expected_outcome(TUTORING_INSUFFICIENT_COHORT, now),
    }
    for key, tutor_id in (("sufficient", tutor_a), ("insufficient", tutor_b)):
        seen = outcomes_repo.outcomes_for_viewer(tutor_id, child_id, Role.student)
        if seen is None or [f.outcome for f in seen.subjects] != [expected[key]]:
            raise RuntimeError(
                f"The {key} tutor's outcome figure in the database is not the one "
                f"core.tutor_outcomes gives the seeded cohort ({expected[key]})."
            )

    def view(key: str, spec: _TutorSeed, state: str, indexable: bool) -> dict[str, Any]:
        return _tutor_view(
            tutor_accounts[key], profile_ids[key], spec, indexable=indexable, state=state
        )

    return {
        "subjectCode": TUTORING_SUBJECT_CODE,
        "subjectName": subject_name,
        "platformAdmin": accounts.platform_admin,
        "tutors": {
            "sufficient": view("sufficient", _TUTOR_SEEDS[0], "listed", True),
            "insufficient": view("insufficient", _TUTOR_SEEDS[1], "listed", False),
            "draft": view("draft", _TUTOR_SEEDS[2], "draft", True),
        },
        "student": accounts.student,
        "discover": {"student": accounts.discover, "rival": accounts.rival},
        "bookings": {**booking_ids, "child": child_booking_ids},
        "grants": {
            "live": {
                "grantId": str(live.id),
                "studentUserId": str(child_id),
                "tutorProfileId": str(tutor_a),
                "accessLogCount": len(live_visits),
            },
            "ended": {
                "grantId": str(ended.id),
                "studentUserId": str(child_id),
                "tutorProfileId": str(tutor_b),
            },
            "revocable": {
                "grantId": str(revocable.id),
                "studentUserId": str(student_id),
                "tutorProfileId": str(tutor_a),
            },
        },
        "reports": {
            "openSafety": {
                "reportId": str(open_report.report_id),
                "bookingId": booking_ids["completed"],
            },
            "resolved": {
                "reportId": str(resolved_report.report_id),
                "tutorProfileId": str(tutor_b),
            },
        },
        "reviews": {
            "approvedReviewId": str(first.review_id),
            "pendingReviewId": str(third.review_id),
        },
        "outcomes": {
            "sufficient": _figure_payload(expected["sufficient"]),
            "insufficient": _figure_payload(expected["insufficient"]),
        },
    }


def _seed_mark_papers(
    teacher: dict[str, Any], class_service: ClassService, run_tag: str
) -> dict[str, Any]:
    """The seeded teacher's papers in every Mark papers lifecycle state.

    ``processing`` (in a batch, cover not read yet, so its link reads ``reading``), ``review``
    (graded, one open review item, link ``weak``), ``waiting`` (graded, nothing open, batch not
    released) and ``released`` (batch released, linked to a dedicated student in a dedicated
    class, so the student's attempt exists). The student and class are new on purpose: they
    stay out of the roster class, whose figures ``teacher-journey.spec.ts`` pins.
    """
    teacher_uuid = uuid.UUID(teacher["userId"])
    repo = deps.get_teacher_paper_repo()
    student = _signup_account("mark-papers-student", Role.student, run_tag)
    student_uuid = uuid.UUID(student["userId"])
    klass = class_service.create_class(teacher_uuid, f"Zz Mark Papers Class {run_tag}")
    assert klass.join_code is not None  # noqa: S101 - always generated, see create_class
    class_service.join_by_code(student_uuid, klass.join_code)

    def upload(name: str, *, batch_id: uuid.UUID | None = None) -> uuid.UUID:
        paper_id = uuid.uuid4()
        repo.create(
            paper_id=paper_id,
            uploaded_by=teacher_uuid,
            storage_path=f"teacher/{teacher_uuid}/{paper_id.hex}/scan.pdf",
            scheme_storage_path=None,
            original_filename=name,
            content_type="application/pdf",
            byte_size=4096,
            batch_id=batch_id,
            own_batch=batch_id is None,
        )
        return paper_id

    def batch_of(paper_id: uuid.UUID) -> uuid.UUID:
        row = repo.get_visible(paper_id, viewer_id=teacher_uuid, viewer_role=Role.teacher)
        assert row is not None and row.batch_id is not None  # noqa: S101 - own_batch above
        return row.batch_id

    def finish(paper_id: uuid.UUID, report: AccuracyReport) -> None:
        assert repo.claim_run(paper_id)  # noqa: S101 - a fresh paper is always claimable
        repo.finish(paper_id, report, run_token=repo.run_token(paper_id))

    # Queued papers appear in the marking step too. Without a claimed run, this
    # fixture cannot turn into a stale worker failure while the suite is running.
    processing = upload("e2e-marking.pdf")

    review = upload("e2e-needs-review.pdf")
    finish(
        review,
        accuracy_report_for_score(
            (60.0, "C"),
            paper_number=1,
            confidence=ConfidenceBand.LOW,
            confidence_score=0.5,
            needs_teacher_review=True,
        ),
    )
    waiting = upload("e2e-waiting.pdf")
    finish(waiting, accuracy_report_for_score((85.0, "A"), paper_number=2))
    released = upload("e2e-released.pdf")
    finish(released, accuracy_report_for_score((78.0, "B"), paper_number=3))

    released_batch = batch_of(released)
    with get_sessionmaker().begin() as session:
        for paper_id, state in (
            (review, "weak"),
            (waiting, "declined"),
        ):
            session.execute(
                sa.text("UPDATE teacher_papers SET link_state = :s WHERE id = :i"),
                {"s": state, "i": paper_id},
            )
        session.execute(
            sa.text(
                "UPDATE teacher_papers SET link_state = 'confirmed', student_id = :st WHERE id = :i"
            ),
            {"st": student_uuid, "i": released},
        )
    deps.get_upload_batch_repo().release(released_batch, actor_id=teacher_uuid)
    attempt_id = repo.sync_released_attempt(released)
    if attempt_id is None:
        raise RuntimeError("The released mark-papers paper did not get its student attempt")
    with get_sessionmaker()() as session:
        item_id = session.scalars(
            sa.text(
                "SELECT id FROM review_queue WHERE teacher_paper_id = :i AND status = 'open' "
                "ORDER BY created_at, id LIMIT 1"
            ),
            {"i": review},
        ).one()
    return {
        "student": student,
        "processingPaperId": str(processing),
        "reviewPaperId": str(review),
        "reviewItemId": str(item_id),
        "waitingPaperId": str(waiting),
        "releasedPaperId": str(released),
        "releasedBatchId": str(released_batch),
        "releasedAttemptId": str(attempt_id),
    }


def seed(*, run_tag: str | None = None) -> dict[str, Any]:
    """Seed the live stack end to end and return the output-contract payload.

    Requires a reachable local Supabase stack (GoTrue + Postgres) configured
    exactly as ``lemely.web.deps`` expects it for the real app.
    """
    run_tag = run_tag or default_run_tag()
    now = datetime.now(UTC)
    _log(f"Seeding run {run_tag} at {now.isoformat()}")

    class_service = deps.get_class_service()
    parent_link_service = deps.get_parent_link_service()
    invite_service = deps.get_invite_service()
    attempt_repo = deps.get_attempt_repo()
    review_service = deps.get_review_service()
    question_bank_service = deps.get_question_bank_service()
    quiz_service = deps.get_quiz_service()
    quiz_taking_service = deps.get_quiz_taking_service()
    quiz_marking_service = deps.get_quiz_marking_service()
    placement_service = deps.get_placement_service()
    student_profile_service = deps.get_student_profile_service()
    practice_service = deps.get_practice_service()
    flashcard_service = deps.get_flashcard_service()
    study_plan_service = deps.get_study_plan_service()

    teacher = _signup_account("teacher", Role.teacher, run_tag)
    school_admin = _signup_account("admin", Role.school_admin, run_tag)
    school_with_seats = _provision_school_with_admin(run_tag)

    declining = _signup_account("declining", Role.student, run_tag)
    inactive = _signup_account("inactive", Role.student, run_tag)
    control = _signup_account("control", Role.student, run_tag)
    corrected = _signup_account("corrected", Role.student, run_tag)
    below_target = _signup_account("below-target", Role.student, run_tag)

    _log("Signing up the empty teacher (no classes) and empty parent (no linked children)")
    empty_teacher = _signup_account("empty-teacher", Role.teacher, run_tag)
    empty_parent = _signup_account("empty-parent", Role.parent, run_tag, email_verified=True)
    # Deliberately no ParentLinkService.link_in_session call — this account
    # must stay genuinely childless for the `empty` parent-portal screenshot
    # capture.

    _log("Creating class and enrolling the at-risk roster")
    class_row = class_service.create_class(
        uuid.UUID(teacher["userId"]), f"P3.10 Seed Class {run_tag}"
    )
    assert class_row.join_code is not None  # noqa: S101 - always generated, see create_class
    for student in (declining, inactive, control):
        class_service.join_by_code(uuid.UUID(student["userId"]), class_row.join_code)

    _log(
        "Creating the SECOND class (same teacher) and enrolling the below-target student — "
        "kept out of the roster class so teacher-journey.spec.ts's derived numbers "
        "(3 students / 69% average / 2 at risk) stay the roster's own"
    )
    # Named "P4.11 …" rather than "P3.10 …" so it can never sort ahead of the
    # roster class in any list rendered by name. `teacher-journey.spec.ts`
    # selects its row with `filter({ hasText: seedClass.name })` and indexes
    # cells *within that row*, so ordering is not actually load-bearing there —
    # but the classes list is a positional table and a future assertion could
    # reasonably index it, so the ordering is made deterministic rather than
    # left to chance.
    below_target_class_row = class_service.create_class(
        uuid.UUID(teacher["userId"]), f"P4.11 Below-Target Class {run_tag}"
    )
    assert below_target_class_row.join_code is not None  # noqa: S101 - see create_class
    class_service.join_by_code(uuid.UUID(below_target["userId"]), below_target_class_row.join_code)

    _log(
        f"Setting the below-target student's {SUBJECT_CODE} target grade to "
        f"{BELOW_TARGET_GRADE} and persisting one recent {BELOW_TARGET_SCORE[1]}-grade attempt"
    )
    below_target_uuid = uuid.UUID(below_target["userId"])
    student_profile_service.mark_onboarding_complete(below_target_uuid)
    student_profile_service.upsert_enrolment(
        below_target_uuid, SUBJECT_CODE, target_grade=BELOW_TARGET_GRADE
    )
    _persist_attempts(below_target["userId"], [BELOW_TARGET_SCORE], [below_target_recorded_at(now)])

    _log("Persisting the declining-trend run (single subject, 3 papers)")
    student_profile_service.mark_onboarding_complete(declining["userId"])
    _persist_attempts(declining["userId"], DECLINING_SCORES, declining_recorded_ats(now))

    _log(
        "Persisting the >=14-day-inactive attempt (deliberately LOW-confidence: T-08's "
        "real review-queue item, same score/date as always, now with a per-point "
        "verdict ledger — task #66)"
    )
    # "inactive" describes this account's last-activity gap (>=14 days), not its
    # onboarding state — it must be onboarded like the others so any /student/*
    # spec driving it doesn't get bounced to /student/onboard.
    student_profile_service.mark_onboarding_complete(inactive["userId"])
    _log(
        "Storing a real scan behind the inactive attempt (task #72), so its "
        "review item's source_box resolves to an actual crop"
    )
    inactive_uuid = uuid.UUID(inactive["userId"])
    inactive_upload_id = uuid.uuid4()
    inactive_scan_object_path = f"students/{inactive_uuid}/{inactive_upload_id.hex}/scan.pdf"
    inactive_scan_bytes = review_item_source_scan("a")
    with get_sessionmaker()() as upload_session, upload_session.begin():
        upload_session.add(
            Upload(
                id=inactive_upload_id,
                user_id=inactive_uuid,
                storage_path=inactive_scan_object_path,
                original_filename="scan.pdf",
                content_type="application/pdf",
                byte_size=len(inactive_scan_bytes),
                # This attempt is already fully marked by the time this row is
                # written -- `pending` (the server default) would misstate a
                # fixture that never goes through the real extract/grade
                # pipeline this status otherwise tracks.
                status=UploadStatus.complete,
            )
        )
    # The same backend `lemely.web.deps.get_storage_backend` hands the running
    # app (`local` by default -- `StorageSettings`'s own doc), so a crop
    # request against this item during an e2e run finds a real object, not a
    # 404 from a box with nothing behind it.
    deps.get_storage_backend().upload(
        deps.get_settings().storage.bucket,
        inactive_scan_object_path,
        inactive_scan_bytes,
        "application/pdf",
    )

    inactive_attempt_id = attempt_repo.persist_correction(
        user_id=inactive["userId"],
        report=inactive_review_report(),
        upload_id=inactive_upload_id,
        recorded_at=inactive_recorded_at(now).isoformat(),
        mark_scheme=review_item_scheme(),
    )

    _log("Persisting the healthy control's improving run")
    student_profile_service.mark_onboarding_complete(control["userId"])
    _persist_attempts(control["userId"], CONTROL_SCORES, control_recorded_ats(now))

    _log("Persisting the standalone corrected paper")
    student_profile_service.mark_onboarding_complete(corrected["userId"])
    corrected_attempt_ids = _persist_attempts(
        corrected["userId"], [CORRECTED_SCORE], [corrected_recorded_at(now)]
    )

    self_review = _signup_account("self-review", Role.student, run_tag)
    self_review_uuid = uuid.UUID(self_review["userId"])
    # Onboarding-complete, same as `below_target`/the placement/practice
    # accounts below: `StudentLayout`'s gate (`studentOnboardingRedirect` in
    # `web/src/portals/student/index.tsx`) sends ANY route under `/student`
    # to `/student/onboard` once `GET /me/student-profile` has created a
    # profile row with `onboarding_completed_at` still NULL — which a first
    # `GET` does unconditionally. Skipping this call left `self-review.spec.ts`
    # bounced to onboarding on its very first navigation to
    # `/student/result/0`; a student revisiting a marked paper has plainly
    # been through onboarding already.
    student_profile_service.mark_onboarding_complete(self_review_uuid)
    _log("Persisting the self-review student's point-based, low-confidence paper")
    self_review_attempt_id = attempt_repo.persist_correction(
        user_id=self_review["userId"],
        report=self_review_report(),
        recorded_at=corrected_recorded_at(now).isoformat(),
        mark_scheme=self_review_scheme(),
    )

    # Lane L7 (S1 result). Its own teacher and class, so no roster count an
    # existing spec asserts can move, and the challenge the spec sends lands in a
    # queue no other spec reads.
    s1_student = _signup_account("s1", Role.student, run_tag)
    s1_teacher = _signup_account("s1-teacher", Role.teacher, run_tag)
    s1_payload = seed_s1_student(
        student=s1_student,
        teacher=s1_teacher,
        run_tag=run_tag,
        recorded_at=corrected_recorded_at(now),
        class_service=class_service,
        attempt_repo=attempt_repo,
        review_service=review_service,
        student_profile_service=student_profile_service,
    )

    parent_account = _signup_account("parent", Role.parent, run_tag, email_verified=True)
    declining_uuid = uuid.UUID(declining["userId"])
    parent_uuid = uuid.UUID(parent_account["userId"])
    _log(f"Linking parent {parent_uuid} to the declining student")
    # `link_in_session` takes an already-open session because its one
    # production caller, `InviteService.redeem`, needs the link and the
    # invite's redemption committed in one transaction. This script has no
    # invite to redeem here (the invite it mints below is deliberately
    # reusable and left unredeemed, for `parent-journey.spec.ts` to redeem
    # itself), so it opens and commits a single-purpose transaction of its own.
    with get_sessionmaker()() as link_session, link_session.begin():
        parent_link_service.link_in_session(link_session, parent_uuid, declining_uuid)

    _log("Minting the declining student's reusable parent invite code")
    declining_parent_invite = invite_service.get_or_create_parent_code(declining_uuid)

    # A SECOND student whose only job is to be joined through its parent code by
    # `parent-journey.spec.ts` (a). No parent is linked to it. Redeeming the
    # `declining` code instead would link a second parent to the seeded parent's
    # child, and the seeded parent is then told ("A parent was added", SPEC §b.4),
    # which fills the inbox that `staff-inbox.spec.ts` asserts is empty.
    _log("Signing up the invite-only student (a parent code, no linked parent)")
    invite_only = _signup_account("invite-only", Role.student, run_tag)
    invite_only_uuid = uuid.UUID(invite_only["userId"])
    student_profile_service.mark_onboarding_complete(invite_only_uuid)
    invite_only_parent_invite = invite_service.get_or_create_parent_code(invite_only_uuid)

    _log("Locating the review-queue row the inactive attempt's fan-out created (T-08)")
    review_rows = review_service.list_queue(
        uuid.UUID(teacher["userId"]),
        Role.teacher,
        class_id=class_row.class_id,
        reason="low_confidence",
    ).rows
    review_rows = [r for r in review_rows if r.attempt_id == inactive_attempt_id]
    if len(review_rows) != 1:
        raise RuntimeError(
            f"Expected exactly 1 low_confidence review-queue row for attempt "
            f"{inactive_attempt_id}, found {len(review_rows)} — REVIEW_ITEM_CONFIDENCE_SCORE "
            "may no longer be below REVIEW_CONFIDENCE_THRESHOLD."
        )
    review_item_row = review_rows[0]

    _log(
        "Signing up a legacy-review student and persisting a SECOND, deliberately "
        "verdict-free and rationale-free low-confidence attempt (task #67's other "
        "T-08 review-queue row -- the shape every row has in production today, "
        "since equivalence_gate defaults off)"
    )
    legacy_review = _signup_account("legacy-review", Role.student, run_tag)
    # A dedicated THIRD class -- never the roster class (`class_row`, whose
    # 3-student/69%-average/2-at-risk figures `teacher-journey.spec.ts`
    # hardcodes) and never the below-target class (`below_target_class_row`,
    # a different rule's own single-purpose fixture) -- so this student's
    # presence can never move a number an existing spec already asserts.
    legacy_review_class_row = class_service.create_class(
        uuid.UUID(teacher["userId"]), f"P67 Legacy Review Class {run_tag}"
    )
    assert legacy_review_class_row.join_code is not None  # noqa: S101 - always generated, see create_class
    class_service.join_by_code(
        uuid.UUID(legacy_review["userId"]), legacy_review_class_row.join_code
    )
    legacy_review_report = accuracy_report_for_score(
        LEGACY_REVIEW_SCORE,
        paper_number=1,
        confidence=ConfidenceBand.LOW,
        confidence_score=LEGACY_REVIEW_CONFIDENCE_SCORE,
        needs_teacher_review=True,
        # Deliberately NEITHER matched_point_ids NOR point_verdicts: the
        # legacy shape this row exists to seed has neither, so
        # derive_point_rows leaves every point's verdict AND rationale None.
    )
    legacy_review_attempt_id = attempt_repo.persist_correction(
        user_id=legacy_review["userId"],
        report=legacy_review_report,
        recorded_at=legacy_review_recorded_at(now).isoformat(),
        mark_scheme=legacy_review_scheme(),
    )

    _log("Locating the review-queue row the legacy-review attempt's fan-out created (task #67)")
    legacy_review_rows = review_service.list_queue(
        uuid.UUID(teacher["userId"]),
        Role.teacher,
        class_id=legacy_review_class_row.class_id,
        reason="low_confidence",
    ).rows
    legacy_review_rows = [r for r in legacy_review_rows if r.attempt_id == legacy_review_attempt_id]
    if len(legacy_review_rows) != 1:
        raise RuntimeError(
            f"Expected exactly 1 low_confidence review-queue row for attempt "
            f"{legacy_review_attempt_id}, found {len(legacy_review_rows)} — "
            "LEGACY_REVIEW_CONFIDENCE_SCORE may no longer be below REVIEW_CONFIDENCE_THRESHOLD."
        )
    legacy_review_item_row = legacy_review_rows[0]

    _log(
        "Signing up a rationale-only-review student and persisting a THIRD low-confidence "
        "attempt whose one point carries a marker's rationale (point_notes) but no verdict "
        "-- the shape production ships whenever a marker writes a note without "
        "equivalence_gate on, and the shape MarkerVerdicts' widened guard exists to render"
    )
    rationale_only_review = _signup_account("rationale-only-review", Role.student, run_tag)
    # A dedicated FOURTH class -- never the roster class, the below-target
    # class, or the legacy-review class -- so this student's presence can
    # never move a number an existing spec already asserts.
    rationale_only_review_class_row = class_service.create_class(
        uuid.UUID(teacher["userId"]), f"Rationale Only Review Class {run_tag}"
    )
    assert rationale_only_review_class_row.join_code is not None  # noqa: S101 - always generated, see create_class
    class_service.join_by_code(
        uuid.UUID(rationale_only_review["userId"]), rationale_only_review_class_row.join_code
    )
    _log(
        "Storing a second, visually distinct scan behind the rationale-only "
        "attempt (C1 review of task #72), so the navigation test has two "
        "boxed items whose crops are tellable apart"
    )
    rationale_only_upload_id = uuid.uuid4()
    rationale_only_uuid = uuid.UUID(rationale_only_review["userId"])
    rationale_only_scan_object_path = (
        f"students/{rationale_only_uuid}/{rationale_only_upload_id.hex}/scan.pdf"
    )
    rationale_only_scan_bytes = review_item_source_scan("b")
    with (
        get_sessionmaker()() as rationale_only_upload_session,
        rationale_only_upload_session.begin(),
    ):
        rationale_only_upload_session.add(
            Upload(
                id=rationale_only_upload_id,
                user_id=rationale_only_uuid,
                storage_path=rationale_only_scan_object_path,
                original_filename="scan.pdf",
                content_type="application/pdf",
                byte_size=len(rationale_only_scan_bytes),
                # See the `inactive` upload's own comment above -- same reason.
                status=UploadStatus.complete,
            )
        )
    deps.get_storage_backend().upload(
        deps.get_settings().storage.bucket,
        rationale_only_scan_object_path,
        rationale_only_scan_bytes,
        "application/pdf",
    )

    rationale_only_review_report = accuracy_report_for_score(
        RATIONALE_ONLY_REVIEW_SCORE,
        paper_number=1,
        confidence=ConfidenceBand.LOW,
        confidence_score=RATIONALE_ONLY_REVIEW_CONFIDENCE_SCORE,
        needs_teacher_review=True,
        point_notes=rationale_only_review_point_notes(),
        # Deliberately no matched_point_ids/point_verdicts -- see
        # rationale_only_review_point_notes()'s own docstring.
        source_box=REVIEW_ITEM_SOURCE_BOX,
    )
    rationale_only_review_attempt_id = attempt_repo.persist_correction(
        user_id=rationale_only_review["userId"],
        report=rationale_only_review_report,
        upload_id=rationale_only_upload_id,
        recorded_at=rationale_only_review_recorded_at(now).isoformat(),
        mark_scheme=rationale_only_review_scheme(),
    )

    _log("Locating the review-queue row the rationale-only-review attempt's fan-out created")
    rationale_only_review_rows = review_service.list_queue(
        uuid.UUID(teacher["userId"]),
        Role.teacher,
        class_id=rationale_only_review_class_row.class_id,
        reason="low_confidence",
    ).rows
    rationale_only_review_rows = [
        r for r in rationale_only_review_rows if r.attempt_id == rationale_only_review_attempt_id
    ]
    if len(rationale_only_review_rows) != 1:
        raise RuntimeError(
            f"Expected exactly 1 low_confidence review-queue row for attempt "
            f"{rationale_only_review_attempt_id}, found {len(rationale_only_review_rows)} — "
            "RATIONALE_ONLY_REVIEW_CONFIDENCE_SCORE may no longer be below "
            "REVIEW_CONFIDENCE_THRESHOLD."
        )
    rationale_only_review_item_row = rationale_only_review_rows[0]

    _log("Seeding the quiz's question bank (generated rows, paper_id=None — D3.7)")
    teacher_uuid = uuid.UUID(teacher["userId"])
    question_bank_service.add_questions(build_quiz_bank_questions(teacher_uuid))

    _log("Building and assigning the quiz")
    quiz_row = quiz_service.create_quiz(teacher_uuid, SUBJECT_CODE, f"P3.10 Seed Quiz {run_tag}")
    quiz_service.patch_draft(
        teacher_uuid,
        quiz_row.quiz_id,
        pool_source=QuestionSource.generated,
        requested_count=QUIZ_REQUESTED_COUNT,
        builder_step=4,
    )
    generation = quiz_service.generate_questions(teacher_uuid, quiz_row.quiz_id)
    if generation.shortfall:
        raise RuntimeError(
            f"Quiz question-bank shortfall {generation.shortfall} — QUIZ_BANK_BANDS/"
            f"QUIZ_REQUESTED_COUNT have drifted from allocate_difficulty(None, "
            f"{QUIZ_REQUESTED_COUNT})'s split; re-derive both together."
        )
    assignment_row = quiz_service.create_assignment(
        teacher_uuid, Role.teacher, quiz_row.quiz_id, class_row.class_id
    )

    _log(
        "Submitting the quiz as the control student, every answer deliberately wrong "
        "(see wrong_mcq_answer's docstring), then marking it — MCQ-only: zero Gemini calls"
    )
    control_uuid = uuid.UUID(control["userId"])
    quiz_taking_service.get_take(control_uuid, assignment_row.assignment_id)
    quiz_detail = quiz_service.get_quiz(teacher_uuid, quiz_row.quiz_id)
    included_questions = [
        q for q in quiz_detail.questions if q.status == QuizQuestionStatus.included
    ]
    for q in included_questions:
        # Every seeded row is MCQ (build_quiz_bank_questions), so this always holds.
        assert q.mcq_answer is not None  # noqa: S101
        quiz_taking_service.save_answer(
            control_uuid,
            assignment_row.assignment_id,
            q.question_ref,
            answer_text=wrong_mcq_answer(q.mcq_answer),
        )
    submit_result = quiz_taking_service.submit(control_uuid, assignment_row.assignment_id)
    mark_result = quiz_marking_service.mark_submission(submit_result.submission_id)
    if mark_result.status.value != "marked":
        _log(
            f"WARNING: quiz submission {submit_result.submission_id} did not mark "
            f"(status={mark_result.status.value}, error={mark_result.marking_error!r}) — "
            "T-10 will see an unmarked submission; not faked as marked."
        )

    # P4.9 chunk C: drop any PREVIOUS run's fixture rows before seeding this
    # run's. Without this the bank grows by 24 rows every run — the prompts
    # carry no run tag, and a student's practice/placement pool is scoped by
    # subject+paper, never by run — so the "hermetic 24-row Paper 2 bank
    # (6 rows/topic x 4 topics)" that PRACTICE_SET_COUNT and the placement
    # assembly are both reasoned against was only ever true on a virgin
    # database. It silently became a 48-, 72-, 96-row bank.
    #
    # That is not cosmetic: S-20's `insufficient_pool` capture is the first
    # state whose truth depends on the pool's SIZE (6 available < 10 requested
    # at the screen's default count). Once two runs had accumulated, the weak
    # topic held 12+ rows, the shortfall panel stopped rendering, and the audit
    # route timed out — a gate that passed on a fresh DB and failed ever after.
    # `question_bank` is referenced only by `quiz_questions.question_bank_id`
    # ON DELETE SET NULL, so retiring an earlier run's rows cannot orphan a
    # foreign key; those runs' quizzes are dead fixture data already.
    with get_sessionmaker()() as purge_session:
        purged = len(
            purge_session.execute(
                sa_delete(QuestionBank)
                .where(QuestionBank.prompt.contains(PLACEMENT_PROMPT_MARKER))
                .returning(QuestionBank.id)
            ).all()
        )
        purge_session.commit()
    _log(f"Purged {purged} placement fixture bank row(s) from previous seed runs")

    _log(
        "Seeding the placement-eligible 0625 past-paper bank (P4.8 chunk C) — real "
        "Subject/Paper rows via link_past_paper_rows(), never a hand-inserted one"
    )
    placement_bank_rows = build_placement_bank_questions(run_tag)
    question_bank_service.add_questions(placement_bank_rows)
    paper_link_outcome = question_bank_service.link_past_paper_rows()
    if paper_link_outcome.linked < len(placement_bank_rows):
        raise RuntimeError(
            f"Expected all {len(placement_bank_rows)} placement bank rows to link to a "
            f"Paper row, but only {paper_link_outcome.linked} did "
            f"(unparseable={paper_link_outcome.unparseable}, "
            f"no_subject_taxonomy={paper_link_outcome.no_subject_taxonomy}) — "
            "build_placement_paper_stem() may no longer parse as a CAIE question-paper "
            "filename."
        )

    _log(
        "Signing up the four placement-state accounts — distinct students per state "
        "(D4.6 §4's own-prior-placement exclusion forbids reusing one account across states)"
    )
    placement_unonboarded = _signup_account("placement-unonboarded", Role.student, run_tag)
    placement_available = _signup_account("placement-available", Role.student, run_tag)
    placement_in_progress = _signup_account("placement-in-progress", Role.student, run_tag)
    placement_completed = _signup_account("placement-completed", Role.student, run_tag)

    _log(
        "Onboarding + enrolling in 0625 the three placement accounts that need it — "
        "placement-unonboarded stays untouched so S-01/S-02 see a genuine first-run state. "
        f"Papers pinned to [{PLACEMENT_PAPER_NUMBER}] so the eligible pool is this seed's "
        "own MCQ rows only (see PLACEMENT_PAPER_NUMBER)"
    )
    for account in (placement_available, placement_in_progress, placement_completed):
        account_uuid = uuid.UUID(account["userId"])
        student_profile_service.mark_onboarding_complete(account_uuid)
        student_profile_service.upsert_enrolment(account_uuid, PLACEMENT_SUBJECT_CODE)
        # D4.9: an empty paper set means "not answered" and imposes NO restriction,
        # so this call is what actually narrows the pool. Without it the assembled
        # placement draws from the real ingested corpus too.
        student_profile_service.set_enrolment_papers(
            account_uuid, PLACEMENT_SUBJECT_CODE, [PLACEMENT_PAPER_NUMBER]
        )

    _log("Creating (never submitting) placement-in-progress's placement test — S-04")
    in_progress_uuid = uuid.UUID(placement_in_progress["userId"])
    in_progress_created = placement_service.create(in_progress_uuid, PLACEMENT_SUBJECT_CODE)

    _log(
        "Creating, taking, submitting and marking placement-completed's placement test — S-05, "
        "through the real /api/student/quizzes take/submit repos and QuizMarkingService, "
        "never a hand-inserted mark"
    )
    completed_uuid = uuid.UUID(placement_completed["userId"])
    completed_created = placement_service.create(completed_uuid, PLACEMENT_SUBJECT_CODE)
    take_detail = quiz_taking_service.get_take(completed_uuid, completed_created.assignment_id)
    foreign = [
        q.question_ref for q in take_detail.questions if not is_placement_seed_prompt(q.prompt)
    ]
    if foreign:
        # The hermeticity guard PLACEMENT_PAPER_NUMBER's note promises. Answering a
        # question this seed did not author is what previously (a) billed a live
        # Gemini call per theory question drawn from the real corpus and (b) scored
        # the "one deliberate mistake" student 6/16 instead of 14/16. Fail loudly
        # rather than silently reproduce either.
        raise RuntimeError(
            f"Placement assembled {len(foreign)} question(s) this seed did not author "
            f"({', '.join(foreign)}) — the eligible pool is no longer hermetic. Something "
            f"has ingested real 0625 Paper {PLACEMENT_PAPER_NUMBER} questions into "
            "question_bank; see PLACEMENT_PAPER_NUMBER for why that breaks S-05 and costs "
            "real Gemini budget."
        )
    for position, question in enumerate(take_detail.questions):
        # First question deliberately wrong, mirroring
        # tests/test_placement_repo.py::test_create_take_submit_mark_end_to_end — a
        # perfect score produces no WeaknessRecord at all (group_weak_areas excludes
        # any topic with zero net lost marks), and S-05's topic breakdown needs one.
        answer = wrong_mcq_answer(PLACEMENT_MCQ_ANSWER) if position == 0 else PLACEMENT_MCQ_ANSWER
        quiz_taking_service.save_answer(
            completed_uuid,
            completed_created.assignment_id,
            question.question_ref,
            answer_text=answer,
        )
    completed_submit = quiz_taking_service.submit(completed_uuid, completed_created.assignment_id)
    completed_mark = quiz_marking_service.mark_submission(completed_submit.submission_id)
    if completed_mark.status.value != "marked":
        raise RuntimeError(
            f"Placement submission {completed_submit.submission_id} did not mark "
            f"(status={completed_mark.status.value}, error={completed_mark.marking_error!r}) — "
            "S-05 needs a real marked result, not an unmarked one; this account's whole "
            "purpose is to provide it."
        )
    completed_result = placement_service.result(completed_uuid, completed_created.assignment_id)
    if not completed_result.marked:  # pragma: no cover - contradicts the check just above
        raise RuntimeError(
            "PlacementService.result reports marked=False immediately after a 'marked' "
            "QuizMarkingService outcome — investigate before trusting S-05's seed data."
        )

    students = {
        "declining": {
            **declining,
            "expectedAtRiskReasons": [AtRiskReason.DECLINING_TREND.value],
            "parentInviteCode": declining_parent_invite.code,
        },
        "inviteOnly": {
            **invite_only,
            "parentInviteCode": invite_only_parent_invite.code,
        },
        "inactive": {
            **inactive,
            "expectedAtRiskReasons": [AtRiskReason.INACTIVE.value],
        },
        "control": {
            **control,
            "expectedAtRiskReasons": [],
        },
        "correctedPaper": {
            **corrected,
            "expectedAtRiskReasons": [],
            "correctedPaperId": str(corrected_attempt_ids[0]),
        },
        "selfReview": {
            **self_review,
            "expectedAtRiskReasons": [],
            "selfReviewAttemptId": str(self_review_attempt_id),
        },
        "s1": s1_payload,
        "belowTarget": {
            **below_target,
            "expectedAtRiskReasons": [AtRiskReason.BELOW_TARGET.value],
            "targetGrade": BELOW_TARGET_GRADE,
            "predictedGrade": BELOW_TARGET_SCORE[1],
            "positionsBelow": BELOW_TARGET_POSITIONS_BELOW,
            # This account's own class, NOT `class` above — see the module
            # docstring for why it is deliberately not in the roster.
            "classId": str(below_target_class_row.class_id),
            "className": below_target_class_row.name,
        },
    }
    parent = {**parent_account, "linkedStudent": "declining"}
    class_dict = {
        "classId": str(class_row.class_id),
        "name": class_row.name,
        "joinCode": class_row.join_code,
    }
    review_item = {
        "itemId": str(review_item_row.item_id),
        "attemptId": str(review_item_row.attempt_id),
        "studentKey": "inactive",
        # Task #67: a SECOND review-queue row whose one question carries no
        # verdict and no rationale on any point -- the legacy shape
        # `MarkerVerdicts`' section guard exists to suppress. Not tied to a
        # `students` entry -- the account behind it exists only to own this
        # attempt, and no spec needs to log in as it.
        "legacyItemId": str(legacy_review_item_row.item_id),
        "legacyAttemptId": str(legacy_review_attempt_id),
        # A THIRD review-queue row whose one question carries a marker's
        # rationale (point_notes) but no verdict on any point -- the shape
        # `MarkerVerdicts`' guard was widened to render. Not tied to a
        # `students` entry, same as `legacyItemId` above.
        "rationaleOnlyItemId": str(rationale_only_review_item_row.item_id),
        "rationaleOnlyAttemptId": str(rationale_only_review_attempt_id),
    }
    quiz = {
        "quizId": str(quiz_row.quiz_id),
        "assignmentId": str(assignment_row.assignment_id),
        "submissionId": str(submit_result.submission_id),
        "submittedBy": "control",
        "status": mark_result.status.value,
    }
    placement_dict = {
        "subjectCode": PLACEMENT_SUBJECT_CODE,
        # Derived, never restated: a literal here silently drifted from the constant
        # that actually drives the paper stem the moment the paper changed.
        "paperNumber": PLACEMENT_PAPER_NUMBER,
        "bankQuestionCount": len(placement_bank_rows),
        "students": {
            "unonboarded": placement_unonboarded,
            "available": placement_available,
            "inProgress": {
                **placement_in_progress,
                "quizId": str(in_progress_created.quiz_id),
                "assignmentId": str(in_progress_created.assignment_id),
                "questionCount": in_progress_created.question_count,
            },
            "completed": {
                **placement_completed,
                "quizId": str(completed_created.quiz_id),
                "assignmentId": str(completed_created.assignment_id),
                "submissionId": str(completed_submit.submission_id),
                "awardedMarks": completed_result.awarded_marks,
                "maximumMarks": completed_result.maximum_marks,
            },
        },
    }

    # -------------------------------------------------------------------
    # P4.9 chunk C: the S-20..S-23 practice/flashcard accounts. No new bank
    # — these draw from the same hermetic 0625 Paper 2 pool the placement
    # block above already seeded and linked. See this module's docstring
    # for the full contract.
    # -------------------------------------------------------------------
    _log(
        "Signing up the three P4.9 practice/flashcard accounts — active/settled/bare, each "
        "the only one that can demonstrate its own mutually exclusive state"
    )
    practice_active = _signup_account("practice-active", Role.student, run_tag)
    practice_settled = _signup_account("practice-settled", Role.student, run_tag)
    practice_bare = _signup_account("practice-bare", Role.student, run_tag)

    _log(
        "Onboarding + enrolling all three in 0625, papers pinned to "
        f"[{PLACEMENT_PAPER_NUMBER}] so their pool is the same hermetic bank placement uses"
    )
    for account in (practice_active, practice_settled, practice_bare):
        account_uuid = uuid.UUID(account["userId"])
        student_profile_service.mark_onboarding_complete(account_uuid)
        student_profile_service.upsert_enrolment(account_uuid, PLACEMENT_SUBJECT_CODE)
        student_profile_service.set_enrolment_papers(
            account_uuid, PLACEMENT_SUBJECT_CODE, [PLACEMENT_PAPER_NUMBER]
        )

    active_uuid = uuid.UUID(practice_active["userId"])
    practice_request = PracticeRequest(
        subject_code=PLACEMENT_SUBJECT_CODE, count=PRACTICE_SET_COUNT
    )

    def _answer_practice_set(assignment_id: uuid.UUID, *, one_deliberate_mistake: bool) -> None:
        """Answer every question of a just-created practice set, MCQ-only.

        Reuses the identical hermeticity guard the placement block above
        uses: refuses to answer a question this seed did not author, rather
        than silently drawing on the real ingested corpus (see
        PLACEMENT_PAPER_NUMBER's note on why that both costs live Gemini
        budget and produces a meaningless baseline).
        """
        take_detail = quiz_taking_service.get_take(active_uuid, assignment_id)
        foreign = [
            q.question_ref for q in take_detail.questions if not is_placement_seed_prompt(q.prompt)
        ]
        if foreign:
            raise RuntimeError(
                f"Practice set {assignment_id} assembled {len(foreign)} question(s) this seed "
                f"did not author ({', '.join(foreign)}) — the hermetic pool has been "
                "contaminated; see PLACEMENT_PAPER_NUMBER."
            )
        for position, question in enumerate(take_detail.questions):
            answer = (
                wrong_mcq_answer(PLACEMENT_MCQ_ANSWER)
                if one_deliberate_mistake and position == 0
                else PLACEMENT_MCQ_ANSWER
            )
            quiz_taking_service.save_answer(
                active_uuid, assignment_id, question.question_ref, answer_text=answer
            )

    _log(
        "Creating practice-active's set A: answered (one deliberate mistake), submitted, and "
        "marked — S-21's 'marked' capture, and the WeaknessRecord S-20's weak-topic prefill needs"
    )
    set_a = practice_service.create(active_uuid, practice_request)
    _answer_practice_set(set_a.assignment_id, one_deliberate_mistake=True)
    set_a_submit = quiz_taking_service.submit(active_uuid, set_a.assignment_id)
    set_a_mark = quiz_marking_service.mark_submission(set_a_submit.submission_id)
    if set_a_mark.status.value != "marked":
        raise RuntimeError(
            f"Practice set A submission {set_a_submit.submission_id} did not mark "
            f"(status={set_a_mark.status.value}, error={set_a_mark.marking_error!r}) — S-21's "
            "'marked' capture and S-20's weak-topic prefill both need a real marked result."
        )

    _log(
        "Creating practice-active's set B: created only, never answered or submitted — "
        "S-21's working view (QuizTaker) and its not_submitted result"
    )
    set_b = practice_service.create(active_uuid, practice_request)

    _log(
        "Creating practice-active's set C: answered and submitted, deliberately NOT marked — "
        "S-21's marking state. Seedable at all only because "
        "quiz_taking_service.submit does not mark; the real HTTP route marks on a "
        "background thread, which is the race this direct service call sidesteps."
    )
    set_c = practice_service.create(active_uuid, practice_request)
    _answer_practice_set(set_c.assignment_id, one_deliberate_mistake=False)
    quiz_taking_service.submit(active_uuid, set_c.assignment_id)
    # Deliberately no quiz_marking_service.mark_submission call here — see the
    # log line above for why that omission is what makes this state seedable.

    _log("Creating practice-active's set D: one saved answer to exercise resume")
    set_d = practice_service.create(active_uuid, practice_request)
    first_question = quiz_taking_service.get_take(active_uuid, set_d.assignment_id).questions[0]
    if not is_placement_seed_prompt(first_question.prompt):
        raise RuntimeError("The practice resume fixture must use a seeded MCQ")
    quiz_taking_service.save_answer(
        active_uuid,
        set_d.assignment_id,
        first_question.question_ref,
        answer_text=PLACEMENT_MCQ_ANSWER,
    )

    _log("Creating practice-active's manual flashcard deck (3 cards, due now — S-22/S-23 default)")
    active_deck = flashcard_service.create_deck(
        active_uuid,
        subject_code=PLACEMENT_SUBJECT_CODE,
        title=f"P4.9 Seed Deck {run_tag}",
        origin=DeckOrigin.manual,
    )
    for i in range(1, 4):
        flashcard_service.add_card(
            active_uuid,
            active_deck.id,
            front=f"P4.9 seed card {i} — front ({run_tag})",
            back=f"P4.9 seed card {i} — back ({run_tag})",
        )

    _log(
        "Creating practice-settled's manual deck and reviewing every card 'good' — a real SM-2 "
        "scheduler outcome that pushes due_at into the future, never a hand-written date"
    )
    settled_uuid = uuid.UUID(practice_settled["userId"])
    settled_deck = flashcard_service.create_deck(
        settled_uuid,
        subject_code=PLACEMENT_SUBJECT_CODE,
        title=f"P4.9 Seed Deck {run_tag}",
        origin=DeckOrigin.manual,
    )
    settled_cards = [
        flashcard_service.add_card(
            settled_uuid,
            settled_deck.id,
            front=f"P4.9 settled card {i} — front ({run_tag})",
            back=f"P4.9 settled card {i} — back ({run_tag})",
        )
        for i in range(1, 4)
    ]
    for card in settled_cards:
        flashcard_service.record_review(settled_uuid, card.id, ReviewGrade.good)

    settled_due = flashcard_service.due_session(settled_uuid, subject_code=PLACEMENT_SUBJECT_CODE)
    if settled_due.total_due != 0 or settled_due.next_due_at is None:
        raise RuntimeError(
            "Expected practice-settled to have zero due cards and a real next_due_at after "
            f"grading every card 'good', got total_due={settled_due.total_due} "
            f"next_due_at={settled_due.next_due_at!r} — ReviewGrade.good may no longer push "
            "due_at into the future from initial_schedule's baseline."
        )

    # -- Study plans (P4.10 chunk C) ------------------------------------------
    # S-24 has four states and two of them cannot share an account: D4.13's
    # ``generated: false`` (no plan row this ISO week) and its
    # ``available: false / reason="no_signal"`` (a plan row that *is* a
    # persisted refusal) are mutually exclusive per account per week. They are
    # therefore split across accounts that already exist rather than seeded
    # onto a new one. Every state below is produced by calling the real
    # service; none is hand-written.

    _log("Generating practice-active's study plan — the real populated week")
    active_plan = study_plan_service.generate(active_uuid, PLACEMENT_SUBJECT_CODE)
    if not active_plan.available or not active_plan.sessions:
        raise RuntimeError(
            "Expected practice-active to generate a populated study plan — it is the only "
            "practice account carrying a WeaknessRecord, which is the signal `generate` needs. "
            f"Got available={active_plan.available} reason={active_plan.reason!r} "
            f"sessions={len(active_plan.sessions)}. If the seeded deliberately-wrong marked "
            "set stopped producing a weakness row, this state is no longer reachable."
        )

    # S-25's *provable* rationale arm ("this is one of your recorded weak
    # topics") only renders when the session's topic really is in the weak-topic
    # list the screen joins against. That list has a public source —
    # ``PracticeService.topics().weak_topics`` is the very list
    # ``GET /practice/{code}/topics`` returns, and its query is byte-identical
    # to the planner's — so it is read here rather than hardcoded. Taking
    # ``sessions[0]`` instead would assume weakness is active's only signal and
    # could silently capture the *honest-absence* arm under a screenshot named
    # for the provable one.
    active_weak_topics = set(
        practice_service.topics(active_uuid, PLACEMENT_SUBJECT_CODE).weak_topics
    )
    active_session = next((s for s in active_plan.sessions if s.topic in active_weak_topics), None)
    if active_session is None:
        raise RuntimeError(
            "No session in practice-active's study plan targets one of its own recorded weak "
            f"topics. Plan topics={sorted({s.topic for s in active_plan.sessions})!r}; "
            f"weak topics={sorted(active_weak_topics)!r}. S-25's provable recorded-weakness "
            "rationale would not render, so the capture would be named for a state it is not."
        )

    _log("Generating practice-settled's study plan — the persisted honest refusal")
    settled_plan = study_plan_service.generate(settled_uuid, PLACEMENT_SUBJECT_CODE)
    if settled_plan.available or settled_plan.reason != "no_signal":
        raise RuntimeError(
            "Expected practice-settled to generate a persisted refusal (available=False, "
            f"reason='no_signal'), got available={settled_plan.available} "
            f"reason={settled_plan.reason!r}. The account has none of the planner's three "
            "signals (no weakness rows, no placement, no confidence ratings); if one has "
            "leaked in, this capture has silently become a populated week."
        )

    # practice-bare gets no call at all: its state *is* the absence of a plan
    # row this week. Asserted rather than assumed — and note `get_current`
    # returns None, it does not raise.
    bare_uuid = uuid.UUID(practice_bare["userId"])
    if study_plan_service.get_current(bare_uuid, PLACEMENT_SUBJECT_CODE) is not None:
        raise RuntimeError(
            "Expected practice-bare to have no study plan row for this ISO week — its S-24 "
            "state is `generated: false`, the absence of a generate call. Something else in "
            "this seed is now generating a plan for it."
        )

    _log("Generating and fully completing placement-completed's study plan — the finished week")
    complete_plan = study_plan_service.generate(completed_uuid, PLACEMENT_SUBJECT_CODE)
    if not complete_plan.available or not complete_plan.sessions:
        raise RuntimeError(
            "Expected placement-completed to generate a populated study plan — its "
            "deliberately-wrong first placement answer leaves it both a WeaknessRecord and a "
            f"marked placement result, two of the planner's three signals. Got "
            f"available={complete_plan.available} reason={complete_plan.reason!r} "
            f"sessions={len(complete_plan.sessions)}."
        )
    for session_view in complete_plan.sessions:
        study_plan_service.complete_session(completed_uuid, session_view.id)
    # Re-read rather than trusting the return values: a partially-completed week
    # is the one failure mode here that would still screenshot cleanly, silently
    # becoming the populated week's twin.
    completed_plan = study_plan_service.get_current(completed_uuid, PLACEMENT_SUBJECT_CODE)
    if completed_plan is None or not completed_plan.sessions:
        raise RuntimeError(
            "placement-completed's study plan vanished between generation and read-back; "
            f"got {completed_plan!r}."
        )
    unfinished = [s.id for s in completed_plan.sessions if s.completed_at is None]
    if unfinished:
        raise RuntimeError(
            f"{len(unfinished)} of {len(completed_plan.sessions)} sessions in "
            f"placement-completed's week are not completed_at-stamped: {unfinished!r}. "
            "A half-complete week renders as the populated week, not the finished one."
        )

    study_plan_dict = {
        "subjectCode": PLACEMENT_SUBJECT_CODE,
        # S-25's route needs a real session id and no existing payload key carries one.
        "activeSessionId": str(active_session.id),
        "activeSessionTopic": active_session.topic,
        "activeSessionCount": len(active_plan.sessions),
        "completedSessionCount": len(completed_plan.sessions),
    }

    practice_dict = {
        "subjectCode": PLACEMENT_SUBJECT_CODE,
        "students": {
            "active": {
                **practice_active,
                "unsubmittedAssignmentId": str(set_b.assignment_id),
                "resumedAssignmentId": str(set_d.assignment_id),
                "markingAssignmentId": str(set_c.assignment_id),
                "markedAssignmentId": str(set_a.assignment_id),
                "deckId": str(active_deck.id),
            },
            "settled": {
                **practice_settled,
                "deckId": str(settled_deck.id),
            },
            "bare": practice_bare,
        },
    }

    # -- Engagement (P5.11) ---------------------------------------------------
    # Two independent preconditions Phase 5's acceptance criteria stand on and
    # nothing else in this seed provides: a populated, deterministically
    # ordered weekly leaderboard, and an account that has already used all
    # three of its device slots.

    # Purge first, for the same reason P4.9 chunk C purges the question bank —
    # but the failure mode here is worse, so it is worth stating plainly.
    # A capped award is a SUCCESSFUL call that writes no row (xp_repo.py's
    # XpCapReason path, D5.1 §3): no exception, nothing logged, the seed
    # reports success. So an accumulating table does not fail loudly, it
    # first drifts every total upward and then freezes them all at the
    # 250/day global cap — and P5.3 chunk A deliberately made equal XP read as
    # EQUAL RANK (equal effort, equal standing), so the ordering assertion
    # would collapse into an all-tied board that looks like a considered
    # product decision rather than a seed defect.
    #
    # The purge is scoped to the board's own students (issue #251). An unscoped
    # delete wiped every other e2e session's XP on the same stack mid-run, which
    # surfaced as flaky leaderboard assertions in the OTHER session's specs.
    leaderboard_xp = {"declining": 4, "inactive": 3, "control": 2}
    board_user_ids = [uuid.UUID(students[key]["userId"]) for key in leaderboard_xp]
    with get_sessionmaker()() as xp_purge_session:
        purged_xp = purge_seeded_xp(xp_purge_session, board_user_ids)
        xp_purge_session.commit()
    _log(f"Purged {purged_xp} xp_event row(s) of this run's board students")

    # Every event lands on the seed run's own Cairo civil date, deliberately
    # with no spread across days. `LeaderboardService.board` filters
    # `awarded_on` to a Monday..Sunday window around *today* in Africa/Cairo,
    # so (a) any hardcoded calendar date renders an empty-and-successful board
    # the moment the week rolls over, and (b) the realistic-looking fix —
    # `today - N` — crosses the Monday boundary when the run happens early in
    # the week and silently drops that student's events into last week. A spec
    # built on a spread passes Tuesday through Sunday and fails only on
    # Monday, which reads as flake. Same-day costs nothing: 250 XP/day is
    # ample for an ordering, and each total below is a whole number of real
    # papers (4/3/2 x 50), so the board is fixture data without being a state
    # the real award path could not have produced.
    _log("Awarding the class board's weekly XP — real XpService awards, all on today's Cairo date")
    xp_service = deps.get_xp_service()
    weekly_xp_by_student: dict[str, int] = {}
    for student_key, paper_count in leaderboard_xp.items():
        student_uuid = uuid.UUID(students[student_key]["userId"])
        for index in range(paper_count):
            xp_service.award(
                student_uuid,
                XpSource.paper_corrected,
                dedupe_key=f"seed-{run_tag}-{student_key}-paper-{index}",
                subject_code=PLACEMENT_SUBJECT_CODE,
            )
        total = xp_service.total_xp(student_uuid)
        weekly_xp_by_student[student_key] = total
    # Read back rather than trusting the awards: a silently capped or deduped
    # award is a successful call, so the only honest proof the board is
    # ordered is three distinct descending totals.
    ordered = sorted(weekly_xp_by_student.items(), key=lambda kv: kv[1], reverse=True)
    if len({xp for _, xp in ordered}) != len(ordered):
        raise RuntimeError(
            f"Seeded weekly XP is not strictly distinct across the roster: {ordered!r}. "
            "Equal totals read as EQUAL RANK by design (D5.1/P5.3 chunk A), so the "
            "leaderboard-ordering assertion would collapse into an all-tied board that "
            "looks like a product decision rather than a seed defect."
        )

    # G-10's precondition (P5.7 recorded it as "a seed precondition, not a
    # navigation"). The three rows are trivial; the load-bearing part is that
    # the account is DEDICATED. Any other test logging in as it mints its own
    # fresh deviceId and, on a path that permits eviction, silently consumes a
    # slot — after which G-10 stops reproducing and its audit entry goes green
    # by rendering the ordinary logged-in screen. That failure is silent and
    # order-dependent, which is the expensive kind. Nothing else may use this
    # account.
    _log("Signing up the dedicated device-limit account and filling all three of its slots")
    device_limit = _signup_account("device-limit", Role.student, run_tag)
    device_limit_uuid = uuid.UUID(device_limit["userId"])
    # `client_device_id` stays NULL so no browser can ever accidentally match
    # one of these rows: `_match_existing` returns None immediately for a NULL
    # fingerprint, which is exactly the "a fresh browser always needs a fourth
    # slot" property G-10 depends on.
    # Distinct labels and staggered `last_seen_at` are not decoration either:
    # the 409 challenge names the device a confirmed retry would sign out as
    # the LAST of a most-recently-active-first list, and DeviceLimitNotice
    # highlights precisely that one. Three indistinguishable rows would
    # screenshot as three identical lines, and the single behaviour G-10
    # exists to prove — that the UI names the device it will sign out — would
    # not be visible in the evidence.
    seeded_devices = [
        ("Chrome on Windows", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126", 5),
        ("Safari on iPhone", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5) Safari/605.1.15", 60),
        ("Chrome on Android", "Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/126", 60 * 26),
    ]
    with get_sessionmaker()() as device_session:
        for label, user_agent, minutes_ago in seeded_devices:
            device_session.add(
                Device(
                    user_id=device_limit_uuid,
                    client_device_id=None,
                    device_label=label,
                    user_agent=user_agent,
                    last_seen_at=now - timedelta(minutes=minutes_ago),
                )
            )
        device_session.commit()

    engagement_dict = {
        "deviceLimit": {
            **device_limit,
            "deviceCount": len(seeded_devices),
            # The row a confirmed eviction would sign out — least recently
            # active, which is the last of the challenge's list.
            "oldestDeviceLabel": seeded_devices[-1][0],
        },
        "leaderboard": {
            "classId": str(class_row.class_id),
            "weeklyXpByStudentKey": weekly_xp_by_student,
            # Highest first — the order the class board must render. Derived
            # from the awards actually read back, never restated as a literal.
            "expectedOrderByStudentKey": [key for key, _ in ordered],
        },
    }

    # -- Paper deletion (Task 18 e2e, spec 2026-09-22) -------------------------
    # A dedicated class plus three students backing the eight scenarios plus
    # R7, kept off the P3.10 roster/below-target classes so none of their
    # pinned numbers (teacher-journey.spec.ts's 3 students/69%/2 at-risk,
    # at-risk-flags.spec.ts's exact reason lists) move.
    _log("Creating the paper-deletion class and its three dedicated students")
    deletion_class_row = class_service.create_class(teacher_uuid, f"P8 Deletion Class {run_tag}")
    assert deletion_class_row.join_code is not None  # noqa: S101 - see create_class

    deletion_student = _signup_account("deletion", Role.student, run_tag)
    deletion_integrity_student = _signup_account("deletion-integrity", Role.student, run_tag)
    deletion_remark_student = _signup_account("deletion-remark", Role.student, run_tag)
    deletion_uuid = uuid.UUID(deletion_student["userId"])
    deletion_integrity_uuid = uuid.UUID(deletion_integrity_student["userId"])
    deletion_remark_uuid = uuid.UUID(deletion_remark_student["userId"])
    # Only the two students whose papers a teacher must see (the review item,
    # the class-papers/unshare surfaces) are enrolled — the re-mark student's
    # own scenario (R7) never involves a teacher at all.
    class_service.join_by_code(deletion_uuid, deletion_class_row.join_code)
    class_service.join_by_code(deletion_integrity_uuid, deletion_class_row.join_code)
    student_profile_service.mark_onboarding_complete(deletion_uuid)
    student_profile_service.mark_onboarding_complete(deletion_integrity_uuid)
    student_profile_service.mark_onboarding_complete(deletion_remark_uuid)

    _log(
        "Persisting the paper-deletion student's four distinct papers (paper_number "
        "1..4, oldest to newest) — the last (latest) one deliberately low-confidence, "
        "T-07's real review-queue fan-out, for the unshare/reshare scenarios (R3, and "
        "R9's 'seed the unshared paper as the latest')"
    )
    deletion_scores: list[tuple[float, str]] = [(60.0, "D"), (68.0, "C"), (74.0, "B"), (81.0, "B")]
    deletion_attempt_ids: list[uuid.UUID] = []
    deletion_upload_repo = deps.get_student_upload_repo()
    for offset, score in enumerate(deletion_scores):
        recorded_at = now - timedelta(days=4 - offset)
        is_latest = offset == len(deletion_scores) - 1
        report = accuracy_report_for_score(
            score,
            paper_number=offset + 1,
            confidence=ConfidenceBand.LOW if is_latest else ConfidenceBand.HIGH,
            confidence_score=REVIEW_ITEM_CONFIDENCE_SCORE if is_latest else 0.95,
            needs_teacher_review=is_latest,
        )
        # A real `uploads` row per paper — `PaperDeletionService.delete`
        # refuses an attempt with no `upload_id` at all ("Only uploaded
        # papers can be deleted."), the same refusal a quiz/file-store record
        # gets, so a deletable paper needs one.
        deletion_upload_id = deletion_upload_repo.create_upload(
            user_id=deletion_student["userId"],
            storage_path=f"e2e/{deletion_uuid}/paper-{offset + 1}/scan.pdf",
            original_filename=f"e2e-deletion-paper-{offset + 1}.pdf",
            content_type="application/pdf",
            byte_size=1024,
        )
        deletion_attempt_ids.append(
            attempt_repo.persist_correction(
                user_id=deletion_student["userId"],
                report=report,
                upload_id=deletion_upload_id,
                recorded_at=recorded_at.isoformat(),
            )
        )

    _log("Locating the paper-deletion student's low_confidence review-queue row (R3/R9)")
    deletion_review_rows = [
        r
        for r in review_service.list_queue(
            teacher_uuid,
            Role.teacher,
            class_id=deletion_class_row.class_id,
            reason="low_confidence",
        ).rows
        if r.attempt_id == deletion_attempt_ids[-1]
    ]
    if len(deletion_review_rows) != 1:
        raise RuntimeError(
            "Expected exactly 1 low_confidence review-queue row for the paper-deletion "
            f"student's latest attempt, found {len(deletion_review_rows)}."
        )
    deletion_review_item = deletion_review_rows[0]

    _log(
        "Persisting the integrity-flagged paper (D8's hold): plagiarism_flagged on its "
        "one question, real fan-out queues a genuine plagiarism_flag review item"
    )
    deletion_integrity_upload_id = deletion_upload_repo.create_upload(
        user_id=deletion_integrity_student["userId"],
        storage_path=f"e2e/{deletion_integrity_uuid}/paper-1/scan.pdf",
        original_filename="e2e-deletion-integrity-paper-1.pdf",
        content_type="application/pdf",
        byte_size=1024,
    )
    deletion_integrity_attempt_id = attempt_repo.persist_correction(
        user_id=deletion_integrity_student["userId"],
        report=accuracy_report_for_score((66.0, "C"), paper_number=1, plagiarism_flagged=True),
        upload_id=deletion_integrity_upload_id,
        # Recent, so `integrity_hold_until(recorded_at)` (recorded_at +
        # RETENTION_DAYS) is still in the future — a live hold to refuse
        # against, with a real `deletableFrom` date in the 409 body.
        recorded_at=now.isoformat(),
    )
    integrity_review_rows = [
        r
        for r in review_service.list_queue(
            teacher_uuid,
            Role.teacher,
            class_id=deletion_class_row.class_id,
            reason="plagiarism_flag",
        ).rows
        if r.attempt_id == deletion_integrity_attempt_id
    ]
    if len(integrity_review_rows) != 1:
        raise RuntimeError(
            "Expected exactly 1 plagiarism_flag review-queue row for the integrity "
            f"student's attempt, found {len(integrity_review_rows)}."
        )
    deletion_integrity_review_item = integrity_review_rows[0]

    _log(
        "Persisting the re-mark student's shared upload (R7): the same scan marked "
        "twice, two attempts sharing one upload_id — deleting either must take both"
    )
    deletion_remark_upload_id = deps.get_student_upload_repo().create_upload(
        user_id=deletion_remark_student["userId"],
        storage_path=f"e2e/{deletion_remark_uuid}/remark/scan.pdf",
        original_filename="e2e-remark-scan.pdf",
        content_type="application/pdf",
        byte_size=2048,
    )
    deletion_remark_attempt_ids = [
        attempt_repo.persist_correction(
            user_id=deletion_remark_student["userId"],
            report=accuracy_report_for_score((70.0, "C"), paper_number=1),
            upload_id=deletion_remark_upload_id,
            recorded_at=(now - timedelta(days=2)).isoformat(),
        ),
        attempt_repo.persist_correction(
            user_id=deletion_remark_student["userId"],
            report=accuracy_report_for_score((73.0, "B"), paper_number=1),
            upload_id=deletion_remark_upload_id,
            recorded_at=(now - timedelta(days=1)).isoformat(),
        ),
    ]

    _log("Uploading one teacher-console paper for the R2 console-deletion scenario")
    deletion_console_repo = deps.get_teacher_paper_repo()
    deletion_console_paper_id = uuid.uuid4()
    deletion_console_repo.create(
        paper_id=deletion_console_paper_id,
        uploaded_by=teacher_uuid,
        storage_path=f"teacher/{teacher_uuid}/{deletion_console_paper_id.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="e2e-console-scan.pdf",
        content_type="application/pdf",
        byte_size=4096,
    )
    # paper_number=9: distinct from every paper_number used above/elsewhere in
    # this module, purely so a human skimming a screenshot of this console
    # paper can tell it apart from the student-side fixtures; never read by
    # any assertion.
    deletion_console_repo.finish(
        deletion_console_paper_id,
        accuracy_report_for_score((72.0, "C"), paper_number=9),
        # Never claimed, so this is None: the token of a paper no run owns.
        run_token=deletion_console_repo.run_token(deletion_console_paper_id),
    )

    deletion_dict = {
        "classId": str(deletion_class_row.class_id),
        "className": deletion_class_row.name,
        "student": {
            **deletion_student,
            "subjectCode": SUBJECT_CODE,
            "attemptIds": [str(a) for a in deletion_attempt_ids],
        },
        "integrityStudent": {
            **deletion_integrity_student,
            "subjectCode": SUBJECT_CODE,
            "attemptId": str(deletion_integrity_attempt_id),
            "reviewItemId": str(deletion_integrity_review_item.item_id),
        },
        "remarkStudent": {
            **deletion_remark_student,
            "attemptIds": [str(a) for a in deletion_remark_attempt_ids],
        },
        "reviewItemId": str(deletion_review_item.item_id),
        "consolePaperId": str(deletion_console_paper_id),
    }

    mark_papers_dict = _seed_mark_papers(teacher, class_service, run_tag)

    _log("Creating the tutoring accounts and seeding the tutoring marketplace (T29)")
    tutoring_accounts = TutoringSeedAccounts(
        platform_admin=_signup_account(
            "platform-admin", Role.platform_admin, run_tag, email_verified=True
        ),
        tutor_sufficient=_signup_account(
            "tutor-sufficient", Role.teacher, run_tag, email_verified=True
        ),
        tutor_insufficient=_signup_account(
            "tutor-insufficient", Role.teacher, run_tag, email_verified=True
        ),
        tutor_draft=_signup_account("tutor-draft", Role.teacher, run_tag, email_verified=True),
        student=_signup_account("tutoring-student", Role.student, run_tag, email_verified=True),
        discover=_signup_account("discover", Role.student, run_tag, email_verified=True),
        rival=_signup_account("rival", Role.student, run_tag, email_verified=True),
        child=declining,
        parent=parent,
    )
    # The three tutoring students are signed up like every student, so their first
    # navigation under /student/* would be sent to /student/onboard (the same gate
    # the other seeded students were cleared of above). A student who books a tutor
    # has been through it.
    for tutoring_student in (
        tutoring_accounts.student,
        tutoring_accounts.discover,
        tutoring_accounts.rival,
    ):
        student_profile_service.mark_onboarding_complete(uuid.UUID(tutoring_student["userId"]))
    tutoring_dict = seed_tutoring_fixture(
        get_sessionmaker(), run_tag=run_tag, now=now, accounts=tutoring_accounts
    )

    _log("Seeding complete")
    return build_result_payload(
        run_tag=run_tag,
        generated_at=now,
        teacher=teacher,
        school_admin=school_admin,
        school_with_seats=school_with_seats,
        class_row=class_dict,
        students=students,
        parent=parent,
        review_item=review_item,
        quiz=quiz,
        empty_teacher=empty_teacher,
        empty_parent=empty_parent,
        placement=placement_dict,
        practice=practice_dict,
        study_plan=study_plan_dict,
        engagement=engagement_dict,
        deletion=deletion_dict,
        mark_papers=mark_papers_dict,
        tutoring=tutoring_dict,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: seed the stack, print JSON to stdout (only)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-out", type=str, default=None, help="Also write the JSON payload to this path."
    )
    parser.add_argument(
        "--run-tag",
        type=str,
        default=None,
        help="Override the per-run unique tag (default: random 12 hex chars).",
    )
    args = parser.parse_args(argv)

    # structlog's default logger prints to STDOUT. The tutoring repositories log
    # (`tutor_grant_created`, ...), and this script's stdout is the JSON contract
    # global setup writes to `e2e-seed.json` verbatim, so one log line in front of
    # the JSON makes the whole file unparseable. Send every log line to stderr.
    from lemely.runtime.logging import configure_logging

    configure_logging(stream=sys.stderr)

    ensure_supabase_env()
    payload = seed(run_tag=args.run_tag)
    rendered = json.dumps(payload, indent=2)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            fh.write(rendered)
        _log(f"Wrote JSON payload to {args.json_out}")
    print(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
