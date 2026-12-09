import { createElement, type ReactElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ClassExam, ExamAnswer, ExamQuestionAnswers } from "@/lib/classExamTypes"
import { ExamHeatmap } from "@/portals/teacher/papers/ExamHeatmap"
import { QuestionAnswers } from "@/portals/teacher/papers/QuestionAnswers"
import { PaperAnswerPanel } from "@/portals/teacher/papers/PaperAnswerPanel"
import { AnswerPreview } from "@/portals/teacher/papers/components/AnswerPreview"
import { Heatmap } from "@/portals/teacher/papers/components/Heatmap"
import { openerKey, restoreOpenerFocus } from "@/portals/teacher/papers/components/answersFocus"
import { refreshGate } from "@/portals/teacher/papers/components/refreshGate"
import { examLocation, patchParams, replacesHistory } from "@/portals/teacher/papers/examLocation"
import { answersUnderHalf } from "@/portals/teacher/papers/papersViewModel"

/*
 * Task 11 · the heatmap and the answers to one question (frames F_X7, X6, M_answer, Q1 behaviour).
 *
 * Node, no DOM (D3.20): components are rendered to static markup with the answers query mocked at the hook,
 * and what markup cannot show (the handlers a control carries, the props a panel receives) is read from the
 * element tree or from the props a wrapper around the child recorded.
 */

type AnswerPreviewProps = Parameters<typeof AnswerPreview>[0]
const preview = vi.hoisted(() => ({ calls: [] as AnswerPreviewProps[] }))
vi.mock("@/portals/teacher/papers/components/AnswerPreview", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/portals/teacher/papers/components/AnswerPreview")>()
  return {
    ...actual,
    AnswerPreview: (props: AnswerPreviewProps) => {
      preview.calls.push(props)
      return actual.AnswerPreview(props)
    },
  }
})
type PanelProps = Parameters<typeof PaperAnswerPanel>[0]
const panel = vi.hoisted(() => ({ calls: [] as PanelProps[], phone: false }))
vi.mock("@/portals/teacher/papers/PaperAnswerPanel", () => ({
  PaperAnswerPanel: (props: PanelProps) => {
    panel.calls.push(props)
    return null
  },
}))
vi.mock("@/portals/teacher/papers/useIsPhone", () => ({ useIsPhone: () => panel.phone }))
const state = vi.hoisted(() => ({ answers: {} as unknown }))
vi.mock("@/lib/hooks/useClassExams", () => ({ useExamQuestionAnswers: () => state.answers }))
const nav = vi.hoisted(() => ({ navigate: vi.fn() }))
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => nav.navigate,
}))

// ── fixtures ─────────────────────────────────────────────────────────────────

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
const cell = (questionId: string, awarded: number | null) => ({ questionId, awarded, maximum: 4, questionResultId: `r-${questionId}` })
const exam = (over: Record<string, unknown> = {}): ClassExam =>
  ({
    classId: "c1",
    className: "10B",
    studentCount: 28,
    examKey: "k1",
    title: "Mathematics Paper 4",
    code: "0580/42",
    session: "May/Jun 2025",
    paperCount: 6,
    unsharedCount: 1,
    average: 63,
    highest: 91,
    lowest: 22,
    gradeCounts: [{ grade: "C", count: 6 }],
    heatmapReady: true,
    heatmapMinPapers: 5,
    answersToReview: 0,
    questions: [question("1", 82), question("2", 31), question("3", 55)],
    students: [1, 2, 3, 4, 5, 6].map((i) => student(i, i === 6 ? { unshared: true } : {})),
    heatmap: [1, 2, 3, 4, 5, 6].map((i) => ({
      studentId: `s${i}`,
      attemptId: `a${i}`,
      // Student 2 left Q2 blank; student 3 has no Q3 result at all.
      cells: [cell("1", 4), cell("2", i === 2 ? null : i % 4), ...(i === 3 ? [] : [cell("3", 2)])],
    })),
    ...over,
  }) as unknown as ClassExam

const ans = (i: number, awarded: number | null, over: Record<string, unknown> = {}): ExamAnswer => ({
  studentId: `s${i}`,
  displayName: `Student Number${i}`,
  attemptId: `a${i}`,
  questionResultId: `r${i}`,
  awarded,
  maximum: 4,
  studentAnswer: `Answer text ${i}`,
  reviewItemId: null,
  ...over,
})
const answers = (over: Partial<ExamQuestionAnswers> = {}): ExamQuestionAnswers => ({
  examKey: "k1",
  questionId: "2",
  topic: "Topic 2",
  maximumMarks: 4,
  averagePercent: 31,
  // lowest first: a3 (blank), a5 (0), a1 (1), a4 (2), a2 (4)
  answers: [ans(1, 1), ans(2, 4), ans(3, null, { studentAnswer: null }), ans(4, 2), ans(5, 0)],
  ...over,
})
const success = (data: unknown) => ({ status: "success" as const, data, error: null, refetch: vi.fn(), isFetching: false })
const refreshError = (data: unknown) => ({ status: "error" as const, data, error: new Error("failed"), refetch: vi.fn(), isFetching: false })

