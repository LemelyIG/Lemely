import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it, vi } from "vitest"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import { WinRows } from "@/portals/student/screens/result/WinRows"
import { winRows } from "@/portals/student/screens/result/resultModel"

/* The container is the one part that holds hooks (router, toast, query client, the reducer, refs), so it is
   rendered once for real, inside the providers it needs. Its handlers are tested where they are decided:
   `flowHandlers` and `submitChallenge` in resultChallengeFlow.test.ts, the view in resultWinRows.test.ts. */

/* The real provider portals into document.body, which a node render does not have. */
vi.mock("@/components/ui/toast", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/ui/toast")>()),
  useToast: () => ({ toast: vi.fn(), dismiss: vi.fn() }),
}))

function q(i: number, lost = 3): ResultQuestion {
  return {
    questionResultId: `qr-${i}`,
    questionId: String(i),
    topic: `Topic${i} · part`,
    awardedMarks: 1,
    maxMarks: 1 + lost,
    lostMarks: lost,
    confidence: 0.6,
    feedback: `Why ${i}`,
    schemeText: null,
    hasCrop: false,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    confirmChallenge: false,
    minReasonChars: 20,
    needsSchemeTick: false,
  }
}

const result = {
  attemptId: "a1",
  viewer: "student",
  subjectCode: "0580",
  awardedMarks: 10,
  maxMarks: 40,
  questions: Array.from({ length: 8 }, (_, i) => q(i + 1, 8 - i)),
  challengeLimit: 3,
  challengesUsed: 0,
  reviewer: { teacherName: "Ms. Hanna", className: "10B" },
} as unknown as PaperResult

function render(expanded: boolean, onExpand = vi.fn()) {
  const client = new QueryClient()
  return renderToStaticMarkup(
    h(
      QueryClientProvider,
      { client },
      h(MemoryRouter, null, h(WinRows, { result, rows: winRows(result), expanded, onExpand })),
    ),
  )
}

describe("WinRows (container)", () => {
  it("renders the section with the first six answers and the way to see the rest", () => {
    const out = render(false)
    expect(out).toContain("Marks you can win")
    expect(out).toContain("Q1 · Topic1 · part")
    expect(out).toContain("Q6 · Topic6 · part")
    expect(out).not.toContain("Q7 · Topic7 · part")
    expect(out).toContain("Show all answers")
  })

  it("expanded shows every answer and no more button", () => {
    const out = render(true)
    expect(out).toContain("Q8 · Topic8 · part")
    expect(out).not.toContain("Show all answers")
  })

  it("starts with every row closed and no dialog up", () => {
    const out = render(false)
    expect(out).not.toMatch(/aria-expanded="true"/)
    expect(out).not.toContain("Send challenge")
    expect(out).not.toContain("Yes, challenge")
  })
})
