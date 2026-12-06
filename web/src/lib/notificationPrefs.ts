/*
 * Wire types and pure rendering/validation logic for G-12 · Notification
 * preferences (P5.9 chunk C), mirroring `lemely/web/schemas_me.py`.
 *
 * Everything here is a pure function over plain data so vitest can drive it —
 * `vitest.config.ts:25` sets `environment: "node"` with no jsdom, so the screen
 * itself is not mountable in a unit test and the decisions worth pinning have to
 * live outside it. The same split chunk A used for the service worker.
 *
 * The route is **`GET`/`PUT /api/me/notification-preferences`**
 * (`routers/me.py:86`). Two corrections to the brief that wrote this task, both
 * found by reading the router rather than the note: the verb is **PUT, not
 * PATCH** (it is still a genuine partial update — the router distinguishes
 * "omitted" from "explicitly sent" via pydantic's `model_fields_set`), and
 * `atRiskAlert` is **role-gated on both directions**, arriving as `null` for
 * any role other than teacher/parent and 422-ing if such a role sends it at all.
 */

/**
 * The preference toggles, one per `NotificationType` member. The last eight are
 * the tutoring marketplace's (SPEC docs/tutoring/SPEC.md section a.1); like
 * `atRiskAlert` each arrives as `null` for a role that has no such preference.
 * See `NOTIFICATION_TOGGLES`.
 */
export type NotificationPrefKey =
  | "gradeReady"
  | "announcement"
  | "streakWarning"
  | "studyPlanReminder"
  | "atRiskAlert"
  | "reviewWithdrawn"
  | "bookingRequest"
  | "bookingUpdate"
  | "bookingNote"
  | "tutorAccess"
  | "tutorReview"
  | "tutorListing"
  | "parentLink"
  | "tutoringReport"

/** One weekly summary switch (lane L11): a linked child's subject. Parent only. */
export interface WeeklySummary {
  childId: string
  childName: string
  subjectCode: string
  subjectName: string
  enabled: boolean
}

/** The instant emails a parent can switch on, in display order (lane L11). */
export type InstantEmailKind = "paper_marked" | "teacher_message" | "look_at"

export interface InstantEmail {
  kind: InstantEmailKind
  label: string
  enabled: boolean
}

export interface InstantEmailUpdate {
  kind: InstantEmailKind
  enabled: boolean
}

export interface WeeklySummaryUpdate {
  childId: string
  subjectCode: string
  enabled: boolean
}

/**
 * `GET` response and the `PUT` echo.
 *
 * `atRiskAlert` is `boolean | null`, and the `null` is information rather than
 * an absent value: it means *this caller's role has no such preference*. The
 * screen renders that as the toggle simply not existing, never as a switch in
 * some third state.
 *
 * The quiet-hours pair arrives as pydantic-serialised `time` — `"HH:MM:SS"`,
 * not the `"HH:MM"` an `<input type="time">` speaks. `timeInputValue` and
 * `apiTimeValue` are the two directions of that conversion.
 */
export interface NotificationPreferences {
  /** `null` for every role but parent. */
  weeklySummaries: WeeklySummary[] | null
  /** `null` for every role but parent. Opt-in: every row starts off. */
  instantEmails: InstantEmail[] | null
  gradeReady: boolean
  announcement: boolean
  streakWarning: boolean
  studyPlanReminder: boolean
  atRiskAlert: boolean | null
  /**
   * `null` for every role but teacher (R10, `routers/me.py`'s
   * `_REVIEW_WITHDRAWN_ROLES`) — the same role gate `atRiskAlert` gets,
   * narrowed to the one role `review_withdrawn` ever fires for (Task 9's
   * `_notify_withdrawn_reviewers`). `NOTIFICATION_TOGGLES`'s own `role`
   * field hides the switch from a non-teacher mount as a second, belt-and-
   * braces gate — this `null` is what makes that redundant rather than
   * load-bearing on its own.
   */
  reviewWithdrawn: boolean | null
  /**
   * The eight tutoring toggles. Each is `null` unless the caller's role is one
   * the backend sends that notice to (`routers/me.py`, SPEC section a.1):
   * a teacher gets `bookingRequest` and `tutorListing`, a parent gets
   * `parentLink`, a platform admin gets `tutoringReport`, and so on. The screen
   * renders a toggle only when its value is non-null (`visibleToggles`).
   */
  bookingRequest: boolean | null
  bookingUpdate: boolean | null
  bookingNote: boolean | null
  tutorAccess: boolean | null
  tutorReview: boolean | null
  tutorListing: boolean | null
  parentLink: boolean | null
  tutoringReport: boolean | null
  quietHoursStart: string | null
  quietHoursEnd: string | null
}