// ── element-tree helpers (for handlers markup cannot show) ───────────────────

type El = { type: unknown; props: Record<string, unknown> }
const isEl = (n: unknown): n is El => typeof n === "object" && n !== null && "props" in n
function walk(n: unknown, out: El[] = []): El[] {
  if (Array.isArray(n)) for (const c of n) walk(c, out)
  else if (isEl(n)) {
    out.push(n)
    walk(n.props.children, out)
  }
  return out
}
const byLabel = (root: unknown, label: string) => walk(root).find((e) => e.props["aria-label"] === label)
const press = (el: El | undefined) => {
  const onClick = el?.props.onClick as (() => void) | undefined
  expect(onClick).toBeDefined()
  onClick?.()
}
const visibleText = (html: string) => html.replace(/<!--[\s\S]*?-->/g, "").replace(/<[^>]*>/g, " ")
const inRouter = (node: ReactElement) => createElement(MemoryRouter, null, node)

beforeEach(() => {
  preview.calls.length = 0
  panel.calls.length = 0
  panel.phone = false
  nav.navigate.mockClear()
  state.answers = success(answers())
})

// ── examLocation: what the URL says, validated against the exam ──────────────

describe("examLocation", () => {
  const at = (search: string, e: ClassExam = exam()) => examLocation(new URLSearchParams(search), e)

  it("is the summary with nothing open by default", () => {
    expect(at("")).toEqual({ view: "summary", questionId: null, attemptId: null, pane: "summary" })
  })
  it("reads the heatmap view when the exam has enough papers", () => {
    expect(at("view=heatmap")).toMatchObject({ view: "heatmap", pane: "heatmap" })
  })
  it("falls back to the summary for an unknown view, or a heatmap the exam is not ready for", () => {
    expect(at("view=bogus").view).toBe("summary")
    expect(at("view=").view).toBe("summary")
    expect(at("view=heatmap", exam({ heatmapReady: false })).view).toBe("summary")
  })
  it("opens a question only when the exam has it", () => {
    expect(at("q=2")).toMatchObject({ questionId: "2", pane: "answers" })
    expect(at("q=99")).toMatchObject({ questionId: null, pane: "summary" })
    expect(at("q=")).toMatchObject({ questionId: null, pane: "summary" })
  })
  it("ignores q on an exam with too few papers for a class picture", () => {
    expect(at("q=2", exam({ heatmapReady: false }))).toMatchObject({ questionId: null, pane: "summary" })
  })
  it("keeps an answer only with a question open, for a shared student of this exam", () => {
    expect(at("q=2&a=a1")).toMatchObject({ questionId: "2", attemptId: "a1", pane: "answers" })
    expect(at("a=a1").attemptId).toBeNull()
    expect(at("q=2&a=nobody").attemptId).toBeNull()
    expect(at("q=2&a=a6").attemptId).toBeNull() // a6 is unshared: its paper never opens
  })
  it("shows the heatmap with the answer beside it when a cell is open in the heatmap view", () => {
    expect(at("view=heatmap&q=2&a=a1&origin=cell").pane).toBe("heatmap-answer")
    expect(at("view=heatmap&q=2&a=a1").pane).toBe("answers")
    expect(at("view=heatmap&q=2").pane).toBe("answers")
    expect(at("view=heatmap&a=a1").pane).toBe("heatmap")
    expect(at("q=2&a=a1&view=heatmap", exam({ heatmapReady: false })).pane).toBe("summary")
  })
})

describe("patchParams and replacesHistory", () => {
  it("sets and removes keys on a copy and keeps the rest", () => {
    const cur = new URLSearchParams("view=heatmap&q=2&a=a1&x=1")
    const next = patchParams(cur, { a: null, q: "3" })
    expect(next.toString()).toBe("view=heatmap&q=3&x=1")
    expect(cur.toString()).toBe("view=heatmap&q=2&a=a1&x=1")
  })
  it("replaces the history entry only when the answers stay open (stepping), not on open or close", () => {
    const open = examLocation(new URLSearchParams("q=2"), exam())
    const closed = examLocation(new URLSearchParams(""), exam())
    expect(replacesHistory(open, { a: "a2" })).toBe(false)
    const answer = examLocation(new URLSearchParams("q=2&a=a1"), exam())
    expect(replacesHistory(answer, { a: "a2" })).toBe(true)
    expect(replacesHistory(answer, { a: null })).toBe(false)
    expect(replacesHistory(open, { q: "3", a: "a2" })).toBe(false)
    expect(replacesHistory(answer, { q: "3", a: "a2" })).toBe(true)
    expect(replacesHistory(open, { q: null, a: null })).toBe(false)
    expect(replacesHistory(closed, { q: "2", a: null })).toBe(false)
    expect(replacesHistory(closed, { view: "heatmap", q: null, a: null })).toBe(false)
  })
})

