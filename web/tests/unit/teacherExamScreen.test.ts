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
const nav = vi.hoisted(() => ({ navigate: vi.fn(), setParams: vi.fn(), search: "" }))
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => nav.navigate,
  useSearchParams: () => [new URLSearchParams(nav.search), nav.setParams],
}))
const answersState = vi.hoisted(() => ({ query: {} as unknown }))
vi.mock("@/lib/hooks/useClassExams", () => ({ useClassExam: () => state.exam, useExamQuestionAnswers: () => answersState.query }))
/** The props ExamScreen hands each pane, recorded by a wrapper that still renders the real component. */
const seen = vi.hoisted(() => ({
  header: [] as Array<Record<string, unknown>>,
  summary: [] as Array<Record<string, unknown>>,
  heatmap: [] as Array<Record<string, unknown>>,
  answers: [] as Array<Record<string, unknown>>,
}))
const recording = vi.hoisted(
  () =>
    <M extends Record<string, unknown>>(actual: M, name: keyof M & string, into: Array<Record<string, unknown>>) => ({
      ...actual,
      [name]: (props: Record<string, unknown>) => {
        into.push(props)
        return (actual[name] as (p: unknown) => unknown)(props)
      },
    }),
)
vi.mock("@/portals/teacher/papers/components/ExamHeader", async (io) => recording(await io<typeof import("@/portals/teacher/papers/components/ExamHeader")>(), "ExamHeader", seen.header))
vi.mock("@/portals/teacher/papers/ExamSummary", async (io) => recording(await io<typeof import("@/portals/teacher/papers/ExamSummary")>(), "ExamSummary", seen.summary))
vi.mock("@/portals/teacher/papers/ExamHeatmap", async (io) => recording(await io<typeof import("@/portals/teacher/papers/ExamHeatmap")>(), "ExamHeatmap", seen.heatmap))
vi.mock("@/portals/teacher/papers/QuestionAnswers", async (io) => recording(await io<typeof import("@/portals/teacher/papers/QuestionAnswers")>(), "QuestionAnswers", seen.answers))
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

const answers = () => ({
  examKey: "k1",
  questionId: "2",
  topic: "Topic 2",
  maximumMarks: 4,
  averagePercent: 31,
  answers: [1, 2, 3].map((i) => ({
    studentId: `s${i}`,
    displayName: `Student Number${i}`,
    attemptId: `a${i}`,
    questionResultId: `r${i}`,
    awarded: i,
    maximum: 4,
    studentAnswer: `Answer ${i}`,
    reviewItemId: null,
  })),
})
const success = (data: unknown) => ({ status: "success", data, error: null, refetch: vi.fn(), isFetching: false })
const refreshError = (data: unknown, isFetching = false) => ({ status: "error", data, error: new Error("failed"), refetch: vi.fn(), isFetching })