/**
 * `PUT` body. Every field optional, and **an omitted field is untouched
 * server-side** — so a toggle flip sends exactly one key, never the whole
 * object. That matters beyond bandwidth: sending the whole object would include
 * `atRiskAlert`, which is a 422 for a student, and would clobber a change made
 * from another device between this screen's load and its save.
 */
export type NotificationPreferencesUpdate = Partial<{
  weeklySummaries: WeeklySummaryUpdate[]
  instantEmails: InstantEmailUpdate[]
  gradeReady: boolean
  announcement: boolean
  streakWarning: boolean
  studyPlanReminder: boolean
  atRiskAlert: boolean
  reviewWithdrawn: boolean
  bookingRequest: boolean
  bookingUpdate: boolean
  bookingNote: boolean
  tutorAccess: boolean
  tutorReview: boolean
  tutorListing: boolean
  parentLink: boolean
  tutoringReport: boolean
  quietHoursStart: string | null
  quietHoursEnd: string | null
}>

export interface ToggleSpec {
  key: NotificationPrefKey
  label: string
  /** What this actually gates, in the reader's terms — never invented scope. */
  description: string
  /**
   * Absent for every toggle but `reviewWithdrawn` (R10): that one fires only
   * for a teacher (Task 9's `_notify_withdrawn_reviewers` — a student's own
   * deletion withdrew a review item), so it is hidden from every other role
   * at the screen level (`NotificationSettingsSection`'s `showTeacherOnly`
   * prop), the same gate `atRiskAlert` gets from the server's own `null`.
   */
  role?: "teacher"
}

/**
 * The toggles this screen ships, in display order.
 *
 * **One per `NotificationType` member, fourteen** (the last eight are the
 * tutoring marketplace's, in the enum's order; a unit test reads the backend
 * enum and fails on drift). UI spec §G-12 also lists a "weekly summary" toggle: there is no such
 * enum value, no column, no sender and no row, so a seventh switch here would
 * be a control that gates nothing — precisely what UI spec §1.4 forbids. It
 * is reported as an honest gap rather than mocked.
 *
 * The descriptions say what the toggle *does* and no more. D5.9 §2 makes a type
 * toggle a **content** preference: switching one off suppresses the inbox row
 * as well as the push, because the reader is saying they do not want to be told
 * this kind of thing at all. Quiet hours are the timing preference and suppress
 * only the push — the row is still written, so nothing is lost by arriving at
 * 2am. Those two sentences are the whole mental model this screen has to convey,
 * and getting them backwards would have a reader believe they had silenced a
 * night-time notification when they had actually deleted it.
 */
export const NOTIFICATION_TOGGLES: readonly ToggleSpec[] = [
  {
    key: "gradeReady",
    label: "Marks are ready",
    description: "When a paper you uploaded has finished marking.",
  },
  {
    key: "announcement",
    label: "New announcements",
    description: "When a teacher or your school posts something.",
  },
  {
    key: "streakWarning",
    label: "Streak at risk",
    description: "When your streak is about to break.",
  },
  {
    key: "studyPlanReminder",
    label: "Study session reminders",
    description: "When a session on your study plan is due.",
  },
  {
    key: "atRiskAlert",
    label: "At-risk alerts",
    description: "When a student you are responsible for needs attention.",
  },
  {
    key: "reviewWithdrawn",
    label: "Review items withdrawn",
    description: "When a student deletes a paper that had a question waiting on your review.",
    role: "teacher",
  },
  {
    key: "bookingRequest",
    label: "Session requests",
    description: "When a student asks to book a session with you.",
  },
  {
    key: "bookingUpdate",
    label: "Session updates",
    description: "When a session is accepted, declined, cancelled or completed.",
  },
  {
    key: "bookingNote",
    label: "Session notes",
    description: "When there is a new note on a session. The note itself is never shown here.",
  },
  {
    key: "tutorAccess",
    label: "Progress sharing",
    description: "When sharing progress with a tutor starts or ends.",
  },
  {
    key: "tutorReview",
    label: "Review decisions",
    description: "When Lemely has checked a review or a reply you wrote.",
  },
  {
    key: "tutorListing",
    label: "Tutor profile decisions",
    description: "When Lemely approves, suspends or closes your tutor profile.",
  },
  {
    key: "parentLink",
    label: "Parent link changes",
    description: "When a parent is linked to or unlinked from a child on your account.",
  },
  {
    key: "tutoringReport",
    label: "Safety reports",
    description: "When someone files a safety concern about a tutor.",
  },
]

