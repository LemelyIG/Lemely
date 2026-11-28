import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { QuestionResult, Result } from "@/lib/studentTypes"

type Q = { status: string; fetchStatus: string; data: unknown; error: unknown; isPending: boolean; isError: boolean; refetch: () => void }
const pending = (): Q => ({ status: "pending", fetchStatus: "fetching", data: undefined, error: null, isPending: true, isError: false, refetch: () => {} })
const ok = (data: unknown): Q => ({ status: "success", fetchStatus: "idle", data, error: null, isPending: false, isError: false, refetch: () => {} })
const failed = (error: unknown): Q => ({ status: "error", fetchStatus: "idle", data: undefined, error, isPending: false, isError: true, refetch: () => {} })

const mocks = vi.hoisted(() => ({
  paper: undefined as unknown as Q,
  questions: undefined as unknown as Q,
  attemptArgs: [] as unknown[][],
}))

vi.mock("@/lib/hooks/useParentPaperApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/useParentPaperApi")>()),
  useParentPaperResult: () => mocks.paper,
  useParentAttemptQuestions: (...args: unknown[]) => {
    mocks.attemptArgs.push(args)
    return mocks.questions
  },
}))
vi.mock("@/lib/hooks/useParentApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/useParentApi")>()),
  useChildren: () => ({ data: { children: [{ childId: "c1", displayName: "Amira" }, { childId: "c2", displayName: "Omar" }] }, isPending: false }),
}))
vi.mock("@/lib/hooks/useReferenceApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/useReferenceApi")>()),
  useReference: () => ({
    data: { subjects: [{ code: "0625", name: "Physics", qualificationLevel: "igcse" }], qualificationLevels: [] },
    isPending: false,
  }),
}))

import { ParentPaperResult } from "@/portals/parent/screens/ParentPaperResult"

const result = (over: Partial<Result> = {}): Result => ({
  code: "0625/32",
  paper: "Paper 3",
  session: "May/June 2026",
  markerLabel: "",
  headline: "A solid paper on waves",
  summary: "Most marks were lost on the last two questions.",
  awarded: 30,
  max: 40,
  pct: 75,
  grade: "A",
  boundaryYear: "2025",
  railLeft: 70,
  railFoot: "30/40",
  railNote: "",
  theory: [],
  integrity: [],
  provenance: "",
  attemptId: "a1",
  ...over,
})
const question = (id: string, over: Partial<QuestionResult> = {}): QuestionResult => ({
  questionId: id,
  awardedMarks: 1,
  maxMarks: 3,
  markerSource: "ai",
  topic: "Waves",
  plagiarismFlagged: false,
  questionResultId: `qr-${id}`,
  ...over,
})

function render(path = "/parent/children/c1/papers/7"): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      { initialEntries: [path] },
      createElement(Routes, null, createElement(Route, { path: "/parent/children/:childId/papers/:paperId", element: createElement(ParentPaperResult) })),
    ),
  )
}
const count = (html: string, needle: string) => html.split(needle).length - 1

beforeEach(() => {
  mocks.paper = pending()
  mocks.questions = pending()
  mocks.attemptArgs = []
})

describe("ParentPaperResult states", () => {
  it("loading: the head and its one h1 draw at once, with the switcher", () => {
    const html = render()
    expect(count(html, "<h1")).toBe(1)
    expect(count(html, "data-child-switcher")).toBe(1)
    expect(html).not.toContain("couldn")
  })

  it("ready: shows the paper, one h1, the question list, and no action of a student's", () => {
    mocks.paper = ok(result())
    mocks.questions = ok([question("1a"), question("1b", { awardedMarks: 3 })])
    const html = render()
    expect(count(html, "<h1")).toBe(1)
    expect(html).toContain("Physics")
    expect(html).toContain("A solid paper on waves")
    expect(html).toContain("0625/32")
    expect(html).toContain("All (2)")
    for (const banned of [">Share<", ">Delete<", "Mark your own answer", "/student/", "Try again on this paper", "Challenge"]) {
      expect(html, banned).not.toContain(banned)
    }
    expect(html).not.toMatch(/<button[^>]*>\s*(<svg[^>]*>.*?<\/svg>)?\s*(Share|Delete)/)
  })

  it("speaks of the child's teacher as theirs, never the parent's", () => {
    mocks.paper = ok(result())
    mocks.questions = ok([question("1a", { confidence: 0.5 }), question("1b")])
    const html = render()
    expect(html).toContain("flagged for their teacher")
    expect(html).toContain("their teacher may take a look")
    expect(html).not.toContain("your teacher")
  })

  it("asks for the questions under this child and this attempt", () => {
    mocks.paper = ok(result())
    mocks.questions = ok([question("1a")])
    render()
    expect(mocks.attemptArgs.at(-1)).toEqual(["c1", "a1"])
  })

  it("sparse: no attempt means no list and a plain line saying so", () => {
    mocks.paper = ok(result({ attemptId: null }))
    mocks.questions = { ...pending(), fetchStatus: "idle" }
    const html = render()
    expect(html).toContain("Question detail isn’t kept for this paper.")
    expect(html).not.toContain("All (")
  })

  it("sparse: a questions 404 reads the same as no detail kept", () => {
    mocks.paper = ok(result())
    mocks.questions = failed(new ApiError(404, "x", "Not found"))
    expect(render()).toContain("Question detail isn’t kept for this paper.")
  })

  it("shows an offline message when the paper request is paused", () => {
    mocks.paper = { ...pending(), fetchStatus: "paused" }
    expect(render()).toContain("Reconnect to view this paper")
  })

  it("keeps the recorded mark when the questions request is paused", () => {
    mocks.paper = ok(result())
    mocks.questions = { ...pending(), fetchStatus: "paused" }
    const html = render()
    expect(html).toContain("Reconnect to view the questions")
    expect(html).toContain("A solid paper on waves")
  })

  it("questions failing for another reason says so, with a retry, and keeps the header", () => {
    mocks.paper = ok(result())
    mocks.questions = failed(new ApiError(500, "x", "boom"))
    const html = render()
    expect(html).toContain("We couldn’t load the questions")
    expect(html).toContain("Try again")
    expect(html).toContain("A solid paper on waves")
  })

  it("error: a not-linked child gets the shared panel in parent words and the head stays", () => {
    mocks.paper = failed(new ApiError(404, "x", "Not found"))
    const html = render()
    expect(html).toContain("We couldn’t load this paper")
    expect(html).toContain("We couldn&#x27;t find that")
    expect(count(html, "<h1")).toBe(1)
    expect(count(html, "data-child-switcher")).toBe(1)
  })

  it("error: a 403 uses the not-shared sentence", () => {
    mocks.paper = failed(new ApiError(403, "x", "Forbidden"))
    expect(render()).toContain("aren&#x27;t shared with your account")
  })
})
