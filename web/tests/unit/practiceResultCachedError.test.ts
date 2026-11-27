import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"

const state = vi.hoisted(() => ({ result: {} as Record<string, unknown>, run: {} as Record<string, unknown>, summary: {} as Record<string, unknown> }))
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn(), useLocation: () => ({ state: null }), useParams: () => ({ assignmentId: "set-1" }) }))
vi.mock("@/lib/hooks/usePracticeApi", () => ({ usePracticeResult: () => state.result, useCreatePractice: () => ({}) }))
vi.mock("@/lib/hooks/usePracticeRunApi", () => ({ usePracticeRun: () => state.run, usePracticeSummary: () => state.summary }))
vi.mock("@/lib/hooks/useReferenceApi", () => ({ useSubjectName: () => "Biology" }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: vi.fn() }) }))
vi.mock("@/components/ui/sheet", () => ({
  Sheet: ({ children }: { children: ReactNode }) => createElement("div", null, children),
  SheetContent: ({ children }: { children: ReactNode }) => createElement("div", null, children),
  SheetTitle: ({ children }: { children: ReactNode }) => createElement("h2", null, children),
}))

import { PracticeResult } from "@/portals/student/screens/practice/PracticeResult"
import { AnswerSheet } from "@/portals/student/screens/practice/result/AnswerSheet"

function failed(data?: unknown) {
  return { status: "error", isError: true, data, error: new ApiError(500, "failure"), refetch: vi.fn(), fetchStatus: "idle" }
}

describe("practice results after a failed refetch", () => {
  it("keeps the cached result after a failed refetch, and shows the error when nothing is cached", () => {
    state.result = failed({ marked: false, submissionStatus: "in_progress", subjectCode: "bio" })
    expect(renderToStaticMarkup(createElement(PracticeResult))).toContain("This set isn&#x27;t finished")
    state.result = failed()
    expect(renderToStaticMarkup(createElement(PracticeResult))).toContain("Couldn&#x27;t load this practice set")
  })

  it("keeps the score and offers to retry a failed summary", () => {
    state.result = failed({ marked: true, submissionStatus: "marked", subjectCode: "bio", awardedMarks: 7, maximumMarks: 13, questions: [] })
    state.summary = failed()
    const html = renderToStaticMarkup(createElement(PracticeResult))
    expect(html).toContain("You scored")
    expect(html).toContain("Retry summary")
    expect(html).not.toContain("Your summary is on its way")
  })

  it("keeps the cached answer after a failed refetch, and shows the error when nothing is cached", () => {
    const props = { assignmentId: "set-1", questionRef: "q1", onClose: vi.fn() }
    state.run = failed({ questions: [{ questionRef: "q1", position: 1, prompt: "Cached question", answerText: "Cached answer" }] })
    const html = renderToStaticMarkup(createElement(AnswerSheet, props))
    expect(html).toContain("Cached question")
    expect(html).toContain("Cached answer")
    state.run = failed()
    expect(renderToStaticMarkup(createElement(AnswerSheet, props))).toContain("Couldn&#x27;t load this answer")
  })
})
