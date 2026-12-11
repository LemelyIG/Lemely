import fs from "node:fs"
import path from "node:path"
import type { Page } from "@playwright/test"
import { reportDir } from "./report-dir"

/**
 * Typed mirror of `scripts/seed_e2e.py`'s "Output contract" (see that
 * file's module docstring) — the one seeding path this suite, `audit.mjs`
 * and the whole P3.10 Playwright surface share. Kept in lockstep by hand
 * with the Python side; nothing generates one from the other.
 *
 * That hand-lockstep is not self-enforcing, and `readSeed()` below is an
 * unchecked `as SeedContract` cast — so a field renamed on the Python side
 * types as `string` here and arrives as `undefined` at runtime, inside
 * whichever spec happened to touch it. `seed-contract.spec.ts` is the pin
 * that turns that into a single, named failure: it re-reads the same JSON
 * as `unknown` and asserts every field declared below is actually present
 * with the declared primitive type. **Add a field here and add it there.**
 */
export interface SeedAccount {
  userId: string
  email: string
  password: string
  displayName: string
  accessToken: string
}

export interface SeedStudent extends SeedAccount {
  expectedAtRiskReasons: string[]
  /** Only present on `students.correctedPaper`. */
  correctedPaperId?: string
  /** Only present on `students.selfReview`: the point-based paper's `attempts.id`. */
  selfReviewAttemptId?: string
  /** Only present on `students.s1`: the S1 result paper's `attempts.id` (lane L7). */
  s1AttemptId?: string
}

/** A tutor of the `tutoring` group: a verified teacher account plus its profile. */
export interface SeedTutor extends SeedAccount {
  /** `tutor_profiles.id`: what the public card, booking and grant routes take. */
  tutorProfileId: string
  /** "Amira K." as the directory shows it. */
  publicName: string
  headline: string
  /** `TutorListingState`: "listed" for two tutors, "draft" for the third. */
  listingState: string
  /** Whether search engines may index the public card (decision row 17). */
  indexable: boolean
}

/**
 * What a tutor's outcome figure reads, computed by `core.tutor_outcomes` over
 * the seeded cohort (counts only). The two `*State` fields are "sufficient" or
 * "insufficient"; every count is `null` exactly when its figure is
 * insufficient, and `buckets` is empty then.
 */
export interface SeedOutcomeFigure {
  distributionState: string
  changeState: string
  nGraded: number | null
  /** Every ladder rung, "A*" to "U", with its count; empty when insufficient. */
  buckets: Record<string, number>
  nPaired: number | null
  higher: number | null
  same: number | null
  lower: number | null
}

export interface SeedGrant {
  grantId: string
  /** `users.id` of the student who shared. */
  studentUserId: string
  tutorProfileId: string
}

