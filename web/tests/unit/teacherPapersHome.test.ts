import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { PapersHome } from "@/portals/teacher/papers/PapersHome"
import { ClassExams } from "@/portals/teacher/papers/ClassExams"
import { RefreshNotice } from "@/portals/teacher/papers/components/RefreshNotice"

type NoticeProps = { retry: () => unknown; pending: boolean }
const state = vi.hoisted(() => ({ classes: {} as unknown, exams: {} as unknown }))
// Records every RefreshNotice a screen renders (its props and the element it returned) while still
// rendering the real notice, so the screens' own `retry` wiring can be exercised without a DOM.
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
vi.mock("@/lib/hooks/useTeacherApi", () => ({ useTeacherClasses: () => state.classes }))
vi.mock("@/lib/hooks/useClassExams", () => ({ useClassExams: () => state.exams }))
vi.mock("@/portals/teacher/screens/ClassDetail", () => ({ useClassDetailContext: () => ({ classId: "c1" }) }))
vi.mock("react-router-dom", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router-dom")>()
  return { ...actual, Navigate: ({ to }: { to: string }) => createElement("span", { "data-redirect": to }) }
})

const success = (data: unknown) => ({ status: "success", data, error: null, refetch: vi.fn() })
const refreshError = (data: unknown, isFetching = false) => ({ status: "error", data, error: new Error("failed"), refetch: vi.fn(), isFetching })
const render = (element: Parameters<typeof renderToStaticMarkup>[0]) =>
  renderToStaticMarkup(createElement(MemoryRouter, null, element))
const exam = (key: string) => ({ examKey: key, title: "Mathematics Paper 4", code: "0580/42", session: "May/Jun 2025", paperCount: 3, unsharedCount: 0, average: 63, gradeCounts: [], answersToReview: 0, latestRecordedAt: "2025-06-10" })
const classList = (exams: ReturnType<typeof exam>[]) => ({ classId: "c1", className: "10B", studentCount: 28, exams })

const NOTICE_TEXT = "Couldn&#x27;t refresh"
const expectNoNotice = (html: string) => {
  expect(html).not.toContain(NOTICE_TEXT)
  expect(notices.calls).toHaveLength(0)
}
/** Presses the rendered notice's button the way a click would: through the element's own onClick. */
const pressRetry = (element: { props: { children: unknown } }) => {
  const button = (element.props.children as Array<{ props: { onClick?: () => void } }>).find(
    (child) => typeof child.props.onClick === "function",
  )
  expect(button).toBeDefined()
  button?.props.onClick?.()
}

beforeEach(() => {
  notices.calls.length = 0
  state.classes = success({ classes: [] })
  state.exams = success(classList([]))
})

describe("Papers home", () => {
  it("routes a teacher with no classes to first-class setup", () => {
    const html = render(createElement(PapersHome))
    expect(html).toContain('data-redirect="/teacher/first-class"')
    expectNoNotice(html)
  })
  it("routes a teacher with no cached classes and a failed refresh to first-class setup", () => {
    state.classes = refreshError({ classes: [] })
    expect(render(createElement(PapersHome))).toContain('data-redirect="/teacher/first-class"')
  })
  it("routes a single class directly to its papers", () => {
    state.classes = success({ classes: [{ id: "c1" }] })
    const html = render(createElement(PapersHome))
    expect(html).toContain('data-redirect="/teacher/classes/c1/papers"')
    expectNoNotice(html)
  })
  it("says 1 student, not 1 students", () => {
    state.classes = success({ classes: [{ id: "c1", label: "10B", subjectName: "Mathematics", subjectCode: "0580", studentCount: 1, average: 63.4 }, { id: "c2", label: "11A", subjectName: null, subjectCode: null, studentCount: 3, average: null }] })
    const html = render(createElement(PapersHome))
    expect(html).toContain("1 student")
    expect(html).not.toContain("1 students")
  })
  it("shows real class fields and links when several classes exist", () => {
    state.classes = success({ classes: [{ id: "c1", label: "10B", subjectName: "Mathematics", subjectCode: "0580", studentCount: 28, average: 63.4 }, { id: "c2", label: "11A", subjectName: null, subjectCode: null, studentCount: 3, average: null }] })
    const html = render(createElement(PapersHome))
    expect(html).toContain('href="/teacher/classes/c1/papers"')
    expect(html).toContain("Mathematics")
    expect(html).toContain("28 students")
    expect(html).toContain("63")
    expect(html).toContain("No subject")
    expect(html).toContain("11A")
    expectNoNotice(html)
  })
  const cachedClasses = { classes: [{ id: "c1", label: "10B", studentCount: 3 }, { id: "c2", label: "11A", studentCount: 4 }] }
  it("keeps loaded classes and offers retry after a refresh fails", () => {
    state.classes = refreshError(cachedClasses)
    const html = render(createElement(PapersHome))
    expect(html).toContain("10B")
    expect(html).toContain("11A")
    expect(html).toContain(NOTICE_TEXT)
    expect(html).toContain("Try again")
  })
  it("wires the refresh notice's retry to the classes query refetch", () => {
    const query = refreshError(cachedClasses)
    state.classes = query
    render(createElement(PapersHome))
    expect(notices.calls).toHaveLength(1)
    expect(query.refetch).not.toHaveBeenCalled()
    pressRetry(notices.calls[0].element)
    expect(query.refetch).toHaveBeenCalledTimes(1)
  })
  it("renders loading and recoverable error states without a refresh notice", () => {
    state.classes = { status: "pending", data: undefined, error: null, refetch: vi.fn() }
    const pending = render(createElement(PapersHome))
    expect(pending).toContain("aria-busy")
    expect(pending.match(/<h1/g) ?? []).toHaveLength(1)
    expectNoNotice(pending)
    state.classes = { status: "error", data: undefined, error: new Error("failed"), refetch: vi.fn() }
    const failed = render(createElement(PapersHome))
    expect(failed).toContain("Couldn&#x27;t load your classes")
    expect(failed.match(/<h1/g) ?? []).toHaveLength(1)
    expectNoNotice(failed)
  })
})

