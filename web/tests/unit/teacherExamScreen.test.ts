import { readFileSync } from "node:fs"
import { join } from "node:path"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { ClassExam } from "@/lib/classExamTypes"
import { ExamScreen } from "@/portals/teacher/papers/ExamScreen"
import { ExamHeader } from "@/portals/teacher/papers/components/ExamHeader"
import { LostMarks } from "@/portals/teacher/papers/components/LostMarks"
import { QuestionBars } from "@/portals/teacher/papers/components/QuestionBars"
import { stripComments } from "./support/jsxSource"

/*
 * Task 10 · the teacher exam screen (frames X5, T_X5, M_exam, Z_exam_sparse, L_exam, R_exam).
 *
 * The suite runs in Node with no DOM (D3.20), so the screen is rendered to static markup with the exam
 * query mocked at the hook, as `teacherPapersHome.test.ts` does for the entries above it. Wiring that
 * markup cannot show (the focus handoff's exam key, the download toast) is read from source.
 */

type NoticeProps = { retry: () => unknown; pending: boolean }
const state = vi.hoisted(() => ({ exam: {} as unknown }))
const notices = vi.hoisted(() => ({ calls: [] as Array<{ props: NoticeProps; element: { props: { children: unknown } } }> }))
vi.mock("@/portals/teacher/papers/components/RefreshNotice", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/portals/teacher/papers/components/RefreshNotice")>()
  return {
    ...actual,
    RefreshNotice: (props: NoticeProps) => {
      const element = actual.RefreshNotice(props)
      notices.calls.push({ props, element })
      return element
    },
  }
})
type GateProps = { error: { body: (error: unknown) => string; secondaryAction?: { label: string; onClick: () => void } } }
const gates = vi.hoisted(() => ({ calls: [] as Array<{ props: GateProps }> }))
vi.mock("@/components/ui/query-state", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/ui/query-state")>()
  return {
    ...actual,
    QueryState: (props: GateProps) => {
      gates.calls.push({ props })
      return (actual.QueryState as (p: unknown) => unknown)(props)
    },
  }
})
const nav = vi.hoisted(() => ({ navigate: vi.fn() }))
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => nav.navigate,
}))
vi.mock("@/lib/hooks/useClassExams", () => ({ useClassExam: () => state.exam }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: vi.fn(), dismiss: vi.fn() }) }))

const ROOT = join(import.meta.dirname, "..", "..")
const PAPERS = "src/portals/teacher/papers"
const source = (file: string) => stripComments(readFileSync(join(ROOT, PAPERS, file), "utf8"))

const student = (i: number, over: Record<string, unknown> = {}) => ({
  studentId: `s${i}`,
  displayName: `Student Number${i}`,
  attemptId: `a${i}`,
  awardedMarks: 40 + i,
  maximumMarks: 80,
  percentage: 50 + i,
  grade: "C",
  deltaPercent: i,
  unshared: false,
  recordedAt: "2025-06-10",
  ...over,
})
const question = (id: string, averagePercent: number) => ({ questionId: id, topic: `Topic ${id}`, maximumMarks: 4, averagePercent, blankCount: 0 })
const exam = (over: Record<string, unknown> = {}) => ({
  classId: "c1",
  className: "10B",
  studentCount: 28,
  examKey: "k1",
  title: "Mathematics Paper 4",
  code: "0580/42",
  session: "May/Jun 2025",
  paperCount: 5,
  unsharedCount: 1,
  average: 63,
  highest: 91,
  lowest: 22,
  gradeCounts: [
    { grade: "A", count: 1 },
    { grade: "B", count: 2 },
    { grade: "C", count: 2 },
  ],
  heatmapReady: true,
  heatmapMinPapers: 5,
  answersToReview: 3,
  questions: [question("1", 82), question("2", 31), question("3", 55), question("4", 12)],
  students: [1, 2, 3, 4, 5].map((i) => student(i)).concat(student(6, { unshared: true })),
  heatmap: [],
  ...over,
})
const sparse = (over: Record<string, unknown> = {}) =>
  exam({ paperCount: 3, unsharedCount: 0, heatmapReady: false, answersToReview: 0, students: [1, 2, 3].map((i) => student(i)), ...over })

const success = (data: unknown) => ({ status: "success", data, error: null, refetch: vi.fn(), isFetching: false })
const refreshError = (data: unknown, isFetching = false) => ({ status: "error", data, error: new Error("failed"), refetch: vi.fn(), isFetching })

