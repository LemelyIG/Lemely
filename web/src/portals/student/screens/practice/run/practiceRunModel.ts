// web/src/portals/student/screens/practice/run/practiceRunModel.ts
/*
 * L3 practice run: every decision the run screens make, as pure functions.
 * The screens only render what these return. Copy comes from the approved
 * mock (`.impeccable/mocks/student-r2/pr.js`). Copy for states the mock lacks
 * ("No marks this time", "Couldn't check this one") is listed in the plan's
 * Needs user decision 7.
 */
import { ApiError } from "@/lib/api"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"
import type { PracticeCheck, PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import type { BinnyMood } from "@/components/redesign"
import {
  answerInputKind,
  formatQuestionTopic,
  isQuestionAnswered,
  mergeAnswers,
  type AnswerInputKind,
  type CachedAnswers,
  type LocalAnswer,
} from "@/components/quiz/quizTakerData"

export const PRACTICE_HOME = "/student/practice"
export const CHECK_TIMEOUT_MS = 60_000

export type DotTone = "ok" | "part" | "no" | "now" | "todo"
export type RunSheet = null | "leave" | "blank"

export interface RunState {
  total: number
  index: number
  answers: Record<string, LocalAnswer>
  checks: Record<string, PracticeCheck>
  /** Questions whose model checks are used up (HTTP 429 `check_limit_reached`). */
  limited: Record<string, true>
  flagged: Record<string, boolean>
  revealRef: string | null
  sheet: RunSheet
  combo: number
  bestCombo: number
  wonMarks: number
  submitError: string | null
}

export type RunAction =
  | { type: "answer"; questionRef: string; field: "answerText" | "workingText"; value: string }
  | { type: "goTo"; index: number }
  | { type: "checkUpdated"; check: PracticeCheck; reveal?: boolean; answer?: LocalAnswer }
  | { type: "checkTimedOut"; questionRef: string }
  | { type: "checkLimitReached"; questionRef: string; reveal?: boolean }
  | { type: "next" }
  | { type: "skip" }
  | { type: "flag"; questionRef: string; flagged: boolean }
  | { type: "openSheet"; sheet: "leave" | "blank" }
  | { type: "closeSheet" }
  | { type: "restoreDraft"; questionRef: string; answer: LocalAnswer }
  | { type: "submitFailed"; message: string }
  | { type: "clearSubmitError" }

/** Same sentence as the server's submit refusal detail (`quiz_taking_repo.submit`), so both paths read alike. */
export const SUBMIT_STILL_CHECKING = "An answer is still being checked. Wait for it to finish and try again."

const clamp = (i: number, total: number) => Math.max(0, Math.min(i, Math.max(0, total - 1)))

const isLockedCheck = (check: PracticeCheck | null | undefined): boolean =>
  check?.status === "checking" || check?.status === "checked"

/**
 * N1: a dirty cached draft never stays the live answer of a question whose editor shows the server's locked
 * answer. Each such draft moves to `held` (a newer draft replaces an older held one) and the cache takes the
 * server answer, clean. Returns the same objects when nothing moves, so the caller can skip the storage writes.
 */
export function holdLockedDrafts(
  run: PracticeRun,
  cache: CachedAnswers,
  held: CachedAnswers,
): { cache: CachedAnswers; held: CachedAnswers } {
  let nextCache = cache
  let nextHeld = held
  for (const q of run.questions) {
    const draft = cache[q.questionRef]
    if (!isLockedCheck(q.check) || !draft?.dirty) continue
    nextHeld = { ...nextHeld, [q.questionRef]: { answerText: draft.answerText, workingText: draft.workingText, dirty: true } }
    nextCache = { ...nextCache, [q.questionRef]: { answerText: q.answerText, workingText: q.workingText, dirty: false } }
  }
  return { cache: nextCache, held: nextHeld }
}

/** N2: held drafts whose question is no longer locked; they go back in the editor. */
export function releasableDrafts(held: CachedAnswers, checks: Record<string, PracticeCheck>): string[] {
  return Object.keys(held).filter((ref) => !isLockedCheck(checks[ref]))
}

/** The server's "still being checked" refusal keeps its own sentence; everything else is a save failure. */
export function submitFailureMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 422 && err.detail === SUBMIT_STILL_CHECKING) return SUBMIT_STILL_CHECKING
  return studentSaveFailureMessage(err)
}

/** R6: only the "still being checked" refusal goes stale when a check settles; any other error stays. */
const settledSubmitError = (error: string | null): string | null => (error === SUBMIT_STILL_CHECKING ? null : error)