// ── focus hand-back ──────────────────────────────────────────────────────────

describe("restoring focus to what opened the answers", () => {
  const node = (key: string, visible: boolean) => ({
    getAttribute: (name: string) => (name === "data-opener" ? key : null),
    getClientRects: () => (visible ? [{}] : []),
    focus: vi.fn(),
  })
  const root = (...els: ReturnType<typeof node>[]) => ({ querySelectorAll: () => els })

  it("keys each kind of opener distinctly", () => {
    expect(openerKey({ kind: "question", questionId: "2" })).toBe("question:2")
    expect(openerKey({ kind: "cell", attemptId: "a1", questionId: "2" })).toBe("cell:a1:2")
    expect(openerKey({ kind: "answer", attemptId: "a1" })).toBe("answer:a1")
  })
  it("focuses the visible control that opened it, skipping a hidden twin", () => {
    const hidden = node("question:2", false)
    const shown = node("question:2", true)
    const other = node("question:3", true)
    expect(restoreOpenerFocus(root(hidden, other, shown), { kind: "question", questionId: "2" })).toBe(true)
    expect(shown.focus).toHaveBeenCalledOnce()
    expect(hidden.focus).not.toHaveBeenCalled()
    expect(other.focus).not.toHaveBeenCalled()
  })
  it("does nothing, and says so, when nothing matches or there is nothing to restore", () => {
    const only = node("question:3", true)
    expect(restoreOpenerFocus(root(only), { kind: "question", questionId: "2" })).toBe(false)
    expect(restoreOpenerFocus(null, { kind: "question", questionId: "2" })).toBe(false)
    expect(restoreOpenerFocus(root(only), null)).toBe(false)
    expect(only.focus).not.toHaveBeenCalled()
  })
})

describe("refreshGate", () => {
  it("passes a healthy or first-load query through untouched", () => {
    const ok = success(1)
    expect(refreshGate(ok)).toEqual({ refreshFailed: false, displayQuery: ok })
    const firstFail = { status: "error" as const, data: undefined, error: new Error("x"), refetch: vi.fn() }
    expect(refreshGate(firstFail)).toEqual({ refreshFailed: false, displayQuery: firstFail })
  })
  it("keeps cached data on screen when a refresh fails, and says it failed", () => {
    const gate = refreshGate(refreshError({ cached: true }))
    expect(gate.refreshFailed).toBe(true)
    expect(gate.displayQuery.status).toBe("success")
    expect(gate.displayQuery.data).toEqual({ cached: true })
  })
})

describe("answersUnderHalf", () => {
  it("counts blank and under-half answers against each answer's own maximum", () => {
    const list = [ans(1, 1), ans(2, 2), ans(3, null), ans(4, 0), ans(5, 4), ans(6, 1, { maximum: 2 })]
    expect(answersUnderHalf(list)).toBe(3) // 1/4, blank, 0/4; 2/4, 4/4 and 1/2 are half or more
  })
  it("is zero for nobody", () => {
    expect(answersUnderHalf([])).toBe(0)
  })
})

// ── Heatmap ──────────────────────────────────────────────────────────────────