function render(search = "") {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      { initialEntries: [`/teacher/classes/c1/papers/k1${search}`] },
      createElement(
        QueryClientProvider,
        { client: new QueryClient() },
        createElement(Routes, null, createElement(Route, { path: "/teacher/classes/:classId/papers/:examKey", element: createElement(ExamScreen) })),
      ),
    ),
  )
}
const visibleText = (html: string) => html.replace(/<!--[\s\S]*?-->/g, "").replace(/<[^>]*>/g, " ")
const h1s = (html: string) => html.match(/<h1\b/g) ?? []

const NOTICE_TEXT = "Couldn&#x27;t refresh"
const pressRetry = (element: { props: { children: unknown } }) => {
  const button = (element.props.children as Array<{ props: { onClick?: () => void } }>).find((c) => typeof c.props.onClick === "function")
  expect(button).toBeDefined()
  button?.props.onClick?.()
}

beforeEach(() => {
  notices.calls.length = 0
  gates.calls.length = 0
  nav.navigate.mockClear()
  state.exam = success(exam())
})

describe("exam screen header", () => {
  it("names the paper once, with its code, session and counts in mono and a way back to the class", () => {
    const html = render()
    expect(h1s(html)).toHaveLength(1)
    expect(html).toMatch(/<h1[^>]*>Mathematics Paper 4<\/h1>/)
    expect(html).toMatch(/font-mono[^>]*>0580\/42 · May\/Jun 2025 · 5 papers · 1 unshared</)
    expect(html).toContain('href="/teacher/classes/c1/papers"')
    expect(html).toContain("10B")
  })
  it("omits the unshared count when every paper is shared", () => {
    state.exam = success(exam({ unsharedCount: 0, students: [1, 2, 3, 4, 5].map((i) => student(i)) }))
    expect(render()).not.toContain("unshared")
  })
  it("offers the marks download on desktop and as a labelled icon on the phone", () => {
    const html = render()
    expect(html).toContain("Download marks")
    expect(html).toMatch(/<button[^>]*aria-label="Download marks"/)
  })
  it("never uses an exclamation mark in what it says", () => {
    expect(visibleText(render())).not.toContain("!")
    state.exam = success(sparse())
    expect(visibleText(render())).not.toContain("!")
  })
})

describe("exam summary", () => {
  it("shows the needs strip, the spread, the lost marks and the lowest students", () => {
    const html = render()
    expect(html).toMatch(/<b[^>]*>3<\/b>\s*<span[^>]*>answers to review<\/span>/)
    expect(html).toContain("class average")
    expect(html).toContain("Where the class lost marks")
    // lowest averages first: Q4 12%, Q2 31%, Q3 55%
    expect(html.indexOf("Topic 4")).toBeLessThan(html.indexOf("Topic 2"))
    expect(html).toContain("Assign practice")
    expect(html).toContain("lowest first")
    expect(html).toContain("Student Number1")
    expect(html).toContain("Student Number3")
  })
  it("lists only the three lowest shared students until Show all, and counts every paper in the button", () => {
    const html = render()
    expect(html).not.toContain("Student Number4")
    expect(html).not.toContain("Student Number6")
    expect(html).toContain("Show all 6")
  })
  it("carries the phone's Questions and Students switch", () => {
    const html = render()
    expect(html).toContain('aria-label="Show"')
    expect(html).toContain("Questions")
  })
  it("drops the needs strip when nothing needs the teacher", () => {
    state.exam = success(exam({ answersToReview: 0 }))
    expect(render()).not.toContain("answers to review")
  })
})

describe("exam screen with few papers (Z_exam_sparse)", () => {
  beforeEach(() => {
    state.exam = success(sparse())
  })
  it("says how many are marked and offers Add papers", () => {
    const html = render()
    expect(html).toContain("3 of 28 papers marked")
    expect(html).toContain("Add papers")
    expect(html).toContain("average so far")
    expect(html).toContain("Marked so far")
  })
  it("withholds the class picture until enough papers are marked", () => {
    expect(render()).not.toContain("Where the class lost marks")
  })
  it("lists every marked student with the unshare control", () => {
    const html = render()
    expect(html).toContain("Student Number1")
    expect(html).toContain("Student Number3")
    expect(html).toContain("Unshare")
  })
})