export function initialRunState(run: PracticeRun, cached: CachedAnswers | null): RunState {
  const server: Record<string, LocalAnswer> = {}
  const checks: Record<string, PracticeCheck> = {}
  const flagged: Record<string, boolean> = {}
  for (const q of run.questions) {
    server[q.questionRef] = { answerText: q.answerText, workingText: q.workingText }
    if (q.check) checks[q.questionRef] = q.check
    if (q.flagged) flagged[q.questionRef] = true
  }
  const answers = mergeAnswers(server, cached)
  for (const q of run.questions) {
    if (isLockedCheck(q.check)) answers[q.questionRef] = server[q.questionRef]
  }
  return {
    total: run.questions.length,
    index: clamp(run.resumeIndex, run.questions.length),
    answers,
    checks,
    limited: {},
    flagged,
    revealRef: null,
    sheet: null,
    combo: run.combo,
    bestCombo: run.bestCombo,
    wonMarks: run.wonMarks,
    submitError: null,
  }
}

export function runReducer(state: RunState, action: RunAction): RunState {
  switch (action.type) {
    case "answer": {
      const prev = state.answers[action.questionRef] ?? { answerText: null, workingText: null }
      return { ...state, answers: { ...state.answers, [action.questionRef]: { ...prev, [action.field]: action.value } } }
    }
    case "goTo":
      return { ...state, index: clamp(action.index, state.total), revealRef: null, sheet: null }
    case "checkUpdated": {
      const { [action.check.questionRef]: _cleared, ...limited } = state.limited
      const useTotals = action.check.wonMarks >= state.wonMarks
      return {
        ...state,
        limited,
        checks: { ...state.checks, [action.check.questionRef]: action.check },
        revealRef: action.reveal === false ? state.revealRef : action.check.questionRef,
        answers: action.answer ? { ...state.answers, [action.check.questionRef]: action.answer } : state.answers,
        submitError: action.check.status === "checking" ? state.submitError : settledSubmitError(state.submitError),
        combo: useTotals ? action.check.combo : state.combo,
        bestCombo: useTotals ? action.check.bestCombo : state.bestCombo,
        wonMarks: useTotals ? action.check.wonMarks : state.wonMarks,
      }
    }
    case "checkLimitReached":
      return { ...state, limited: { ...state.limited, [action.questionRef]: true }, revealRef: action.reveal === false ? state.revealRef : action.questionRef }
    case "checkTimedOut": {
      const current = state.checks[action.questionRef]
      if (!current || current.status !== "checking") return state
      return { ...state, submitError: settledSubmitError(state.submitError), checks: { ...state.checks, [action.questionRef]: { ...current, status: "failed", error: "check_failed" } } }
    }
    case "restoreDraft":
      return { ...state, answers: { ...state.answers, [action.questionRef]: action.answer } }
    case "next":
    case "skip":
      return { ...state, revealRef: null, index: clamp(state.index + 1, state.total) }
    case "flag":
      return { ...state, flagged: { ...state.flagged, [action.questionRef]: action.flagged } }
    case "openSheet":
      return { ...state, sheet: action.sheet }
    case "closeSheet":
      return { ...state, sheet: null }
    case "submitFailed":
      return { ...state, sheet: null, revealRef: null, submitError: action.message }
    case "clearSubmitError":
      return { ...state, submitError: null }
  }
}

// ── Start ───────────────────────────────────────────────────────────────

export function shouldShowStart(run: PracticeRun, cached: CachedAnswers | null): boolean {
  if (run.submissionStatus !== "not_started" && run.submissionStatus !== "in_progress") return false
  if (run.questions.some((q) => q.check !== null || isQuestionAnswered(q))) return false
  if (cached && Object.values(cached).some((entry) => isQuestionAnswered(entry))) return false
  return true
}

export function runRedirect(run: PracticeRun): "result" | null {
  return run.submissionStatus === "submitted" || run.submissionStatus === "marked" ? "result" : null
}

export function estimatedMinutes(questions: readonly PracticeRunQuestion[]): number {
  const marks = questions.reduce((sum, q) => sum + q.totalMarks, 0)
  return Math.max(1, Math.round(marks * 0.75))
}

export interface StartView {
  title: string
  sub: string
  goal: { value: string; title: string; sub: string } | null
  covers: string[]
}

export function startView(run: PracticeRun, subjectName: string): StartView {
  const title = run.focusTopic ? formatQuestionTopic(run.focusTopic) : subjectName
  const n = run.questions.length
  return {
    title,
    sub: `${subjectName} · ${n} question${n === 1 ? "" : "s"} · about ${estimatedMinutes(run.questions)} min`,
    goal: run.marksToWin
      ? { value: `+${run.marksToWin}`, title: "marks to win back", sub: `What ${title} cost you on your last paper` }
      : null,
    covers: run.includedTopics.map((t) => formatQuestionTopic(t)),
  }
}