describe("Heatmap", () => {
  const props = (over: Record<string, unknown> = {}) => ({
    exam: exam(),
    selected: null,
    onSelectCell: vi.fn(),
    onSelectQuestion: vi.fn(),
    ...over,
  })
  const render = (p = props()) => renderToStaticMarkup(createElement(Heatmap, p as never))

  it("is a keyboard-reachable region with a caption, a column per question and a row per student", () => {
    const html = render()
    expect(html).toMatch(/role="region"[^>]*aria-label="Every answer, scrollable both ways"|aria-label="Every answer, scrollable both ways"[^>]*role="region"/)
    expect(html).toMatch(/tabindex="0"/)
    expect(html).toContain("<caption")
    for (const q of ["Q1", "Q2", "Q3"]) expect(html).toContain(`>${q}<`)
    expect(html).toContain(">82%<")
    expect(html).toContain(">31%<")
    expect((html.match(/<tbody>[\s\S]*<\/tbody>/)?.[0].match(/<tr\b/g) ?? []).length).toBe(6)
  })
  it("keeps the column of a question no paper counts, with no average", () => {
    const optional = { ...question("4", 0), notCounted: true }
    const html = render(props({ exam: exam({ questions: [question("1", 82), question("2", 31), question("3", 55), optional] }) }))
    expect(html).toContain(">Q4<")
    expect(html).toContain("Q4, not counted. Show every answer")
    expect(html).not.toContain("Q4, class average")
  })
  it("uses one answer-cell tab stop and moves with arrow keys in both directions", () => {
    const tree = Heatmap(props() as never)
    const gridButtons = walk(tree).filter((el) => typeof el.props["data-grid-cell"] === "string")
    const isHeader = (el: { props: Record<string, unknown> }) => String(el.props["data-grid-cell"]).startsWith("-1:")
    const cells = gridButtons.filter((el) => !isHeader(el))
    const headers = gridButtons.filter(isHeader)
    expect(headers).toHaveLength(3)
    expect(gridButtons.filter((el) => el.props.tabIndex === 0)).toHaveLength(1)
    expect(cells.filter((el) => el.props.tabIndex === 0)).toHaveLength(1)
    expect(headers.every((el) => el.props.tabIndex === -1)).toBe(true)
    expect(walk(tree).some((el) => el.props.role === "grid")).toBe(true)
    const focus = vi.fn()
    const preventDefault = vi.fn()
    const table = { querySelector: vi.fn(() => ({ focus })) }
    const currentTarget = { closest: () => table }
    const keyDown = cells[1].props.onKeyDown as (event: unknown) => void
    try {
      vi.stubGlobal("getComputedStyle", () => ({ direction: "ltr" }))
      keyDown({ key: "ArrowRight", currentTarget, preventDefault })
      expect(table.querySelector).toHaveBeenLastCalledWith('[data-grid-cell="0:2"]')
      vi.stubGlobal("getComputedStyle", () => ({ direction: "rtl" }))
      keyDown({ key: "ArrowRight", currentTarget, preventDefault })
      expect(table.querySelector).toHaveBeenLastCalledWith('[data-grid-cell="0:0"]')
      keyDown({ key: "ArrowDown", currentTarget, preventDefault })
      expect(table.querySelector).toHaveBeenLastCalledWith('[data-grid-cell="1:1"]')
      keyDown({ key: "ArrowUp", currentTarget, preventDefault })
      expect(table.querySelector).toHaveBeenLastCalledWith('[data-grid-cell="-1:1"]')
      ;(headers[1].props.onKeyDown as (event: unknown) => void)({ key: "ArrowDown", currentTarget, preventDefault })
      expect(table.querySelector).toHaveBeenLastCalledWith('[data-grid-cell="0:1"]')
      expect(focus).toHaveBeenCalledTimes(5)
      expect(preventDefault).toHaveBeenCalledTimes(5)
    } finally { vi.unstubAllGlobals() }
  })
  describe("keyboard grid", () => {
    afterEach(() => { vi.unstubAllGlobals() })
    const buttonAt = (tree: unknown, key: string) => {
      const found = walk(tree).find((el) => el.props["data-grid-cell"] === key)
      if (!found) throw new Error(`no grid cell ${key}`)
      return found
    }
    /** Press an arrow on one cell; returns the cell key it moved focus to, or null when it stayed put. */
    const arrow = (tree: unknown, from: string, key: string): string | null => {
      const focus = vi.fn()
      const querySelector = vi.fn(() => ({ focus }))
      vi.stubGlobal("getComputedStyle", () => ({ direction: "ltr" }))
      const preventDefault = vi.fn()
      ;(buttonAt(tree, from).props.onKeyDown as (event: unknown) => void)({ key, currentTarget: { closest: () => ({ querySelector }) }, preventDefault })
      expect(preventDefault).toHaveBeenCalledOnce()
      if (!querySelector.mock.calls.length) {
        expect(focus).not.toHaveBeenCalled()
        return null
      }
      expect(focus).toHaveBeenCalledOnce()
      return String((querySelector.mock.calls[0] as unknown[])[0]).match(/"(.*)"/)?.[1] ?? null
    }

    it("skips a no-answer cell and stops before an unshared row going down and up", () => {
      const tree = Heatmap(props() as never)
      // Student 3 (row 2) has no Q3 result: ArrowDown from row 1 jumps to row 3, ArrowUp comes back over it.
      expect(arrow(tree, "1:2", "ArrowDown")).toBe("3:2")
      expect(arrow(tree, "3:2", "ArrowUp")).toBe("1:2")
      // Student 6 (row 5) is unshared: nothing below row 4 is reachable, in any column.
      for (const col of [0, 1, 2]) expect(arrow(tree, `4:${col}`, "ArrowDown")).toBeNull()
      // ...while the same step into a shared row still lands.
      expect(arrow(tree, "3:0", "ArrowDown")).toBe("4:0")
    })
    it("skips a no-answer cell along a row and stops at the last answer", () => {
      const gap = exam({ heatmap: [1, 2, 3, 4, 5, 6].map((i) => ({ studentId: `s${i}`, attemptId: `a${i}`, cells: [cell("1", 4), ...(i === 1 ? [] : [cell("2", 3)]), cell("3", 2)] })) })
      const tree = Heatmap(props({ exam: gap }) as never)
      expect(arrow(tree, "0:0", "ArrowRight")).toBe("0:2")
      expect(arrow(tree, "0:2", "ArrowLeft")).toBe("0:0")
      expect(arrow(tree, "0:2", "ArrowRight")).toBeNull()
      expect(arrow(tree, "0:0", "ArrowLeft")).toBeNull()
      expect(arrow(tree, "1:0", "ArrowRight")).toBe("1:1")
    })
    it("never moves focus onto a disabled or unshared cell", () => {
      const tree = Heatmap(props() as never)
      const disabled = new Set(walk(tree).filter((el) => el.props.disabled === true).map((el) => String(el.props["data-grid-cell"])))
      expect(disabled).toEqual(new Set(["2:2", "5:0", "5:1", "5:2"]))
      for (const from of walk(tree).map((el) => String(el.props["data-grid-cell"])).filter((k) => k !== "undefined" && !disabled.has(k)))
        for (const key of ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]) expect(disabled.has(String(arrow(tree, from, key)))).toBe(false)
    })
    it("roves the tab stop: focusing a cell makes it the only tabIndex 0", () => {
      const tree = Heatmap(props() as never)
      const buttons: Record<string, unknown>[] = [{ tabIndex: 0 }, { tabIndex: -1 }, { tabIndex: -1 }]
      const table = { querySelectorAll: vi.fn(() => buttons) }
      for (const b of buttons) b.closest = () => table
      const focusOn = (grid: string, target: Record<string, unknown>) => (buttonAt(tree, grid).props.onFocus as (event: unknown) => void)({ currentTarget: target })
      focusOn("1:1", buttons[2])
      expect(table.querySelectorAll).toHaveBeenCalledWith("[data-grid-cell]")
      expect(buttons.map((b) => b.tabIndex)).toEqual([-1, -1, 0])
      // A column header joins the same roving set.
      focusOn("-1:0", buttons[0])
      expect(buttons.map((b) => b.tabIndex)).toEqual([0, -1, -1])
    })
  })
  it("labels every cell with the student, the question and the exact mark", () => {
    const html = render()
    expect(html).toContain('aria-label="Student Number1, Q1: 4/4"')
    expect(html).toContain('title="Student Number1 Q1: 4/4"')
    expect(html).toContain('aria-label="Student Number2, Q2: blank"')
    expect(html).toContain('aria-label="Student Number3, Q3: no answer"')
  })
  it("disables a cell with no answer and every cell of an unshared paper", () => {
    const html = render()
    expect(html).toMatch(/<button[^>]*aria-label="Student Number3, Q3: no answer"[^>]*disabled=""/)
    expect(html).toMatch(/<button[^>]*aria-label="Student Number6, Q1: 4\/4"[^>]*disabled=""/)
    expect(html).not.toMatch(/<button[^>]*aria-label="Student Number1, Q1: 4\/4"[^>]*disabled=""/)
  })
  it("marks an unshared student with the Unshared chip and muted ink, never a fade on text", () => {
    const html = render()
    const row = html.match(/<tr[^>]*>(?:(?!<\/tr>)[\s\S])*Student Number6[\s\S]*?<\/tr>/)?.[0] ?? ""
    expect(row).toContain("Unshared")
    expect(row).toContain("text-on-surface-variant")
    const nameCell = row.match(/<th[^>]*scope="row"[\s\S]*?<\/th>/)?.[0] ?? ""
    expect(nameCell).not.toMatch(/opacity/)
  })
  it("tints the headers of weak questions and shows the class average under each", () => {
    const html = render()
    const q2 = html.match(/<th[^>]*>(?:(?!<\/th>)[\s\S])*>Q2<[\s\S]*?<\/th>/)?.[0] ?? ""
    expect(q2).toContain("bg-error-container")
    const q1 = html.match(/<th[^>]*>(?:(?!<\/th>)[\s\S])*>Q1<[\s\S]*?<\/th>/)?.[0] ?? ""
    expect(q1).not.toContain("bg-error-container")
  })
  it("draws blank answers as a dashed outline, not as a colour", () => {
    const html = render()
    const blank = html.match(/<button[^>]*aria-label="Student Number2, Q2: blank"[^>]*>/)?.[0] ?? ""
    expect(blank).toContain("border-dashed")
    expect(blank).toContain("border-on-surface-variant")
    expect(blank).not.toMatch(/style="[^"]*background/)
    const filled = html.match(/<button[^>]*aria-label="Student Number1, Q1: 4\/4"[^>]*>/)?.[0] ?? ""
    expect(filled).toMatch(/style="[^"]*background/)
  })
  it("sets aria-pressed on the selected cell and rings the selected question", () => {
    const html = render(props({ selected: { attemptId: "a1", questionId: "1" }, selectedQuestion: "2" }))
    expect(html).toMatch(/<button[^>]*aria-label="Student Number1, Q1: 4\/4"[^>]*aria-pressed="true"/)
    expect(html).toMatch(/<button[^>]*aria-label="Student Number1, Q2: 1\/4"[^>]*aria-pressed="false"/)
    const q2 = html.match(/<th[^>]*>(?:(?!<\/th>)[\s\S])*>Q2<[\s\S]*?<\/th>/)?.[0] ?? ""
    expect(q2).toContain("--color-primary")
  })
  it("leaves a gap after every fifth student", () => {
    const html = render()
    const rows = html.match(/<tbody>[\s\S]*<\/tbody>/)?.[0].split("<tr").slice(1) ?? []
    expect(rows[4]).toContain("pb-2.5")
    expect(rows[3]).not.toContain("pb-2.5")
  })
  it("carries the student's total and grade, pinned right", () => {
    const html = render()
    expect(html).toContain(">41<")
    expect(html).toContain('aria-label="Grade C"')
    expect(html).toContain(">/80<")
    expect(html).toContain("Total out of 80")
  })
  it("tells the handlers which cell or question was pressed", () => {
    const p = props()
    const tree = Heatmap(p as never)
    press(byLabel(tree, "Student Number1, Q2: 1/4"))
    expect(p.onSelectCell).toHaveBeenCalledExactlyOnceWith("a1", "2")
    press(byLabel(tree, "Q3, class average 55%. Show every answer"))
    expect(p.onSelectQuestion).toHaveBeenCalledExactlyOnceWith("3")
  })
  it("marks the controls that open answers, so focus can come back to them", () => {
    const html = render()
    expect(html).toContain('data-opener="cell:a1:2"')
    expect(html).toContain('data-opener="question:2"')
  })
  it("uses no exclamation mark and puts the numbers in mono", () => {
    const html = render()
    expect(visibleText(html)).not.toContain("!")
    expect(html).toMatch(/<table[^>]*font-mono/)
  })
})