export interface SeedContract {
  runTag: string
  generatedAt: string
  teacher: SeedAccount
  schoolAdmin: SeedAccount
  /**
   * A SECOND school_admin, distinct from `schoolAdmin` above (issue #10,
   * Task 23). `schoolAdmin` predates issue #10 and carries no
   * `SchoolMembership` at all — design spec §1.1's own finding was that no
   * production or seed path had ever constructed one — so it cannot mint a
   * seat invite (`InviteService.mint_seat_invite` is ownership-scoped in the
   * service, D7.1/D7.3, and 403s an admin with no membership). `admin` here
   * really administers `schoolId`, with `seatQuota` free seats, via
   * `lemely.db.school_provisioning_repo.SchoolProvisioningService` (D7.8) —
   * see `_provision_school_with_admin` in `scripts/seed_e2e.py`.
   */
  schoolWithSeats: { schoolId: string; name: string; seatQuota: number; admin: SeedAccount }
  class: { classId: string; name: string; joinCode: string }
  students: {
    /**
     * Carries `parentInviteCode`: this student's reusable parent code
     * (`InviteService.get_or_create_parent_code`), minted but never
     * redeemed by the seed itself — `parent-journey.spec.ts` drives the real
     * `/join/:code` three-step signup flow through it. `parent` below is a
     * SEPARATE account, already linked to this same student through a
     * direct `ParentLinkService.link_in_session` call (no invite redeemed),
     * for journeys that need a returning, already-linked parent instead.
     */
    declining: SeedStudent & { parentInviteCode: string }
    /**
     * A student with a reusable parent code and NO linked parent, for
     * `parent-journey.spec.ts` (a) to redeem. Redeeming `declining`'s code would
     * link a second parent to the seeded parent's child and notify the seeded
     * parent ("A parent was added"), which breaks `staff-inbox.spec.ts`'s
     * empty-inbox assertion. Not on any roster, no attempts.
     */
    inviteOnly: SeedAccount & { parentInviteCode: string }
    inactive: SeedStudent
    control: SeedStudent
    correctedPaper: SeedStudent
    /**
     * Self-review (spec 2026-09-17): a standalone student with ONE
     * point-based paper (5 marks; question "2" is low-confidence at 1/3).
     * Kept off every roster and every at-risk scenario so the flow can move
     * this student's marks without disturbing another spec's assertions.
     */
    selfReview: SeedStudent & { selfReviewAttemptId: string }
    /** Lane L7: three questions (full, low-confidence loss, confident loss), own class and teacher. */
    s1: SeedStudent
    /**
     * At-risk rule 2 ("predicted >= 2 grades below target", D3.3), seedable
     * for the first time in Phase 4 — `student_subject_enrolments.target_grade`
     * did not exist until P4.3 (D4.5), so Phase 3's seed described this rule
     * instead of pinning it.
     *
     * Carries its own `classId`/`className`: this student is in a **second**
     * class owned by the same teacher, deliberately not in `class` above.
     * `teacher-journey.spec.ts`'s three hardcoded figures (3 students, 69%
     * average mark, 2 at risk) are all derived from the three-student roster,
     * so a fourth grade-bearing student there would move every one of them.
     * `GET /api/teacher/at-risk` is scoped across all the teacher's classes,
     * so T-06 still sees this student.
     */
    belowTarget: SeedStudent & {
      targetGrade: string
      predictedGrade: string
      positionsBelow: number
      classId: string
      className: string
    }
  }
  parent: SeedAccount & { linkedStudent: string }
  reviewItem: {
    itemId: string
    attemptId: string
    /** A key into `students` — the seed currently sends `"inactive"`. */
    studentKey: keyof SeedContract["students"]
    /**
     * Task #67: a SECOND review-queue row (its own dedicated student, in its
     * own third class of the same teacher's) whose one question carries a
     * mark scheme but neither a verdict nor a rationale on any point — the
     * legacy shape `MarkerVerdicts`' section-suppression guard exists to
     * hide (`web/src/portals/teacher/screens/ReviewItem.tsx`), and the only
     * shape production sees today (`equivalence_gate` defaults off). Not
     * tied to a `students` entry — the account behind it exists only to own
     * this attempt; no spec needs to log in as it.
     */
    legacyItemId: string
    legacyAttemptId: string
    /**
     * A THIRD review-queue row (final-review coverage gap), whose one
     * question carries a marker's `rationale` (Python's `point_notes`) but
     * no `verdict` on any point -- the shape production ships whenever a
     * marker writes a note without `equivalence_gate` on, and exactly the
     * shape `MarkerVerdicts`' guard was widened
     * (`p.verdict !== null || p.rationale`) to keep rendering. Not tied to a
     * `students` entry, same as `legacyItemId` above.
     */
    rationaleOnlyItemId: string
    rationaleOnlyAttemptId: string
  }
  quiz: {
    quizId: string
    assignmentId: string
    submissionId: string
    /** A key into `students` — the seed currently sends `"control"`. */
    submittedBy: keyof SeedContract["students"]
    /**
     * `QuizMarkingStatus.value`, NOT always `"marked"`: the seed has a
     * documented marking-failure branch it deliberately does not fake, so
     * this is widened on purpose. Do not narrow it to a literal.
     */
    status: string
  }
  /** A teacher with no classes and no students — the empty-state account. */
  emptyTeacher: SeedAccount
  /** Unlike `parent`, this one carries **no** `linkedStudent`. */
  emptyParent: SeedAccount
  placement: {
    subjectCode: string
    paperNumber: number
    bankQuestionCount: number
    /**
     * Bare `SeedAccount`s, deliberately **not** `SeedStudent`s: these are
     * minted by `_signup_account` and carry no `expectedAtRiskReasons`.
     * `readSeed()`'s cast cannot catch that lie, so it is spelled out here.
     *
     * The four are separate accounts on purpose and must not be collapsed
     * into one — placement availability excludes a student's own prior
     * placement questions for the same subject, so reusing the `completed`
     * account to exercise the "available" screen reports the pool exhausted
     * on the very screen meant to show it available.
     */
    students: {
      unonboarded: SeedAccount
      available: SeedAccount
      inProgress: SeedAccount & {
        quizId: string
        assignmentId: string
        questionCount: number
      }
      completed: SeedAccount & {
        quizId: string
        assignmentId: string
        submissionId: string
        awardedMarks: number
        maximumMarks: number
      }
    }
  }
  practice: {
    subjectCode: string
    /** Bare `SeedAccount`s, as with `placement.students` above. */
    students: {
      active: SeedAccount & {
        unsubmittedAssignmentId: string
        resumedAssignmentId: string
        markingAssignmentId: string
        markedAssignmentId: string
        deckId: string
      }
      settled: SeedAccount & { deckId: string }
      bare: SeedAccount
    }
  }
  /**
   * Carries **no student accounts**, by design rather than by omission: the
   * four S-24/S-25 states are held by accounts under `practice`/`placement`
   * (`practice.students.active` the populated week, `.settled` the persisted
   * `no_signal` refusal, `.bare` the ungenerated week, and
   * `placement.students.completed` the fully-completed one). A spec reaching
   * for `studyPlan.students` will find nothing.
   */
  studyPlan: {
    subjectCode: string
    activeSessionId: string
    activeSessionTopic: string
    activeSessionCount: number
    completedSessionCount: number
  }
  /**
   * Paper deletion (Task 18 e2e, spec 2026-09-22). A dedicated class plus
   * three students backing `paper-deletion.spec.ts`'s eight design scenarios
   * plus R7 — kept off every other class in this contract so none of their
   * pinned numbers (teacher-journey.spec.ts's 3/69%/2, at-risk-flags.spec.ts's
   * exact reason lists) move.
   */
  deletion: {
    classId: string
    className: string
    /** Four distinct papers (paper_number 1..4, oldest to newest,
     * `attemptIds[3]` the latest and the one seeded low-confidence — R3/R9). */
    student: SeedAccount & { subjectCode: string; attemptIds: string[] }
    /** One paper, plagiarism-flagged (D8's hold), recorded "now" so the hold
     * is live. */
    integrityStudent: SeedAccount & {
      subjectCode: string
      attemptId: string
      reviewItemId: string
    }
    /** One scan marked twice: two attempts sharing one `upload_id` (R7). */
    remarkStudent: SeedAccount & { attemptIds: string[] }
    /** The `low_confidence` review-queue item on `student.attemptIds[3]`. */
    reviewItemId: string
    /** A teacher-console paper (uploaded directly, no student), for the R2
     * console-deletion scenario. */
    consolePaperId: string
  }
  /**
   * The seeded teacher's papers in every Mark papers state (`_seed_mark_papers`). All sit in
   * the teacher's own batches. `student` is in a class of its own, not the roster class.
   */
  markPapers: {
    student: SeedAccount
    /** Marking: in a batch, cover not read yet (link `reading`). */
    processingPaperId: string
    /** Graded with one open review item (link `weak`). */
    reviewPaperId: string
    /** `review_queue.id` of the review paper's open item: open `/teacher/review/:id`. */
    reviewItemId: string
    /** Graded, nothing open, batch not released (link `declined`). */
    waitingPaperId: string
    /** Batch released, linked to `student`, attempt written. */
    releasedPaperId: string
    releasedBatchId: string
    /** The released paper's attempt: `/teacher/students/:student.userId/papers/:id`. */
    releasedAttemptId: string
  }
  /** Phase-5 engagement preconditions (P5.11). */
  engagement: {
    /**
     * An account whose three device slots are already full, so the very next
     * login from any fresh browser takes the G-10 409 challenge.
     *
     * **Nothing else may log in as this account.** Playwright and Puppeteer
     * both start with an empty `localStorage`, so each mints its own
     * `deviceId` and needs a fourth slot — which is what makes G-10
     * reproducible for free. But a second test logging in here on a path that
     * permits eviction silently consumes or evicts a slot, after which G-10
     * stops reproducing and its audit entry goes green by rendering the
     * ordinary logged-in screen. That failure is silent and order-dependent.
     *
     * The 409 itself writes nothing (`allow_eviction=False`), so *taking* the
     * challenge is idempotent and re-runnable; only confirming it is
     * destructive.
     */
    deviceLimit: SeedAccount & { deviceCount: number; oldestDeviceLabel: string }
    /**
     * A populated, deterministically ordered weekly class board — the single
     * acceptance criterion MISSION §4 names for Phase 5, and one that had
     * never been asserted against real rows before P5.11.
     *
     * Keyed by `students` key, and only the three students enrolled in
     * `class` appear. Every event is awarded on the seed run's own Cairo
     * civil date because the board's window is Monday..Sunday around *today*
     * in Africa/Cairo; totals are strictly distinct because equal XP reads as
     * equal rank by design, which would make an ordering assertion vacuous.
     */
    leaderboard: {
      classId: string
      weeklyXpByStudentKey: Record<string, number>
      /** Highest XP first. */
      expectedOrderByStudentKey: string[]
    }
  }
  /**
   * The tutoring marketplace (T29), written by `seed_tutoring_fixture` in
   * `scripts/seed_e2e.py`. Everything here is time-relative to the seed run:
   * the past students' windows closed weeks ago, and the bookings sit on the
   * hour around "now" (upcoming ones days ahead, past ones days back).
   */
  tutoring: {
    subjectCode: string
    subjectName: string
    /** The only `platform_admin` account (no signup route exists for one). */
    platformAdmin: SeedAccount
    tutors: {
      /** Listed and indexable; five past students, so its outcome figure shows. */
      sufficient: SeedTutor
      /** Listed, opted out of indexing; three past students, so its figure is hidden. */
      insufficient: SeedTutor
      /** A complete draft the tutor can submit from their own screens. */
      draft: SeedTutor
    }
    /**
     * The booking student: verified, safety notice acknowledged. Holds one booking
     * in every effective state with `tutors.sufficient`, the live grant in
     * `grants.revocable`, and filed both reports. Consumed by journeys that change
     * data (revoking the grant), so smoke rows that need a stable grant use
     * `grants.live` instead.
     */
    student: SeedAccount
    /** Fresh verified students with nothing booked and no safety notice acknowledged. */
    discover: { student: SeedAccount; rival: SeedAccount }
    /** Booking ids by effective state; all with `tutors.sufficient`. */
    bookings: {
      requested: string
      accepted: string
      awaitingOutcome: string
      completed: string
      noShow: string
      declined: string
      cancelledByStudent: string
      /** Cancelled by the tutor inside 24 hours of the start, with a reason. */
      cancelledByTutorLate: string
      expired: string
      /** The seeded parent's child (`students.declining`). */
      child: {
        /** A request the child made. */
        childRequested: string
        /** Booked by the parent (`parent`), accepted. */
        parentAccepted: string
        /** Booked by the parent, ended more than 48 hours ago, no outcome recorded. */
        awaitingOutcome: string
      }
    }
    grants: {
      /** `students.declining` to `tutors.sufficient`, live, with `accessLogCount` audit rows. */
      live: SeedGrant & { accessLogCount: number }
      /** `students.declining` to `tutors.insufficient`, ended by the student. */
      ended: SeedGrant
      /** `tutoring.student` to `tutors.sufficient`, live: the one a journey may revoke. */
      revocable: SeedGrant
    }
    reports: {
      /** The one open `safety_concern`, on `bookings.completed` (notes frozen). */
      openSafety: { reportId: string; bookingId: string }
      /** A dismissed report on `tutors.insufficient`'s profile. */
      resolved: { reportId: string; tutorProfileId: string }
    }
    reviews: {
      /** Of `tutors.sufficient`: stars and approved text. */
      approvedReviewId: string
      /** Of `tutors.sufficient`: text still waiting in the moderation queue. */
      pendingReviewId: string
    }
    outcomes: { sufficient: SeedOutcomeFigure; insufficient: SeedOutcomeFigure }
  }
}