// ── Header ──────────────────────────────────────────────────────────────

export function progressDots(run: PracticeRun, state: RunState): { tone: DotTone; label: string }[] {
  return run.questions.map((q, i) => {
    const label = `Question ${i + 1} of ${run.questions.length}`
    if (i === state.index) return { tone: "now", label }
    const c = state.checks[q.questionRef]
    if (!c || c.status !== "checked" || c.awardedMarks === null) return { tone: "todo", label }
    if (c.awardedMarks >= c.maximumMarks) return { tone: "ok", label }
    return { tone: c.awardedMarks > 0 ? "part" : "no", label }
  })
}

export function wonMeta(run: PracticeRun, state: RunState) {
  const target = run.marksToWin ?? run.totalMarks
  return {
    won: state.wonMarks,
    target,
    pct: target > 0 ? Math.min(1, state.wonMarks / target) : 0,
    suffix: run.marksToWin ? `of ${target} marks back` : `of ${target} marks`,
  }
}

// ── Answering ───────────────────────────────────────────────────────────

export function answerKind(q: PracticeRunQuestion): AnswerInputKind {
  return answerInputKind(q.questionType, q.mcqOptions)
}

export function canCheck(_q: PracticeRunQuestion, answer: LocalAnswer | undefined): boolean {
  return !!answer && isQuestionAnswered(answer)
}

export function mcqTiles(options: readonly string[]) {
  return options.map((option, i) => {
    const letter = String.fromCharCode(65 + i)
    return { letter, option, body: option.trim().toUpperCase() === letter ? null : option }
  })
}

export type PrimaryAction =
  | { kind: "check"; label: "Check" | "Try again"; disabled: boolean }
  | { kind: "waitOnline"; label: "Check when online"; disabled: true }
  | { kind: "checking"; label: "Checking…"; disabled: true }
  | { kind: "next"; label: "Next question"; disabled: false }
  | { kind: "finish"; label: "See my result"; disabled: false }

export function primaryAction(run: PracticeRun, state: RunState, online: boolean): PrimaryAction {
  const q = run.questions[state.index]
  const c = q ? state.checks[q.questionRef] : undefined
  const isLast = state.index === run.questions.length - 1
  if (c?.status === "checked" || (q && state.limited[q.questionRef])) return isLast ? { kind: "finish", label: "See my result", disabled: false } : { kind: "next", label: "Next question", disabled: false }
  if (c?.status === "checking") return { kind: "checking", label: "Checking…", disabled: true }
  if (isLast && q && !canCheck(q, state.answers[q.questionRef])) return { kind: "finish", label: "See my result", disabled: false }
  if (!online) return { kind: "waitOnline", label: "Check when online", disabled: true }
  const label = c?.status === "failed" ? "Try again" : "Check"
  return { kind: "check", label, disabled: !q || !canCheck(q, state.answers[q.questionRef]) }
}

// ── Reveal ──────────────────────────────────────────────────────────────

export type RevealKind = "ok" | "part" | "zero" | "wait" | "failed" | "limit"

export interface RevealView {
  kind: RevealKind
  title: string
  sub: string | null
  badge: string | null
  marks: string | null
  comboLine: string | null
  mood: BinnyMood | null
  points: PracticeCheck["points"]
  answerLine: string | null
  reviewLine: string | null
  showChallenge: boolean
}

export function marksLabel(n: number): string {
  return `+${n} mark${n === 1 ? "" : "s"}`
}

/** The reveal for a question whose model checks are used up. Its answer is kept and marked on finish. */
export function limitRevealView(): RevealView {
  return {
    kind: "limit", title: "Try this one later", sub: "You've used all your checks on this question. It gets marked when you finish.",
    badge: null, marks: null, comboLine: null, mood: null, points: [], answerLine: null, reviewLine: null, showChallenge: false,
  }
}

/** A checked answer that earned every mark. The multiple-choice tile the student picked turns green for it. */
export function checkIsFullMarks(check: PracticeCheck | undefined): boolean {
  return check?.status === "checked" && check.awardedMarks !== null && check.awardedMarks >= check.maximumMarks
}