describe("exam screen states (L_exam, R_exam)", () => {
  it("loading keeps one screen-reader heading and shows the skeleton", () => {
    state.exam = { status: "pending", data: undefined, error: null, refetch: vi.fn(), fetchStatus: "fetching" }
    const html = render()
    expect(html).toContain("aria-busy")
    expect(h1s(html)).toHaveLength(1)
    expect(html).toMatch(/<h1[^>]*sr-only[^>]*>Exam<\/h1>/)
    expect(notices.calls).toHaveLength(0)
  })
  it("a failed first load says so, keeps one heading and offers retry", () => {
    state.exam = { status: "error", data: undefined, error: new Error("failed"), refetch: vi.fn() }
    const html = render()
    expect(html).toContain("Couldn’t load this exam.")
    expect(html).toContain("Try again")
    expect(h1s(html)).toHaveLength(1)
    expect(html).not.toContain(NOTICE_TEXT)
    expect(notices.calls).toHaveLength(0)
  })
  // The backend answers 403, 404 or 422 for a class, exam or key that is not this teacher's. Retrying that
  // never works, and telling the teacher to check their connection is wrong: say what the server said, and
  // leave a way out to the class's papers.
  it("a bad class or exam gets the server's reason, not a connection hint, and a way back to the papers", () => {
    state.exam = { status: "error", data: undefined, error: new ApiError(404, "Not Found", "No such exam"), refetch: vi.fn() }
    const html = render()
    expect(html).toContain("No such exam")
    expect(html).not.toContain("Check your connection")
    expect(html).toContain("Back to papers")
    expect(gates.calls).toHaveLength(1)
    const { secondaryAction } = gates.calls[0].props.error
    expect(secondaryAction?.label).toBe("Back to papers")
    expect(nav.navigate).not.toHaveBeenCalled()
    secondaryAction?.onClick()
    expect(nav.navigate).toHaveBeenCalledExactlyOnceWith("/teacher/classes/c1/papers")
  })
  it("still names the connection when there was no response at all", () => {
    state.exam = { status: "error", data: undefined, error: new ApiError(0, "Failed to fetch"), refetch: vi.fn() }
    const html = render()
    expect(html).toContain("Check your connection")
    expect(html).toContain("Back to papers")
  })
  it("keeps the loaded exam and offers retry when a refresh fails", () => {
    state.exam = refreshError(exam())
    const html = render()
    expect(html).toContain("Mathematics Paper 4")
    expect(html).toContain("Where the class lost marks")
    expect(html).toContain(NOTICE_TEXT)
    expect(html).toContain("Try again")
    expect(html).not.toContain("Couldn’t load this exam.")
    expect(h1s(html)).toHaveLength(1)
  })
  it("shows the retry as pending while it is retried", () => {
    state.exam = refreshError(exam(), true)
    const html = render()
    expect(html).toContain("Trying again")
    expect(html).toMatch(/<button[^>]*disabled/)
  })
  it("wires the refresh notice's retry to the exam query refetch", () => {
    const query = refreshError(exam())
    state.exam = query
    render()
    expect(notices.calls).toHaveLength(1)
    expect(query.refetch).not.toHaveBeenCalled()
    pressRetry(notices.calls[0].element)
    expect(query.refetch).toHaveBeenCalledTimes(1)
  })
  it("shows no refresh notice on a healthy exam", () => {
    const html = render()
    expect(html).not.toContain(NOTICE_TEXT)
    expect(notices.calls).toHaveLength(0)
  })
})

/*
 * The view (`view`) and the open question (`q`) are written to the URL by nothing yet: the heatmap and the
 * answers pane arrive with Task 11. Until then the controls that would set them do nothing a teacher can
 * see, so the screen does not render them. Each component takes its handler as an optional prop and renders
 * the control only when it is given one, so Task 11 restores a control by passing the handler (ExamScreen
 * passes `viewSwitch` to ExamHeader, and `selectedQuestion` with `onSelectQuestion` to ExamSummary). The
 * second half of this block pins that path, so it is still working when Task 11 picks it up.
 */