// ── AnswerPreview ────────────────────────────────────────────────────────────

describe("AnswerPreview", () => {
  const draw = (answer: ExamAnswer, extra: Record<string, unknown> = {}) =>
    renderToStaticMarkup(createElement(AnswerPreview, { answer, topic: "Density", code: "0580/42", ...extra }))

  it("names the student and gives topic, mark and paper code in mono, then the answer and the mark", () => {
    const html = draw(ans(1, 1))
    expect(html).toContain("Student Number1")
    expect(html).toMatch(/font-mono[^>]*>Density · 1\/4 · 0580\/42</)
    expect(html).toContain("Answer text 1")
    expect(html).toMatch(/font-display[^>]*>1<small[^>]*>\/4</)
  })
  it("says Left blank for a blank answer and No transcript when there is none to show", () => {
    expect(draw(ans(3, null, { studentAnswer: null }))).toContain("Left blank")
    expect(draw(ans(3, null, { studentAnswer: null }))).toMatch(/Density · blank · 0580\/42/)
    expect(draw(ans(4, 2, { studentAnswer: null }))).toContain("No transcript for this answer")
  })
  it("falls back to Question when the topic is unknown", () => {
    expect(draw(ans(1, 1), { topic: null })).toMatch(/Question · 1\/4/)
  })
  it("disables Previous and Next without a handler, and offers Close only with one", () => {
    const none = draw(ans(1, 1))
    expect(none).toMatch(/<button[^>]*aria-label="Previous answer"[^>]*disabled=""/)
    expect(none).toMatch(/<button[^>]*aria-label="Next answer"[^>]*disabled=""/)
    expect(none).not.toContain('aria-label="Close answer"')
    const wired = draw(ans(1, 1), { onPrev: () => {}, onNext: () => {}, onClose: () => {} })
    expect(wired).not.toMatch(/<button[^>]*aria-label="Previous answer"[^>]*disabled=""/)
    expect(wired).toContain('aria-label="Close answer"')
  })
  it("is read-only: nothing here edits the mark", () => {
    const html = draw(ans(1, 1), { onPrev: () => {}, onNext: () => {}, onClose: () => {} })
    expect(html).not.toContain("<input")
    expect(html).not.toContain("<textarea")
    expect(html).not.toContain("Save")
  })
  it("takes keyboard focus on its heading when asked, without joining the tab order", () => {
    const html = draw(ans(1, 1))
    expect(html).toMatch(/<h2[^>]*tabindex="-1"/)
  })
})