export function revealView(check: PracticeCheck | undefined, questionType: string): RevealView | null {
  if (!check) return null
  const base: RevealView = {
    kind: "wait", title: "", sub: null, badge: null, marks: null, comboLine: null, mood: null,
    points: check.points, answerLine: null,
    reviewLine: check.needsTeacherReview ? "Teacher will check this one" : null,
    showChallenge: false,
  }
  if (check.status === "checking") {
    return { ...base, kind: "wait", title: "Checking your working…", sub: "Method marks too. A few seconds.", mood: "thinking" }
  }
  if (check.status === "failed" || check.awardedMarks === null) {
    return { ...base, kind: "failed", title: "Couldn't check this one", sub: "It gets marked when you finish." }
  }
  const a = check.awardedMarks
  const m = check.maximumMarks
  if (a >= m) {
    const combo = check.combo >= 2
    return { ...base, kind: "ok", title: "Spot on", marks: marksLabel(a), comboLine: combo ? `${check.combo} in a row` : null, mood: combo ? "happy" : null }
  }
  const answerLine = questionType === "mcq" && check.correctOption ? `The answer is ${check.correctOption}` : null
  if (a > 0) {
    return { ...base, kind: "part", title: "So close", badge: `${a}/${m}`, marks: marksLabel(a), answerLine, showChallenge: true }
  }
  return { ...base, kind: "zero", title: "No marks this time", badge: `0/${m}`, marks: marksLabel(0), answerLine, showChallenge: true }
}

// ── Sheets ──────────────────────────────────────────────────────────────

export function blankPositions(run: PracticeRun, state: RunState): number[] {
  return run.questions
    .filter((q) => {
      const c = state.checks[q.questionRef]
      if (c && c.status !== "failed") return false
      const a = state.answers[q.questionRef] ?? { answerText: null, workingText: null }
      return !isQuestionAnswered(a)
    })
    .map((q) => q.position)
}

function listWords(ns: number[]): string {
  if (ns.length <= 1) return ns.join("")
  return `${ns.slice(0, -1).join(", ")} and ${ns[ns.length - 1]}`
}

export function blankSheetCopy(positions: number[]) {
  const first = positions[0]
  if (positions.length === 1) {
    return { title: "One question left blank", body: `Question ${first} has no answer. Blank answers score 0.`, go: `Go to question ${first}` }
  }
  return {
    title: `${positions.length} questions left blank`,
    body: `Questions ${listWords(positions)} have no answers. Blank answers score 0.`,
    go: `Go to question ${first}`,
  }
}

export function leaveCopy(position: number): string {
  return `Your answers are saved. Pick up at question ${position} any time from Home.`
}

// ── Keyboard (desktop DR frame) ─────────────────────────────────────────

export interface KeyContext {
  kind: AnswerInputKind
  optionCount: number
  blocked: boolean
  inTextField: boolean
  inTextarea: boolean
}

export type KeyAction = { type: "choose"; index: number } | { type: "primary" }

export function keyAction(key: string, ctx: KeyContext): KeyAction | null {
  if (ctx.blocked) return null
  if (key === "Enter") return ctx.inTextarea ? null : { type: "primary" }
  if (ctx.inTextField || ctx.kind !== "mcq" || key.length !== 1) return null
  const index = key.toUpperCase().charCodeAt(0) - 65
  return index >= 0 && index < Math.min(4, ctx.optionCount) ? { type: "choose", index } : null
}

/**
 * What Enter does while a reveal may be open. A failed check retries instead of skipping the question.
 * A focused button keeps its own click, so "Check it later" stays reachable from the keyboard. The reveal
 * focuses its primary button when it opens, so this only matters after focus has moved.
 */
export type EnterTarget = "primary" | "next" | "retry" | "native"

export function enterTarget(reveal: RevealKind | null, buttonFocused: boolean): EnterTarget {
  if (buttonFocused) return "native"
  if (reveal === null || reveal === "wait") return "primary"
  return reveal === "failed" ? "retry" : "next"
}

// ── Errors (ER frame) ───────────────────────────────────────────────────

export interface RunErrorCopy {
  title: string
  body: string
  retry: boolean
}

export function runErrorCopy(error: unknown): RunErrorCopy {
  if (error instanceof ApiError && error.status === 403) {
    return { title: "This set isn't yours", body: "Open your own practice from the Practice tab.", retry: false }
  }
  if (error instanceof ApiError && error.status === 404) {
    return { title: "We couldn't find this set", body: "Start a new one from the Practice tab.", retry: false }
  }
  return { title: "We couldn't load this set", body: "Check your connection, then try again. Nothing you answered is lost.", retry: true }
}

export const EMPTY_SET_COPY: RunErrorCopy = {
  title: "This set has no questions",
  body: "Build another one from the Practice tab.",
  retry: false,
}