describe("controls that wait for Task 11 (view and q are not wired yet)", () => {
  const assertNoDeadControls = (html: string) => {
    expect(html).not.toContain("Heatmap")
    expect(html).not.toContain('aria-label="Exam view"')
    expect(html).not.toContain("See answers")
    expect(html).not.toContain("aria-pressed")
    const byQuestion = html.match(/aria-label="By question"[^]*?<\/ul>/)?.[0] ?? ""
    expect(byQuestion).toContain("Topic 4")
    expect(byQuestion).not.toContain("<button")
  }
  it("renders no Heatmap switch, See answers or question buttons on a full exam", () => {
    const html = render()
    assertNoDeadControls(html)
    expect(html).toContain("Assign practice") // this one works today: it opens the quiz form
  })
  it("renders none of them with view and q in the URL, and does not break", () => {
    assertNoDeadControls(render("?view=heatmap&q=2"))
  })
  it("renders none of them on a sparse exam", () => {
    state.exam = success(sparse())
    const html = render()
    expect(html).not.toContain("Heatmap")
    expect(html).not.toContain('aria-label="Exam view"')
  })

  const header = (e: unknown, extra: Record<string, unknown> = {}) =>
    renderToStaticMarkup(createElement(MemoryRouter, null, createElement(ExamHeader, { exam: e as ClassExam, ...extra })))
  const viewSwitch = { view: "summary" as const, onView: vi.fn() }

  it("ExamHeader draws the Summary and Heatmap switch once it is given one", () => {
    const html = header(exam(), { viewSwitch })
    expect(html).toContain('aria-label="Exam view"')
    expect(html).toMatch(/<button[^>]*>Summary/)
    expect(html).toMatch(/<button[^>]*>Heatmap/)
    expect(html).not.toMatch(/<button[^>]*\sdisabled=""[^>]*>Heatmap/)
  })
  it("ExamHeader says in visible text why Heatmap is off, and points the button at it", () => {
    const html = header(sparse(), { viewSwitch })
    expect(html).toMatch(/<button[^>]*\sdisabled=""[^>]*>Heatmap/)
    const describedBy = html.match(/<button[^>]*aria-describedby="([^"]+)"[^>]*>Heatmap/)?.[1]
    expect(describedBy).toBeTruthy()
    expect(html).toMatch(new RegExp(`id="${describedBy}"[^>]*>Heatmap shows once 5 papers are marked<`))
    expect(header(exam(), { viewSwitch })).not.toContain("papers are marked")
  })
  it("LostMarks offers See answers and selectable rows only with a handler", () => {
    const items = [{ questionId: "4", label: "Q4", topic: "Topic 4", averagePercent: 12, weak: true }]
    const draw = (layout: string, props: Record<string, unknown>) =>
      renderToStaticMarkup(createElement(LostMarks, { items, layout, onAssign: () => {}, ...props } as never))
    const onSeeAnswers = () => {}
    expect(draw("cards", { onSeeAnswers })).toContain("See answers")
    expect(draw("rows", { onSeeAnswers })).toContain("aria-pressed")
    const cards = draw("cards", {})
    expect(cards).not.toContain("See answers")
    expect(cards).toContain("Assign practice")
    const rows = draw("rows", {})
    expect(rows).not.toContain("aria-pressed")
    expect(rows).not.toContain("<button")
    expect(rows).toContain("Topic 4")
  })
  it("QuestionBars are buttons only with a handler", () => {
    const bars = [{ questionId: "4", label: "Q4", topic: "Topic 4", averagePercent: 12, weak: true }]
    expect(renderToStaticMarkup(createElement(QuestionBars, { bars, onSelect: () => {} }))).toContain("<button")
    const plain = renderToStaticMarkup(createElement(QuestionBars, { bars }))
    expect(plain).not.toContain("<button")
    expect(plain).toContain("Topic 4")
  })
})

describe("wiring that markup cannot show", () => {
  it("hands every StudentRows the exam it is built from, so the focus handoff watches the right query", () => {
    const summary = source("ExamSummary.tsx")
    const uses = summary.match(/<StudentRows\b[^>]*>/g) ?? []
    expect(uses.length).toBeGreaterThanOrEqual(3)
    for (const use of uses) expect(use).toMatch(/examKey=\{exam\.examKey\}/)
  })
  it("reports a failed download with the toast the app exports, not a hand-rolled one", () => {
    const header = source("components/ExamHeader.tsx")
    expect(header).toMatch(/variant:\s*"error"/)
    expect(header).not.toMatch(/toast\.show\(/)
  })
  it("gates the screen through QueryState and keeps cached data on a failed refresh", () => {
    const screen = source("ExamScreen.tsx")
    expect(screen).toMatch(/<QueryState\b/)
    expect(screen).toMatch(/query\.status === "error" && query\.data !== undefined/)
    expect(screen).toMatch(/<RefreshNotice\b/)
  })
})