// ── QuestionAnswers ──────────────────────────────────────────────────────────

describe("QuestionAnswers", () => {
  const props = (over: Record<string, unknown> = {}) => ({
    exam: exam(),
    questionId: "2",
    attemptId: null,
    backLabel: "Summary",
    onSelectAnswer: vi.fn(),
    onClose: vi.fn(),
    ...over,
  })
  const render = (p = props()) => renderToStaticMarkup(inRouter(createElement(QuestionAnswers, p as never)))
  const h1s = (html: string) => html.match(/<h1\b/g) ?? []

  it("heads the list with the question, its topic and counts, and lists lowest first", () => {
    const html = render()
    expect(html).toContain("Q2")
    expect(html).toContain("Topic 2")
    expect(html).toContain("4 marks · class average 31% · 5 answers")
    const order = ["Student Number3", "Student Number5", "Student Number1", "Student Number4", "Student Number2"].map((n) => html.indexOf(n))
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    expect(html).toContain("Lowest first")
    expect(html).toContain("Highest first")
  })
  it("adds no second page heading: the exam's own heading is the only h1", () => {
    expect(h1s(render())).toHaveLength(0)
    state.answers = { status: "pending", data: undefined, error: null, refetch: vi.fn(), fetchStatus: "fetching" }
    expect(h1s(render())).toHaveLength(0)
  })
  it("counts who scored under half in plain words, and offers practice for them", () => {
    const html = render()
    expect(html).toContain("3 students scored under half.")
    expect(html).toContain("Assign practice")
    expect(html).not.toContain("Most of the class")
  })
  it("says one student, not one students, and omits the line when nobody is under half", () => {
    state.answers = success(answers({ answers: [ans(1, 1), ans(2, 4)] }))
    expect(render()).toContain("1 student scored under half.")
    state.answers = success(answers({ answers: [ans(2, 4), ans(4, 3)] }))
    const html = render()
    expect(html).not.toContain("under half")
    expect(html).not.toContain("Assign practice")
  })
  it("shows blank answers as Blank and a missing transcript as a dash", () => {
    state.answers = success(answers({ answers: [ans(3, null, { studentAnswer: null }), ans(4, 2, { studentAnswer: null })] }))
    const html = render()
    expect(html).toContain(">Blank<")
    expect(html).toContain(">—<")
  })
  it("marks the open answer as pressed and each row as an opener", () => {
    const html = render(props({ attemptId: "a1" }))
    expect(html).toMatch(/<button[^>]*aria-pressed="true"[^>]*data-opener="answer:a1"|<button[^>]*data-opener="answer:a1"[^>]*aria-pressed="true"/)
    expect(html).toMatch(/aria-pressed="false"/)
  })
  it("gives the way out as the first control, named for where it leads", () => {
    const html = render()
    expect(html.indexOf("Summary")).toBeLessThan(html.indexOf("Student Number3"))
    const fromHeatmap = render(props({ backLabel: "Heatmap" }))
    expect(fromHeatmap).toContain(">Heatmap</button>")
    expect(html).toContain(">Summary</button>")
  })
  it("opens the answer panel for the chosen attempt, with Previous and Next walking the list", () => {
    render(props({ attemptId: "a1" }))
    expect(panel.calls).toHaveLength(1)
    const p = panel.calls[0]
    expect(p.answer.title).toBe("Student Number1 · Q2")
    expect(p.answer.topic).toBe("Topic 2")
    expect(p.answer.subtitle).toContain("Topic 2")
    expect(p.answer.subtitle).toContain("0580/42")
    expect([p.pos, p.total]).toEqual([3, 5])
    const onSelectAnswer = vi.fn()
    panel.calls.length = 0
    render(props({ attemptId: "a1", onSelectAnswer }))
    panel.calls[0].onPrev() // lowest first: a3, a5, a1, a4, a2
    expect(onSelectAnswer).toHaveBeenLastCalledWith("a5")
    panel.calls[0].onNext()
    expect(onSelectAnswer).toHaveBeenLastCalledWith("a4")
  })
  it("does nothing on Previous before the first answer or Next after the last", () => {
    const onSelectAnswer = vi.fn()
    render(props({ attemptId: "a3", onSelectAnswer }))
    expect(panel.calls[0].pos).toBe(1)
    panel.calls[0].onPrev()
    expect(onSelectAnswer).not.toHaveBeenCalled()
    panel.calls[0].onNext()
    expect(onSelectAnswer).toHaveBeenCalledExactlyOnceWith("a5")
    panel.calls.length = 0
    onSelectAnswer.mockClear()
    render(props({ attemptId: "a2", onSelectAnswer }))
    expect(panel.calls[0].pos).toBe(panel.calls[0].total)
    panel.calls[0].onNext()
    expect(onSelectAnswer).not.toHaveBeenCalled()
  })
  it("closes the open answer from the phone's Back button, and passes the phone flag to the panel", () => {
    const onSelectAnswer = vi.fn()
    render(props({ attemptId: "a1", onSelectAnswer }))
    expect(panel.calls[0].phone).toBe(false)
    panel.calls[0].onBack?.()
    expect(onSelectAnswer).toHaveBeenCalledExactlyOnceWith("")
    panel.calls.length = 0
    panel.phone = true
    render(props({ attemptId: "a1", onSelectAnswer }))
    expect(panel.calls[0].phone).toBe(true)
  })
  it("shows the list alone when the open answer is not in it", () => {
    render(props({ attemptId: "nobody" }))
    expect(panel.calls).toHaveLength(0)
    expect(preview.calls).toHaveLength(0)
  })
  it("says so when a question has no answers", () => {
    state.answers = success(answers({ answers: [] }))
    const html = render()
    expect(html).toContain("No answers for this question yet.")
    expect(html).not.toContain("under half")
  })
  it("shows a skeleton while loading, and nothing that looks like data", () => {
    state.answers = { status: "pending", data: undefined, error: new Error("x"), refetch: vi.fn(), fetchStatus: "fetching" }
    const html = render()
    expect(html).not.toContain("Student Number")
    expect(html).toContain("animate-")
  })
  it("fails the first load with the reason, a retry and a way back", () => {
    state.answers = { status: "error", data: undefined, error: new Error("x"), refetch: vi.fn() }
    const html = render()
    expect(html).toContain("Couldn’t load these answers")
    expect(html).toContain("Try again")
    expect(html).toContain("Summary")
    expect(html).not.toContain("Couldn't refresh")
  })
  it("keeps the list and offers retry when a refresh fails", () => {
    state.answers = refreshError(answers())
    const html = render()
    expect(html).toContain("Student Number3")
    expect(html).toContain("Couldn&#x27;t refresh")
    expect(html).not.toContain("Couldn’t load these answers")
  })
  it("uses no exclamation mark", () => {
    expect(visibleText(render())).not.toContain("!")
  })
})