/**
 * The toggles to render for a loaded `GET`, in display order.
 *
 * A toggle is shown only when its value is non-null: `null` means "this role has
 * no such preference", and rendering it as an unchecked switch would offer a
 * control the router answers with a 422. `off` is `false`, which is shown.
 * `showTeacherOnly` keeps its older meaning for the `role: "teacher"` toggle
 * (`reviewWithdrawn`); it can only hide a toggle, never reveal a null one.
 */
export function visibleToggles(
  prefs: NotificationPreferences,
  { showTeacherOnly = false }: { showTeacherOnly?: boolean } = {},
): ToggleSpec[] {
  return NOTIFICATION_TOGGLES.filter(
    (toggle) => prefs[toggle.key] !== null && (toggle.role !== "teacher" || showTeacherOnly),
  )
}

/**
 * Convert a pydantic `time` to what an `<input type="time">` accepts.
 *
 * `"22:00:00"` → `"22:00"`; `null` → `""` (an empty time input, which is the
 * "no quiet hours" state). Anything unparseable also returns `""` rather than
 * being passed through: a time input silently rejects a value it cannot parse
 * and shows blank anyway, so returning the raw string would put the DOM and
 * React's idea of the value permanently out of step.
 */
export function timeInputValue(apiTime: string | null): string {
  if (apiTime === null) return ""
  const match = /^(\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?$/.exec(apiTime)
  if (match === null) return ""
  return `${match[1]}:${match[2]}`
}

/**
 * Convert an `<input type="time">` value to what the API stores.
 *
 * `""` → `null` (an explicit `null` is how the API clears a bound; omission is
 * how it leaves one alone, and the caller chooses between them). `"22:00"` →
 * `"22:00:00"`, normalised to seconds precision rather than relying on the
 * server to widen it — pydantic does accept `"22:00"`, but the value this screen
 * sends and the value it reads back should be the same shape or a later
 * equality check somewhere will quietly be false.
 */
export function apiTimeValue(inputValue: string): string | null {
  if (inputValue === "") return null
  const match = /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(inputValue)
  if (match === null) return null
  return `${match[1]}:${match[2]}:${match[3] ?? "00"}`
}

export type QuietHoursResult =
  | { ok: true; update: NotificationPreferencesUpdate }
  | { ok: false; message: string }

/**
 * Build the quiet-hours half of a `PUT` body, or refuse.
 *
 * **Both bounds or neither is the only representable state** — the service
 * raises `ValueError` on a merged result with exactly one set and the router
 * turns that into a 422 (`routers/me.py:170`). Catching it here is not
 * decoration: the alternative is a reader who types a start time, tabs away, and
 * gets a red error for a form they have not finished filling in. The message is
 * about what to do next, not about what the server rejected.
 *
 * A start equal to its end is deliberately **allowed through** rather than
 * second-guessed here — the backend accepts it and this function's job is to
 * mirror the backend's rule, not to invent a stricter one the server would not
 * have applied.
 */
export function quietHoursUpdate(start: string, end: string): QuietHoursResult {
  const quietHoursStart = apiTimeValue(start)
  const quietHoursEnd = apiTimeValue(end)
  if ((quietHoursStart === null) !== (quietHoursEnd === null)) {
    return {
      ok: false,
      message: "Quiet hours need both a start and an end time. Set both, or clear both.",
    }
  }
  return { ok: true, update: { quietHoursStart, quietHoursEnd } }
}

/**
 * Whether quiet hours wrap past midnight, for the summary line only.
 *
 * Purely descriptive — the backend supports a wrapping window and this changes
 * no request. It exists because "22:00 to 07:00" read literally is an empty
 * range, and a reader who cannot tell whether we understood them that way has no
 * way to check short of waiting until 2am.
 */
export function quietHoursSummary(start: string | null, end: string | null): string | null {
  const from = timeInputValue(start)
  const to = timeInputValue(end)
  if (from === "" || to === "") return null
  const overnight = from > to
  return overnight
    ? `Pushes are held between ${from} and ${to} the next morning.`
    : `Pushes are held between ${from} and ${to}.`
}

/**
 * The PUT body for one weekly summary flip. One item, never the whole list,
 * for the same reason a toggle sends one key (see `NotificationPreferencesUpdate`).
 */
export function weeklySummaryUpdate(
  childId: string,
  subjectCode: string,
  enabled: boolean,
): NotificationPreferencesUpdate {
  return { weeklySummaries: [{ childId, subjectCode, enabled }] }
}

/** One instant email flipped: one item per `PUT` (N6). */
export function instantEmailUpdate(
  kind: InstantEmailKind,
  enabled: boolean,
): NotificationPreferencesUpdate {
  return { instantEmails: [{ kind, enabled }] }
}
