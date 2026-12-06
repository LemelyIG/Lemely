// web/src/portals/student/screens/practice/run/practiceRunModel.ts
/*
 * L3 practice run: every decision the run screens make, as pure functions.
 * The screens only render what these return. Copy comes from the approved
 * mock (`.impeccable/mocks/student-r2/pr.js`). The run is answered, submitted
 * and marked once at the end: there is no per-question check.
 */
import { ApiError } from "@/lib/api"
import type { PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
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

export type DotTone = "done" | "now" | "todo"
export type RunSheet = null | "leave" | "blank"

export interface RunState {
  total: number
  index: number
  answers: Record<string, LocalAnswer>
  flagged: Record<string, boolean>
  sheet: RunSheet
  submitError: string | null
}

export type RunAction =
  | { type: "answer"; questionRef: string; field: "answerText" | "workingText"; value: string }
  | { type: "goTo"; index: number }
  | { type: "next" }
  | { type: "skip" }
  | { type: "flag"; questionRef: string; flagged: boolean }
  | { type: "openSheet"; sheet: "leave" | "blank" }
  | { type: "closeSheet" }
  | { type: "submitFailed"; message: string }
  | { type: "clearSubmitError" }

const clamp = (i: number, total: number) => Math.max(0, Math.min(i, Math.max(0, total - 1)))

export function initialRunState(run: PracticeRun, cached: CachedAnswers | null): RunState {
  const server: Record<string, LocalAnswer> = {}
  const flagged: Record<string, boolean> = {}
  for (const q of run.questions) {
    server[q.questionRef] = { answerText: q.answerText, workingText: q.workingText }
    if (q.flagged) flagged[q.questionRef] = true
  }
  return {
    total: run.questions.length,
    index: clamp(run.resumeIndex, run.questions.length),
    answers: mergeAnswers(server, cached),
    flagged,
    sheet: null,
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
      return { ...state, index: clamp(action.index, state.total), sheet: null }
    case "next":
    case "skip":
      return { ...state, index: clamp(state.index + 1, state.total) }
    case "flag":
      return { ...state, flagged: { ...state.flagged, [action.questionRef]: action.flagged } }
    case "openSheet":
      return { ...state, sheet: action.sheet }
    case "closeSheet":
      return { ...state, sheet: null }
    case "submitFailed":
      return { ...state, sheet: null, submitError: action.message }
    case "clearSubmitError":
      return { ...state, submitError: null }
  }
}

// ── Start ───────────────────────────────────────────────────────────────

export function shouldShowStart(run: PracticeRun, cached: CachedAnswers | null): boolean {
  if (run.submissionStatus !== "not_started" && run.submissionStatus !== "in_progress") return false
  if (run.questions.some((q) => isQuestionAnswered(q))) return false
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
    const answer = state.answers[q.questionRef]
    return { tone: answer && isQuestionAnswered(answer) ? "done" : "todo", label }
  })
}

// ── Answering ───────────────────────────────────────────────────────────

export function answerKind(q: PracticeRunQuestion): AnswerInputKind {
  return answerInputKind(q.questionType, q.mcqOptions)
}

export function mcqTiles(options: readonly string[]) {
  return options.map((option, i) => {
    const letter = String.fromCharCode(65 + i)
    return { letter, option, body: option.trim().toUpperCase() === letter ? null : option }
  })
}

export type PrimaryAction =
  | { kind: "next"; label: "Next question" }
  | { kind: "finish"; label: "See my result" }

/** "Next question" on every question but the last; "See my result" on the last. Never disabled by the answer. */
export function primaryAction(run: PracticeRun, state: RunState): PrimaryAction {
  return state.index >= run.questions.length - 1
    ? { kind: "finish", label: "See my result" }
    : { kind: "next", label: "Next question" }
}

// ── Sheets ──────────────────────────────────────────────────────────────

export function blankPositions(run: PracticeRun, state: RunState): number[] {
  return run.questions
    .filter((q) => !isQuestionAnswered(state.answers[q.questionRef] ?? { answerText: null, workingText: null }))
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