// ── ExamHeatmap ──────────────────────────────────────────────────────────────

describe("ExamHeatmap", () => {
  const props = (over: Record<string, unknown> = {}) => ({
    exam: exam(),
    selected: null,
    onSelectCell: vi.fn(),
    onSelectQuestion: vi.fn(),
    onClose: vi.fn(),
    ...over,
  })
  const render = (p = props()) => renderToStaticMarkup(inRouter(createElement(ExamHeatmap, p as never)))

  it("titles the view, explains the colours and draws the heatmap", () => {
    const html = render()
    expect(html).toContain("Every answer")
    expect(html).toContain("tap a question for the whole class")
    for (const word of ["Lost", "Full", "Blank", "Weak question"]) expect(html).toContain(`>${word}<`)
    expect(html).toContain('aria-label="Every answer, scrollable both ways"')
  })
  it("has no answer panel until a cell is chosen", () => {
    expect(render()).not.toContain('aria-label="Answer"')
    expect(preview.calls).toHaveLength(0)
  })
  it("shows the chosen cell's answer beside the heatmap, stepping through the same question", () => {
    state.answers = success(answers({ questionId: "2" }))
    const onSelectCell = vi.fn()
    render(props({ selected: { attemptId: "a1", questionId: "2" }, onSelectCell }))
    expect(preview.calls).toHaveLength(1)
    const p = preview.calls[0]
    expect(p.answer.attemptId).toBe("a1")
    p.onNext?.()
    expect(onSelectCell).toHaveBeenLastCalledWith("a4", "2")
    p.onPrev?.()
    expect(onSelectCell).toHaveBeenLastCalledWith("a5", "2")
  })
  it("closes the panel from its own control", () => {
    const onClose = vi.fn()
    render(props({ selected: { attemptId: "a1", questionId: "2" }, onClose }))
    preview.calls[0].onClose?.()
    expect(onClose).toHaveBeenCalledOnce()
  })
  it("shows a skeleton in the panel while the answer loads, and the heatmap stays", () => {
    state.answers = { status: "pending", data: undefined, error: null, refetch: vi.fn(), fetchStatus: "fetching" }
    const html = render(props({ selected: { attemptId: "a1", questionId: "2" } }))
    expect(html).toContain("Student Number1, Q1")
    expect(preview.calls).toHaveLength(0)
  })
  it("fails the panel on its own, with retry and a way to close, and keeps the heatmap", () => {
    state.answers = { status: "error", data: undefined, error: new Error("x"), refetch: vi.fn() }
    const html = render(props({ selected: { attemptId: "a1", questionId: "2" } }))
    expect(html).toContain("Couldn’t load this answer")
    expect(html).toContain("Try again")
    expect(html).toContain("Close")
    expect(html).toContain("Student Number1, Q1")
  })
  it("keeps the answer and offers retry when a refresh fails", () => {
    state.answers = refreshError(answers())
    render(props({ selected: { attemptId: "a1", questionId: "2" } }))
    expect(preview.calls).toHaveLength(1)
  })
  it("says so when the chosen cell's answer is not in the list", () => {
    const html = render(props({ selected: { attemptId: "nobody", questionId: "2" } }))
    expect(html).toContain("This answer isn’t available.")
    expect(preview.calls).toHaveLength(0)
  })
  it("uses no exclamation mark", () => {
    expect(visibleText(render())).not.toContain("!")
  })
})