/** Where `global-setup.ts` writes the seed contract and every spec reads it
 * back from. Lives under `reportDir()` (default the gitignored
 * `reports/.scratch`) rather than a temp dir so it survives exactly as long
 * as any other artifact of the run and is trivial to inspect by hand. */
export function seedFilePath(): string {
  return path.join(reportDir(), "e2e-seed.json")
}

/**
 * Read back the seed contract `global-setup.ts` (Playwright's `globalSetup`,
 * registered in `playwright.config.ts`) wrote once for this whole run.
 * Playwright does not share module state across worker processes — a cached
 * promise in a helper like this one would only ever populate the first
 * worker that called it — so every spec re-reads the same file rather than
 * re-seeding or caching in memory.
 */
export function readSeed(): SeedContract {
  const file = seedFilePath()
  if (!fs.existsSync(file)) {
    throw new Error(
      `No seed contract at ${file} — did global setup run? (see playwright.config.ts's ` +
        `"globalSetup" and web/e2e/global-setup.ts)`,
    )
  }
  return JSON.parse(fs.readFileSync(file, "utf-8")) as SeedContract
}

/**
 * Injects a real session (a genuine access token `scripts/seed_e2e.py`
 * minted through the actual `AuthService`, not a fabricated one) into
 * `localStorage` before the page's own scripts run, so the app treats it
 * exactly as it would a session produced by its own login UI — see
 * `web/src/lib/auth/storage.ts`'s `Session` shape. Mirrors
 * `web/scripts/audit.mjs::injectSession` (same shape, same
 * `refreshToken: null` — nothing in this suite lives long enough to need a
 * refresh, and `lib/api.ts` has no refresh-on-401 path that would care).
 *
 * Playwright's `addInitScript` is the equivalent of Puppeteer's
 * `evaluateOnNewDocument`, which `audit.mjs` uses for the same purpose; the
 * opaque-origin (`about:blank`) guard is carried over from that precedent
 * even though this suite never navigates anywhere that would hit it (no
 * Lighthouse pass here) — it's free and keeps the two implementations in
 * lockstep.
 */
export async function injectSession(
  page: Page,
  session: { accessToken: string; userId: string; role: string },
): Promise<void> {
  await page.addInitScript(
    (s) => {
      if (window.location.origin === "null") return
      window.localStorage.setItem("lemely.session", JSON.stringify(s))
    },
    { accessToken: session.accessToken, refreshToken: null, userId: session.userId, role: session.role },
  )
}
