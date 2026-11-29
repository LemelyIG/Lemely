import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

const h = vi.hoisted(() => ({ refs: [] as { current: any }[], cursor: 0, effects: [] as (() => void)[], params: new URLSearchParams(), answerData: {} as any, phone: false }))
vi.mock("react", async (original) => ({
  ...(await original<typeof import("react")>()),
  useRef: (initial: unknown) => h.refs[h.cursor++] ?? (h.refs[h.cursor - 1] = { current: initial }),
  useEffect: (effect: () => void) => { h.effects.push(effect) },
  useCallback: (fn: unknown) => fn,
  useState: (initial: unknown) => [initial, vi.fn()],
}))
vi.mock("react-router-dom", async (original) => ({
  ...(await original<typeof import("react-router-dom")>()),
  useParams: () => ({ classId: "c", examKey: "e" }),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [h.params, vi.fn()],
}))
// These tests call components as plain functions outside React, so the phone hook (useSyncExternalStore) is stubbed.
vi.mock("@/portals/teacher/papers/useIsPhone", () => ({ useIsPhone: () => h.phone }))
vi.mock("@/lib/hooks/useClassExams", () => ({
  useClassExam: () => ({ status: "success", data: exam, isFetching: false }),
  useExamQuestionAnswers: () => ({ status: "success", data: h.answerData, isFetching: false }),
}))
import { ExamScreen } from "@/portals/teacher/papers/ExamScreen"
import { QuestionAnswers } from "@/portals/teacher/papers/QuestionAnswers"
import { ExamHeatmap } from "@/portals/teacher/papers/ExamHeatmap"

const exam = { classId: "c", examKey: "e", code: "0580", heatmapReady: true, questions: [{ questionId: "1" }], students: [{ attemptId: "a", unshared: false }], heatmap: [] } as any
const answer = { attemptId: "a", awarded: 1, maximum: 2, displayName: "Student" }
const body = {} as HTMLElement
const doc: { body: HTMLElement; activeElement: unknown } = { body, activeElement: body }
const unrelated = () => ({ closest: () => null, focus: vi.fn() })
const element = (node: any, predicate: (node: any) => boolean): any => {
  if (!node || typeof node !== "object") return undefined
  if (predicate(node)) return node
  const children = node.props?.children
  for (const child of Array.isArray(children) ? children : [children]) {
    const match = element(child, predicate)
    if (match) return match
  }
}
const newRender = () => { h.cursor = 0; h.effects = [] }
const queryChild = (node: any, data: any) => element(node, (x) => typeof x.props?.children === "function").props.children(data)

beforeEach(() => {
  h.refs = []; newRender(); h.params = new URLSearchParams(); h.phone = false; h.answerData = { questionId: "1", answers: [answer], maximumMarks: 2, averagePercent: 50 }
  doc.activeElement = body
  vi.stubGlobal("document", doc)
})
afterEach(() => { vi.unstubAllGlobals() })

