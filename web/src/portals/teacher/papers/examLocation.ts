import type { ClassExam } from "@/lib/classExamTypes"
import type { Opener } from "./components/answersFocus"

export type ExamView = "summary" | "heatmap"
/** What the screen draws: the calm summary, the heatmap, one question's answers, or the heatmap with one cell's answer beside it. */
export type ExamPane = "summary" | "heatmap" | "answers" | "heatmap-answer"

export interface ExamLocation {
  view: ExamView
  questionId: string | null
  attemptId: string | null
  pane: ExamPane
}

type Patch = Record<string, string | null>

/**
 * What the URL (`view`, `q`, `a`) asks for, checked against the loaded exam so a stale link or a typed value
 * never leaves a blank or broken pane. An unknown view is the summary; the heatmap needs enough papers; a
 * question must be one of the exam's; an answer must belong to a shared student and needs its question.
 * A class with too few papers has no per-question picture, so `q` means nothing there.
 */
export function examLocation(params: URLSearchParams, exam: Pick<ClassExam, "heatmapReady" | "questions" | "students">): ExamLocation {
  const view: ExamView = params.get("view") === "heatmap" && exam.heatmapReady ? "heatmap" : "summary"
  const q = params.get("q")
  const questionId = exam.heatmapReady && q !== null && exam.questions.some((x) => x.questionId === q) ? q : null
  const a = params.get("a")
  const attemptId = questionId !== null && a !== null && exam.students.some((s) => s.attemptId === a && !s.unshared) ? a : null
  const pane: ExamPane = questionId === null ? view : view === "heatmap" && attemptId !== null && params.get("origin") === "cell" ? "heatmap-answer" : "answers"
  return { view, questionId, attemptId, pane }
}

/** The params with `patch` applied (`null` removes a key), as a copy. */
export function patchParams(current: URLSearchParams, patch: Patch): URLSearchParams {
  const next = new URLSearchParams(current)
  for (const [key, value] of Object.entries(patch)) {
    if (value === null) next.delete(key)
    else next.set(key, value)
  }
  return next
}

/**
 * Stepping from one answer to the next while the answers stay open replaces the history entry, so Back leaves
 * the answers in one press instead of walking every step. Opening and closing are real steps and push one.
 */
export function replacesHistory(current: ExamLocation, patch: Patch): boolean {
  return current.attemptId !== null && Boolean(patch.a)
}

export interface ExamActionDeps {
  params: URLSearchParams
  location: ExamLocation
  setParams: (next: URLSearchParams, options: { replace: boolean }) => void
  /** Remembers which control opened the answers, so focus can return to it when they close. */
  remember: (opener: Opener | null) => void
}

/** The handlers the exam screen hands its panes. Each writes the URL; none holds state of its own. */
export function examActions({ params, location, setParams, remember }: ExamActionDeps) {
  const go = (patch: Patch) => setParams(patchParams(params, patch), { replace: replacesHistory(location, patch) })
  return {
    onView: (view: ExamView) => {
      remember(null)
      go({ view: view === "summary" ? null : view, q: null, a: null, origin: null })
    },
    onSelectQuestion: (questionId: string) => {
      remember({ kind: "question", questionId })
      go({ q: questionId, a: null, origin: null })
    },
    onSelectCell: (attemptId: string, questionId: string) => {
      remember({ kind: "cell", attemptId, questionId })
      go({ a: attemptId, q: questionId, origin: "cell" })
    },
    /** An empty id clears the answer and keeps the question (the phone's Answers button). */
    onSelectAnswer: (attemptId: string) => go({ a: attemptId || null }),
    onClose: () => go({ q: null, a: null, origin: null }),
  }
}