function render(search = "") {
  nav.search = search.replace(/^\?/, "")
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
  nav.setParams.mockClear()
  nav.search = ""
  for (const list of Object.values(seen)) list.length = 0
  state.exam = success(exam())
  answersState.query = success(answers())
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
 * Task 11 wired the rest of the screen: `view` picks Summary or Heatmap, `q` opens one question's answers and
 * `a` one answer (heatmap cell taps set both). Every value is read from the URL and checked against the loaded
 * exam, so a bad one falls back to the summary instead of a blank or a broken pane. The handlers each control
 * carries are read from the props ExamScreen handed its children, since there is no DOM to click.
 */
describe("view, question and answer in the URL (Task 11)", () => {
  const last = <T,>(list: T[]): T => list[list.length - 1]
  const setCalls = () => nav.setParams.mock.calls as Array<[URLSearchParams, { replace: boolean }]>
  const lastSet = () => {
    const [next, options] = last(setCalls())
    return { url: next.toString(), replace: options.replace }
  }
  type Switch = { view: string; onView: (v: string) => void }
  const viewSwitch = () => last(seen.header).viewSwitch as Switch
  const summary = () => last(seen.summary) as { selectedQuestion: string | null; onSelectQuestion: (id: string) => void }
  const heatmap = () =>
    last(seen.heatmap) as {
      selected: { attemptId: string; questionId: string } | null
      onSelectCell: (a: string, q: string) => void
      onSelectQuestion: (q: string) => void
      onClose: () => void
    }
  const answersPane = () =>
    last(seen.answers) as {
      questionId: string
      attemptId: string | null
      backLabel: string
      onSelectAnswer: (id: string) => void
      onClose: () => void
    }

  it("draws the Summary and Heatmap switch, See answers and the question rows on a full exam", () => {
    const html = render()
    expect(html).toContain('aria-label="Exam view"')
    expect(html).toMatch(/<button[^>]*>Heatmap/)
    expect(html).toContain("See answers")
    expect(html).toContain("aria-pressed")
    expect(viewSwitch().view).toBe("summary")
    expect(summary().selectedQuestion).toBeNull()
    expect(typeof summary().onSelectQuestion).toBe("function")
    expect(seen.heatmap).toHaveLength(0)
    expect(seen.answers).toHaveLength(0)
  })
  it("draws the heatmap, and says so in the switch, for ?view=heatmap", () => {
    const html = render("?view=heatmap")
    expect(viewSwitch().view).toBe("heatmap")
    expect(seen.heatmap).toHaveLength(1)
    expect(heatmap().selected).toBeNull()
    expect(html).toContain("Every answer")
    expect(html).toContain('aria-label="Every answer, scrollable both ways"')
  })
  it("keeps the summary for the phone, where there is no heatmap switch, when the URL asks for the heatmap", () => {
    const html = render("?view=heatmap")
    expect(html).toContain('<div data-pane="heatmap" class="max-md:hidden">')
    expect(html).toContain('<div data-pane="phone" class="md:hidden">')
    expect(html.indexOf('data-pane="phone"')).toBeGreaterThan(html.indexOf("Every answer"))
    expect(html.slice(html.indexOf('data-pane="phone"'))).toContain("Where the class lost marks")
    expect(seen.summary).toHaveLength(1)
  })
  it("falls back to the summary for a bad view, an unknown question or answer, or a heatmap the exam cannot show", () => {
    for (const search of ["?view=bogus", "?view=", "?q=99", "?q=", "?a=a1", "?view=heatmap&q=99&a=a1"]) {
      seen.header.length = seen.summary.length = seen.heatmap.length = seen.answers.length = 0
      const html = render(search)
      expect(seen.answers, search).toHaveLength(0)
      expect(html, search).toContain("Where the class lost marks")
    }
    seen.header.length = seen.summary.length = seen.heatmap.length = seen.answers.length = 0
    state.exam = success(sparse())
    const html = render("?view=heatmap&q=2&a=a1&origin=cell")
    expect(seen.heatmap).toHaveLength(0)
    expect(seen.answers).toHaveLength(0)
    expect(html).toContain("Marked so far")
    expect(viewSwitch().view).toBe("summary")
  })
  it("opens one question's answers for ?q=, naming the summary as the way back", () => {
    render("?q=2")
    expect(seen.answers).toHaveLength(1)
    expect(answersPane().questionId).toBe("2")
    expect(answersPane().attemptId).toBeNull()
    expect(answersPane().backLabel).toBe("Summary")
    expect(seen.summary).toHaveLength(0)
  })
  it("names the heatmap as the way back when the answers were opened from it", () => {
    render("?view=heatmap&q=2")
    expect(answersPane().backLabel).toBe("Heatmap")
    expect(seen.heatmap).toHaveLength(0)
  })
  it("keeps the heatmap beside the answer for a cell, and the answer alone on the phone", () => {
    const html = render("?view=heatmap&q=2&a=a1&origin=cell")
    expect(heatmap().selected).toEqual({ attemptId: "a1", questionId: "2" })
    expect(answersPane().attemptId).toBe("a1")
    expect(html).toContain('<div data-pane="heatmap" class="max-md:hidden">')
    expect(html).toContain('<div data-pane="phone" class="md:hidden">')
    expect(seen.summary).toHaveLength(0)
  })
  it("never has two page headings, whichever pane is showing", () => {
    for (const search of ["", "?view=heatmap", "?q=2", "?view=heatmap&q=2&a=a1&origin=cell"]) expect(h1s(render(search)), search).toHaveLength(1)
  })
  it("says nothing exclamatory in any pane", () => {
    for (const search of ["?view=heatmap", "?q=2", "?view=heatmap&q=2&a=a1&origin=cell"]) expect(visibleText(render(search)), search).not.toContain("!")
  })

  it("the switch sets the view and clears the open question and answer", () => {
    render("?q=2&a=a1")
    viewSwitch().onView("heatmap")
    expect(lastSet()).toEqual({ url: "view=heatmap", replace: false })
    seen.header.length = 0
    render("?view=heatmap")
    viewSwitch().onView("summary")
    expect(lastSet()).toEqual({ url: "", replace: false })
  })
  it("opening a question from the summary writes q and no answer, as a new history entry", () => {
    render()
    summary().onSelectQuestion("4")
    expect(lastSet()).toEqual({ url: "q=4", replace: false })
  })
  it("a heatmap cell writes both the answer and the question and keeps the view", () => {
    render("?view=heatmap")
    heatmap().onSelectCell("a2", "3")
    expect(lastSet()).toEqual({ url: "view=heatmap&a=a2&q=3&origin=cell", replace: false })
  })
  it("a heatmap column header opens the whole question, dropping any chosen answer", () => {
    render("?view=heatmap&q=2&a=a1&origin=cell")
    heatmap().onSelectQuestion("3")
    expect(lastSet()).toEqual({ url: "view=heatmap&q=3", replace: false })
  })
  it("stepping to another cell or answer replaces the history entry, so Back leaves the answers", () => {
    render("?view=heatmap&q=2&a=a1&origin=cell")
    heatmap().onSelectCell("a4", "2")
    expect(lastSet().replace).toBe(true)
    seen.answers.length = 0
    render("?q=2&a=a1")
    answersPane().onSelectAnswer("a2")
    expect(lastSet()).toEqual({ url: "q=2&a=a2", replace: true })
  })
  it("opens a list answer as a new history entry and retains the list on the heatmap view", () => {
    render("?view=heatmap&q=2")
    answersPane().onSelectAnswer("a1")
    expect(lastSet()).toEqual({ url: "view=heatmap&q=2&a=a1", replace: false })
    seen.answers.length = seen.heatmap.length = 0
    render("?view=heatmap&q=2&a=a1")
    expect(answersPane().attemptId).toBe("a1")
    expect(seen.heatmap).toHaveLength(0)
    answersPane().onSelectAnswer("")
    expect(lastSet()).toEqual({ url: "view=heatmap&q=2", replace: false })
  })
  it("the phone's Answers button clears only the answer", () => {
    render("?q=2&a=a1")
    answersPane().onSelectAnswer("")
    expect(lastSet()).toEqual({ url: "q=2", replace: false })
  })
  it("closing the answers writes neither q nor a and keeps the view", () => {
    render("?view=heatmap&q=2&a=a1&origin=cell")
    heatmap().onClose()
    expect(lastSet()).toEqual({ url: "view=heatmap", replace: false })
    seen.answers.length = 0
    render("?q=2&a=a1")
    answersPane().onClose()
    expect(lastSet()).toEqual({ url: "", replace: false })
  })
  it("keeps the loaded exam, the heatmap included, under a notice when a refresh fails", () => {
    state.exam = refreshError(exam())
    const html = render("?view=heatmap")
    expect(html).toContain(NOTICE_TEXT)
    expect(html).toContain("Every answer")
    expect(h1s(html)).toHaveLength(1)
    expect(notices.calls).toHaveLength(1)
  })
  it("renders no heatmap while the exam loads or fails to load", () => {
    state.exam = { status: "pending", data: undefined, error: null, refetch: vi.fn(), fetchStatus: "fetching" }
    render("?view=heatmap&q=2&a=a1&origin=cell")
    state.exam = { status: "error", data: undefined, error: new Error("failed"), refetch: vi.fn() }
    render("?view=heatmap&q=2&a=a1&origin=cell")
    expect(seen.heatmap).toHaveLength(0)
    expect(seen.answers).toHaveLength(0)
    expect(nav.setParams).not.toHaveBeenCalled()
  })

  const header = (e: unknown, extra: Record<string, unknown> = {}) =>
    renderToStaticMarkup(createElement(MemoryRouter, null, createElement(ExamHeader, { exam: e as ClassExam, ...extra })))
  const switchProps = { view: "summary" as const, onView: vi.fn() }

  it("ExamHeader says 1 paper, not 1 papers", () => {
    const html = header(exam({ paperCount: 1 }))
    expect(html).toContain("1 paper")
    expect(html).not.toContain("1 papers")
    expect(header(exam({ paperCount: 2 }))).toContain("2 papers")
  })
  it("ExamHeader's phone Download marks button has a visible keyboard outline", () => {
    expect(header(exam())).toMatch(/aria-label="Download marks"[^>]*focus-visible:outline-2/)
  })
  it("ExamHeader draws the Summary and Heatmap switch once it is given one", () => {
    const html = header(exam(), { viewSwitch: switchProps })
    expect(html).toContain('aria-label="Exam view"')
    expect(html).toMatch(/<button[^>]*>Summary/)
    expect(html).toMatch(/<button[^>]*>Heatmap/)
    expect(html).not.toMatch(/<button[^>]*\sdisabled=""[^>]*>Heatmap/)
  })
  it("ExamHeader says in visible text why Heatmap is off, and points the button at it", () => {
    const html = header(sparse(), { viewSwitch: switchProps })
    expect(html).toMatch(/<button[^>]*\sdisabled=""[^>]*>Heatmap/)
    const describedBy = html.match(/<button[^>]*aria-describedby="([^"]+)"[^>]*>Heatmap/)?.[1]
    expect(describedBy).toBeTruthy()
    expect(html).toMatch(new RegExp(`id="${describedBy}"[^>]*>Heatmap shows once 5 papers are marked<`))
    expect(header(exam(), { viewSwitch: switchProps })).not.toContain("papers are marked")
  })
  it("ExamHeader draws no switch without one", () => {
    expect(header(exam())).not.toContain('aria-label="Exam view"')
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
  it("LostMarks and QuestionBars mark their openers so focus can return to them", () => {
    const items = [{ questionId: "4", label: "Q4", topic: "Topic 4", averagePercent: 12, weak: true }]
    const cards = renderToStaticMarkup(createElement(LostMarks, { items, layout: "cards", onAssign: () => {}, onSeeAnswers: () => {} }))
    const rows = renderToStaticMarkup(createElement(LostMarks, { items, layout: "rows", onAssign: () => {}, onSeeAnswers: () => {} }))
    const bars = renderToStaticMarkup(createElement(QuestionBars, { bars: items, onSelect: () => {} }))
    for (const html of [cards, rows, bars]) expect(html).toContain('data-opener="question:4"')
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
    expect(screen).toMatch(/refreshGate\(query\)/)
    expect(screen).toMatch(/<RefreshNotice\b/)
  })
  it("reads the view, question and answer through examLocation, not raw params", () => {
    const screen = source("ExamScreen.tsx")
    expect(screen).toMatch(/useSearchParams\(\)/)
    expect(screen).toMatch(/examLocation\(params, exam\)/)
    expect(screen).not.toMatch(/params\.get\("(view|q|a)"\)\s*(===|\?)/)
  })
  it("hands focus back to what opened the answers once they close", () => {
    const screen = source("ExamScreen.tsx")
    expect(screen).toMatch(/restoreOpenerFocus\(/)
    expect(screen).toMatch(/useEffect\(/)
  })
  it("sends every pane's cached-data failure through refreshGate, not a second hand-rolled check", () => {
    for (const file of ["QuestionAnswers.tsx", "ExamHeatmap.tsx"]) expect(source(file), file).toMatch(/refreshGate\(/)
    expect(source("QuestionAnswers.tsx")).toMatch(/<RefreshNotice\b/)
    expect(source("ExamHeatmap.tsx")).toMatch(/<RefreshNotice\b/)
  })
})