describe("focus handoff wiring", () => {
  const closeQuestion = (active: unknown) => {
    const target = { getAttribute: () => "question:1", getClientRects: () => [1], focus: vi.fn() }
    const screen = ExamScreen() as any
    h.refs[0].current = { querySelectorAll: () => [target] }
    const view = screen.props.children(exam)
    const summary = element(view, (x) => x.props?.onSelectQuestion && x.type !== "button")
    summary.props.onSelectQuestion("1")
    doc.activeElement = active
    h.effects[0]()
    return target
  }
  it("remembers the question opener, restores it on close, and clears the request", () => {
    const target = { getAttribute: () => "question:1", getClientRects: () => [1], focus: vi.fn() }
    const screen = ExamScreen() as any
    h.refs[0].current = { querySelectorAll: () => [target] }
    const view = screen.props.children(exam)
    const summary = element(view, (x) => x.props?.onSelectQuestion && x.type !== "button")
    summary.props.onSelectQuestion("1")
    h.effects[0]()
    expect(target.focus).toHaveBeenCalledOnce()
    h.effects[0]()
    expect(target.focus).toHaveBeenCalledOnce()
  })
  it("does not steal focus back to the question opener when focus is on something else", () => {
    expect(closeQuestion(unrelated()).focus).not.toHaveBeenCalled()
  })
  it("restores the question opener when focus has fallen to the body", () => {
    expect(closeQuestion(body).focus).toHaveBeenCalledOnce()
  })
  it("focuses the panel when it opens and restores its answer row when it closes", () => {
    const render = (attemptId: string | null) => {
      newRender()
      const outer = QuestionAnswers({ exam, questionId: "1", attemptId, onSelectAnswer: vi.fn(), onClose: vi.fn() })
      const inner = queryChild(outer, h.answerData)
      return (inner.type as any)(inner.props)
    }
    render("a")
    const heading = { focus: vi.fn() }
    h.refs[1].current = heading
    h.effects[0]()
    expect(heading.focus).toHaveBeenCalledOnce()
    const row = { getAttribute: () => "answer:a", getClientRects: () => [1], focus: vi.fn() }
    h.refs[0].current = { querySelectorAll: () => [row] }
    render(null)
    h.effects[0]()
    expect(row.focus).toHaveBeenCalledOnce()
  })
  it("on a phone, hands the phone flag to the panel and still moves focus into it when it opens", () => {
    h.phone = true
    newRender()
    const outer = QuestionAnswers({ exam, questionId: "1", attemptId: "a", onSelectAnswer: vi.fn(), onClose: vi.fn() })
    const inner = queryChild(outer, h.answerData)
    const rendered = (inner.type as any)(inner.props)
    const panel = element(rendered, (x) => typeof x.type === "function" && x.type.name === "PaperAnswerPanel")
    expect(panel.props.phone).toBe(true)
    const heading = { focus: vi.fn() }
    h.refs[1].current = heading
    h.effects[0]()
    expect(heading.focus).toHaveBeenCalledOnce()
  })
  describe("answer panel focus guard", () => {
    const render = (attemptId: string | null) => {
      newRender()
      const outer = QuestionAnswers({ exam, questionId: "1", attemptId, onSelectAnswer: vi.fn(), onClose: vi.fn() })
      const inner = queryChild(outer, h.answerData)
      return (inner.type as any)(inner.props)
    }
    const open = (active: unknown) => {
      doc.activeElement = active
      render("a")
      const heading = { focus: vi.fn() }
      h.refs[1].current = heading
      h.effects[0]()
      return heading
    }
    it("does not pull focus into the panel from an unrelated control", () => {
      expect(open(unrelated()).focus).not.toHaveBeenCalled()
    })
    it("pulls focus into the panel from the body or from an answer row", () => {
      expect(open(body).focus).toHaveBeenCalledOnce()
      h.refs = []
      expect(open({ closest: () => ({}), focus: vi.fn() }).focus).toHaveBeenCalledOnce()
    })
    it("does not return focus to the answer row when focus is on an unrelated control", () => {
      open(body)
      const row = { getAttribute: () => "answer:a", getClientRects: () => [1], focus: vi.fn() }
      h.refs[0].current = { querySelectorAll: () => [row] }
      doc.activeElement = unrelated()
      render(null)
      h.effects[0]()
      expect(row.focus).not.toHaveBeenCalled()
    })
  })
  describe("heatmap answer heading guard", () => {
    const mount = (opener: unknown, activeAtFocus: unknown) => {
      doc.activeElement = opener
      const outer = ExamHeatmap({ exam, selected: { attemptId: "a", questionId: "1" }, onSelectCell: vi.fn(), onSelectQuestion: vi.fn(), onClose: vi.fn() })
      const panel = element(outer, (x) => typeof x.type === "function" && x.type.name === "HeatmapAnswer")
      const rendered = panel.type(panel.props)
      const preview = queryChild(rendered, h.answerData)
      const heading = { ownerDocument: document, focus: vi.fn() }
      doc.activeElement = activeAtFocus
      preview.props.headingRef(heading)
      return heading
    }
    it("focuses the heatmap answer heading after it loads", () => {
      expect(mount(body, body).focus).toHaveBeenCalledOnce()
    })
    it("focuses it while focus is still on the control that opened it", () => {
      const cellButton = unrelated()
      expect(mount(cellButton, cellButton).focus).toHaveBeenCalledOnce()
    })
    it("focuses it when the opener unmounted and focus fell to the body", () => {
      expect(mount(unrelated(), body).focus).toHaveBeenCalledOnce()
    })
    it("leaves focus alone when the user has moved to an unrelated control", () => {
      expect(mount(unrelated(), unrelated()).focus).not.toHaveBeenCalled()
    })
  })
})