describe("Class exams", () => {
  it("shows first-run guidance without duplicate heading ids", () => {
    const html = render(createElement(ClassExams))
    expect(html).toContain("first paper")
    expect((html.match(/id="class-first-run"/g) ?? [])).toHaveLength(1)
    expect((html.match(/id="class-first-run-compact"/g) ?? [])).toHaveLength(1)
    expect((html.match(/ id="([^"]+)"/g) ?? []).length).toBe(new Set(html.match(/ id="([^"]+)"/g)).size)
    expectNoNotice(html)
  })
  it("shows a sparse prompt and the approved exam destination", () => {
    state.exams = success(classList([exam("0580-42-mj-2025")]))
    const html = render(createElement(ClassExams))
    expect(html).toContain('href="/teacher/classes/c1/papers/0580-42-mj-2025"')
    expect(html).toContain("Your next paper")
    expect(html).toContain("28 students")
    expectNoNotice(html)
  })
  it("shows multiple exams without the sparse prompt", () => {
    state.exams = success(classList([exam("one"), exam("two")]))
    const html = render(createElement(ClassExams))
    expect(html).toContain("2 exams marked")
    expect(html).not.toContain("Your next paper")
    expectNoNotice(html)
  })
  it.each([[[]], [[exam("one")]], [[exam("one"), exam("two")]]])("keeps cached exam state after refresh fails", (exams) => {
    state.exams = refreshError(classList(exams))
    const html = render(createElement(ClassExams))
    expect(html).toContain(exams.length === 0 ? "first paper" : `${exams.length} exam`)
    if (exams.length === 1) expect(html).toContain("Your next paper")
    expect(html).toContain(NOTICE_TEXT)
    expect(html).toContain("Try again")
  })
  it("shows the pending state while a failed refresh is retried", () => {
    state.exams = refreshError(classList([exam("one"), exam("two")]), true)
    const html = render(createElement(ClassExams))
    expect(html).toContain("2 exams marked")
    expect(html).toContain("Trying again")
    expect(html).toMatch(/<button[^>]*disabled/)
  })
  it("wires the refresh notice's retry to the class exams query refetch", () => {
    const query = refreshError(classList([exam("one"), exam("two")]))
    state.exams = query
    render(createElement(ClassExams))
    expect(notices.calls).toHaveLength(1)
    expect(query.refetch).not.toHaveBeenCalled()
    pressRetry(notices.calls[0].element)
    expect(query.refetch).toHaveBeenCalledTimes(1)
  })
  it("renders loading and recoverable error states without a refresh notice", () => {
    state.exams = { status: "pending", data: undefined, error: null, refetch: vi.fn() }
    const pending = render(createElement(ClassExams))
    expect(pending).toContain("aria-busy")
    expectNoNotice(pending)
    state.exams = { status: "error", data: undefined, error: new Error("failed"), refetch: vi.fn() }
    const failed = render(createElement(ClassExams))
    expect(failed).toContain("Couldn&#x27;t load this class&#x27;s papers")
    expectNoNotice(failed)
  })
})

describe("Refresh notice", () => {
  it("calls retry from its button and disables it while pending", () => {
    const retry = vi.fn()
    pressRetry(RefreshNotice({ retry, pending: false }))
    expect(retry).toHaveBeenCalledTimes(1)
    expect(render(createElement(RefreshNotice, { retry, pending: true }))).toMatch(/<button[^>]*disabled/)
  })
})
