import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement as h, type ReactElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { StudentDetail as StudentDetailData } from "@/lib/teacherTypes"
import { StudentDetail, StudentDetailView } from "@/portals/teacher/screens/StudentDetail"
import { PaperRows } from "@/portals/teacher/screens/student/PaperRows"
import { RiskBanner } from "@/portals/teacher/screens/student/RiskBanner"
import { createAckFocus } from "@/portals/teacher/screens/student/riskFocus"
import { StudentFirstRun } from "@/portals/teacher/screens/student/StudentFirstRun"
import { StudentHeader } from "@/portals/teacher/screens/student/StudentHeader"
import { TrendCard } from "@/portals/teacher/screens/student/TrendCard"
import { WeakTopics } from "@/portals/teacher/screens/student/WeakTopics"
import { type PaperRowModel, subjectRows, trendFor } from "@/portals/teacher/papers/studentDetailViewModel"
import { stripComments } from "./support/jsxSource"

/*
 * Task 12 · the teacher's StudentDetail in two columns (frames S4, T_S4, M_student, Z_student_empty,
 * Z_student_sparse).
 *
 * The suite runs in Node with no DOM, so the screen is rendered to static markup with the student query and the
 * acknowledge mutation replaced at the hook; every component under the screen is the real one. Behaviour that
 * markup cannot show (focus after an acknowledge) is a pure helper tested on its own, and wiring a render cannot
 * show is read from source.
 */

type AckState = { isPending: boolean; variables: { reason: string } | undefined; mutate: ReturnType<typeof vi.fn> }
const harness = vi.hoisted(() => ({
  query: undefined as unknown,
  ackIds: [] as string[],
  ack: undefined as unknown as AckState,
  banner: [] as Array<Record<string, unknown>>,
  native: false,
}))
vi.mock("@/lib/hooks/useTeacherApi", () => ({
  useStudentDetail: () => harness.query,
  useAcknowledgeAtRisk: (studentId: string) => {
    harness.ackIds.push(studentId)
    return harness.ack
  },
}))
/** The props StudentDetail hands the banner, recorded by a wrapper that still renders the real component. */
vi.mock("@/portals/teacher/screens/student/RiskBanner", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/portals/teacher/screens/student/RiskBanner")>()
  return {
    ...actual,
    RiskBanner: (props: Record<string, unknown>) => {
      harness.banner.push(props)
      return (actual.RiskBanner as (p: unknown) => unknown)(props)
    },
  }
})
const nav = vi.hoisted(() => ({ navigate: vi.fn() }))
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => nav.navigate,
}))
vi.mock("@/lib/useNativeFrame", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/useNativeFrame")>()
  return { ...actual, useNativeFrame: () => ({ ...actual.useNativeFrame(), native: harness.native }) }
})

const ROOT = join(import.meta.dirname, "..", "..")
const source = (file: string) => stripComments(readFileSync(join(ROOT, "src/portals/teacher/screens", file), "utf8"))

// ── Fixtures ────────────────────────────────────────────────────────────────

const detail = (over: Partial<StudentDetailData> = {}): StudentDetailData => ({
  studentId: "s1",
  displayName: "Omar Saleh",
  subjects: [
    { subjectCode: "0580", subjectName: "Mathematics", predictedGrade: "B", latestPercentage: 63, paperCount: 3, previousGrade: "C", gradeLinePercent: 60 },
    { subjectCode: "0625", subjectName: "Physics", predictedGrade: "C", latestPercentage: 50, paperCount: 1, previousGrade: null, gradeLinePercent: null },
  ],
  attempts: [
    { paperId: "0580/42", attemptId: "a3", subjectCode: "0580", paperNumber: 4, paperVariant: 2, awardedMarks: 50, maximumMarks: 80, percentage: 63, grade: "B", recordedAt: "2025-05-20T00:00:00Z", sessionMonth: "May/June", sessionYear: 2025, openReviews: 2 },
    { paperId: "0580/22", attemptId: "a2", subjectCode: "0580", paperNumber: 2, paperVariant: 2, awardedMarks: 44, maximumMarks: 80, percentage: 55, grade: "C", recordedAt: "2025-04-02T00:00:00Z", sessionMonth: "Feb/Mar", sessionYear: 2025, openReviews: 0 },
    { paperId: "0625/42", attemptId: "p1", subjectCode: "0625", paperNumber: 4, paperVariant: 2, awardedMarks: 40, maximumMarks: 80, percentage: 50, grade: "C", recordedAt: "2025-03-01T00:00:00Z", sessionMonth: "Feb/Mar", sessionYear: 2025, openReviews: 0 },
  ],
  weaknesses: [
    { topic: "Vectors", lostMarks: 4, maximumMarks: 10, accuracy: 0.6, questionIds: ["11"] },
    { topic: "Algebra", lostMarks: 14, maximumMarks: 24, accuracy: 0.41, questionIds: ["2", "4", "7", "9"] },
  ],
  trend: [
    { recordedAt: "2025-02-01T00:00:00Z", percentage: 48, subjectCode: "0580" },
    { recordedAt: "2025-03-01T00:00:00Z", percentage: 50, subjectCode: "0625" },
    { recordedAt: "2025-05-20T00:00:00Z", percentage: 63, subjectCode: "0580" },
  ],
  isAtRisk: true,
  atRiskFlags: [
    { reason: "declining", summary: "Score dropped 8% over the last 2 papers.", evidence: {}, acknowledged: null },
    { reason: "inactive", summary: "No practice for 4 days.", evidence: {}, acknowledged: { acknowledgedAt: "x", acknowledgedBy: "t", note: null } as never },
  ],
  engagement: { totalPapers: 3, lastActiveAt: "2025-05-20T00:00:00Z", daysSinceLastSubmission: 4 },
  ...over,
})
const sparseDetail = (over: Partial<StudentDetailData> = {}) =>
  detail({
    subjects: [detail().subjects[0]],
    attempts: [detail().attempts[0]],
    trend: [detail().trend[0]],
    isAtRisk: false,
    atRiskFlags: [],
    engagement: { totalPapers: 1, lastActiveAt: "2025-05-20T00:00:00Z", daysSinceLastSubmission: 4 },
    ...over,
  })
const emptyDetail = (over: Partial<StudentDetailData> = {}) =>
  detail({ subjects: [], attempts: [], weaknesses: [], trend: [], isAtRisk: false, atRiskFlags: [], engagement: { totalPapers: 0, lastActiveAt: null, daysSinceLastSubmission: null }, ...over })

const result = (over: Record<string, unknown>) => ({ refetch: vi.fn(), fetchStatus: "idle", isPending: false, isError: false, isFetching: false, ...over })
const success = (data: unknown) => result({ status: "success", data, error: null })
const failure = (data?: unknown) => result({ status: "error", data, error: new Error("network down"), isError: true })
const pending = () => result({ status: "pending", data: undefined, error: null, isPending: true, fetchStatus: "fetching" })
const idle = () => result({ status: "pending", data: undefined, error: null, isPending: true, fetchStatus: "idle" })

const inRouter = (element: ReactElement) => renderToStaticMarkup(h(MemoryRouter, null, element))
const screen = () =>
  renderToStaticMarkup(
    h(MemoryRouter, { initialEntries: ["/teacher/students/s1"] }, h(Routes, null, h(Route, { path: "/teacher/students/:studentId", element: h(StudentDetail) }))),
  )

/** The text of a markup string: comments dropped, tags turned into spaces, whitespace collapsed. */
function text(markup: string): string {
  return markup
    .replace(/<!--.*?-->/g, "")
    .replace(/<[^>]*>/g, " ")
    .replace(/&#x27;|&#39;/g, "'")
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
}
const tags = (markup: string, name: string) => [...markup.matchAll(new RegExp(`<${name}\\b[^>]*>`, "g"))].map((m) => m[0])
const assignLinks = (markup: string) => tags(markup, "a").filter((a) => a.includes('href="/teacher/quizzes?new=1"'))

beforeEach(() => {
  harness.query = success(detail())
  harness.ackIds.length = 0
  harness.banner.length = 0
  harness.ack = { isPending: false, variables: undefined, mutate: vi.fn() }
  harness.native = false
  nav.navigate.mockClear()
})

// ── The screen's states ─────────────────────────────────────────────────────

describe("StudentDetail · normal (S4)", () => {
  it("names the student as the page's one h1, with subjects and activity under it", () => {
    const markup = screen()
    expect(markup.match(/<h1\b/g)).toHaveLength(1)
    expect(markup).toMatch(/<h1[^>]*>Omar Saleh<\/h1>/)
    expect(text(markup)).toMatch(/Mathematics, Physics · active .*ago/)
  })

  it("stacks header, risk, trend, weak topics, papers in the phone order", () => {
    const markup = screen()
    const at = (needle: string) => {
      const i = markup.indexOf(needle)
      expect(i, needle).toBeGreaterThan(-1)
      return i
    }
    const order = [at("<h1"), at('aria-label="At risk"'), at('aria-label="Percentage per paper'), at(">Weak topics"), at(">Papers<")]
    expect([...order].sort((a, b) => a - b)).toEqual(order)
  })

  it("puts weak topics and papers side by side from the desktop breakpoint, one column below it", () => {
    const grid = tags(screen(), "div").find((d) => d.includes("xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]") && d.includes("gap-[22px]") && d.includes("min-h-0"))
    expect(grid, "the two-column row").toBeDefined()
    expect(grid).not.toMatch(/\b(?:md|lg):grid-cols/)
  })

  it("draws the trend of the first subject with its accessible label and a hidden table of the same points", () => {
    const markup = screen()
    expect(markup).toContain('aria-label="Percentage per paper, from 48% to 63%"')
    expect(markup).toMatch(/<table[^>]*class="sr-only"/)
    const table = markup.slice(markup.indexOf("<table"), markup.indexOf("</table>"))
    expect(text(table)).toContain("Feb 1, 2025 48% May 20, 2025 63%")
  })

  it("offers a subject switch only when there is more than one subject", () => {
    expect(screen()).toContain('aria-label="Subject"')
    harness.query = success(detail({ subjects: [detail().subjects[0]] }))
    expect(screen()).not.toContain('aria-label="Subject"')
  })

  it("links Assign practice to the quiz builder from the header and from every weak topic", () => {
    const links = assignLinks(screen())
    expect(links).toHaveLength(1 + 2)
    expect(links.filter((a) => a.includes("max-md:hidden"))).toHaveLength(1)
  })

  it("shows the weakest topics first, three at most, each with its marks lost", () => {
    harness.query = success(
      detail({
        weaknesses: ["A", "B", "C", "D"].map((topic, i) => ({ topic, lostMarks: i + 1, maximumMarks: 10, accuracy: 0.5, questionIds: ["1"] })),
      }),
    )
    const t = text(screen())
    expect(t).toMatch(/D .*C .*B /)
    expect(t).not.toMatch(/\bA 50%/)
  })

  it("lists every paper, newest first, with a paper to review flagged in the error colour", () => {
    const markup = screen()
    const t = text(markup)
    expect(t.indexOf("0580/42 · May/Jun 2025")).toBeGreaterThan(-1)
    expect(t.indexOf("0580/42 · May/Jun 2025")).toBeLessThan(t.indexOf("0580/22 · Feb/Mar 2025"))
    expect(t.indexOf("0580/22 · Feb/Mar 2025")).toBeLessThan(t.indexOf("0625/42 · Feb/Mar 2025"))
    expect(markup).toMatch(/<span class="text-error">2 to review<\/span>/)
  })

  it("closes the papers with the three engagement numbers, and no Mark another paper button", () => {
    const t = text(screen())
    expect(t).toContain("days since practice")
    expect(t).toContain("papers marked")
    expect(t).toContain("last active")
    expect(t).not.toContain("Mark another paper")
  })

  it("draws no Binny: the screen is a calm teacher page with no mascot", () => {
    expect(screen()).not.toMatch(/binny/i)
  })
})

describe("StudentDetail · risk (S2, S3)", () => {
  it("lists every flag, with Acknowledge on an open one and an Acknowledged tag on a handled one", () => {
    const markup = screen()
    const banner = markup.slice(markup.indexOf('aria-label="At risk"'), markup.indexOf("</section>", markup.indexOf('aria-label="At risk"')))
    expect(text(banner)).toContain("At risk: Score dropped 8% over the last 2 papers.")
    expect(text(banner)).toContain("At risk: No practice for 4 days.")
    expect(banner.match(/>Acknowledge</g)).toHaveLength(1)
    expect(banner.match(/>Acknowledged</g)).toHaveLength(1)
  })

  it("draws no banner for a student who is not flagged, and no 'not flagged' chip in its place", () => {
    harness.query = success(detail({ isAtRisk: false, atRiskFlags: [] }))
    const markup = screen()
    expect(markup).not.toContain('aria-label="At risk"')
    expect(text(markup)).not.toMatch(/not flagged|on track/i)
    expect(harness.ackIds).toEqual([])
  })

  it("acknowledges against this student", () => {
    screen()
    expect(harness.ackIds).toEqual(["s1"])
  })

  it("sends the flag's reason when Acknowledge is pressed, with a failure handler", () => {
    screen()
    const props = harness.banner.at(-1) as { onAcknowledge: (reason: string) => void }
    props.onAcknowledge("declining")
    expect(harness.ack.mutate).toHaveBeenCalledTimes(1)
    const [body, options] = harness.ack.mutate.mock.calls[0] as [unknown, { onError: unknown }]
    expect(body).toEqual({ reason: "declining" })
    expect(typeof options.onError).toBe("function")
  })

  it("marks only the flag being acknowledged as in flight, and only while the call is pending", () => {
    harness.ack = { ...harness.ack, isPending: true, variables: { reason: "declining" } }
    screen()
    expect((harness.banner.at(-1) as { pendingReason: unknown }).pendingReason).toBe("declining")
    harness.banner.length = 0
    harness.ack = { ...harness.ack, isPending: false }
    screen()
    expect((harness.banner.at(-1) as { pendingReason: unknown }).pendingReason).toBeNull()
  })

  it("starts with no failure message", () => {
    screen()
    expect((harness.banner.at(-1) as { error: unknown }).error).toBeNull()
  })
})

describe("StudentDetail · one paper (Z_student_sparse)", () => {
  beforeEach(() => {
    harness.query = success(sparseDetail())
  })

  it("draws a ghost trend with one plain sentence, naming the student, and no chart", () => {
    const markup = screen()
    expect(text(markup)).toContain("One more paper draws Omar’s trend.")
    expect(markup).not.toContain('aria-label="Percentage per paper')
    expect(markup).not.toContain("sr-only")
  })

  it("shows one weak topic and the hint that more papers firm it up", () => {
    const t = text(screen())
    expect(t).toContain("Algebra")
    expect(t).not.toContain("Vectors")
    expect(t).toContain("Weak topics firm up after 2 or 3 papers. One paper can be a bad day.")
  })

  it("offers Mark another paper in place of the engagement numbers", () => {
    const t = text(screen())
    expect(t).toContain("Mark another paper")
    expect(t).not.toContain("days since practice")
  })

  it("keeps the header's Assign practice: one paper is enough to practise from", () => {
    expect(assignLinks(screen()).length).toBeGreaterThanOrEqual(1)
  })
})

describe("StudentDetail · no papers (Z_student_empty)", () => {
  beforeEach(() => {
    harness.query = success(emptyDetail())
  })

  it("explains what appears once a paper is marked, with two ways to get one", () => {
    const t = text(screen())
    expect(t).toContain("No marked papers for Omar yet")
    expect(t).toContain("Their grade, trend and weak topics appear here once a paper is marked.")
    expect(t).toContain("Mark a paper Omar sat")
    expect(t).toContain("Or let Omar upload their own")
    expect(t).toContain("Mark papers")
  })

  it("has no trend, weak topics, papers or Assign practice yet, but still the h1", () => {
    const markup = screen()
    expect(markup).toMatch(/<h1[^>]*>Omar Saleh<\/h1>/)
    expect(markup).not.toContain('aria-label="Percentage per paper')
    expect(text(markup)).not.toContain("Weak topics")
    expect(assignLinks(markup)).toHaveLength(0)
  })

  it("keeps the risk banner when the student is flagged even with nothing marked", () => {
    harness.query = success(emptyDetail({ isAtRisk: true, atRiskFlags: [detail().atRiskFlags[0]] }))
    expect(screen()).toContain('aria-label="At risk"')
  })

  it("offers no invitation to upload: that feature does not exist (D7)", () => {
    expect(text(screen())).not.toMatch(/invite/i)
  })
})

describe("StudentDetail · loading, error, idle and a failed refresh", () => {
  it("draws the two-column skeleton while the first load is pending, and no student data", () => {
    harness.query = pending()
    const markup = screen()
    expect(markup).toContain('aria-busy="true"')
    expect(markup).not.toContain("Omar Saleh")
  })

  it("says no student is selected when the query is disabled, with a way back", () => {
    harness.query = idle()
    const t = text(screen())
    expect(t).toContain("No student selected")
    expect(t).toContain("Go back")
  })

  it("names the failure and offers a way back when the first load fails", () => {
    harness.query = failure()
    const t = text(screen())
    expect(t).toContain("Couldn't load this student")
    expect(t).toContain("Go back")
    expect(t).not.toContain("Omar Saleh")
  })

  it("keeps the student on screen when only a refresh failed, and says the data may be old", () => {
    harness.query = failure(detail())
    const markup = screen()
    expect(markup).toMatch(/<h1[^>]*>Omar Saleh<\/h1>/)
    expect(text(markup)).toContain("Couldn't refresh. Showing the last loaded information.")
    expect(text(markup)).not.toContain("Couldn't load this student")
  })
})

describe("StudentDetail · the tutor's shared view survives the move", () => {
  it("still exports StudentDetailView for TutorStudentDetail", () => {
    expect(typeof StudentDetailView).toBe("function")
    expect(source("tutoring/TutorStudentDetail.tsx")).toMatch(/import \{ StudentDetailView \} from "\.\.\/StudentDetail"/)
  })

  it("re-exports the view, its props and its dates type from the screen file", () => {
    expect(source("StudentDetail.tsx")).toMatch(/export \{ StudentDetailView, type StudentDetailDates, type StudentDetailViewProps \} from "\.\/student\/StudentDetailView"/)
  })
})

// ── The components ──────────────────────────────────────────────────────────

describe("StudentHeader", () => {
  it("shows Assign practice as a link only when asked, hidden on a phone", () => {
    const on = inRouter(h(StudentHeader, { name: "Omar Saleh", sub: "Mathematics · active 2 hours ago", showAssign: true }))
    expect(assignLinks(on)).toHaveLength(1)
    expect(assignLinks(on)[0]).toContain("max-md:hidden")
    const off = inRouter(h(StudentHeader, { name: "Omar Saleh", sub: "x", showAssign: false }))
    expect(assignLinks(off)).toHaveLength(0)
  })

  it("keeps the initials out of the reading order, since the h1 carries the name", () => {
    const markup = inRouter(h(StudentHeader, { name: "Omar Saleh", sub: "x", showAssign: false }))
    expect(markup).toMatch(/<span aria-hidden="true"[^>]*>OS<\/span>/)
  })
})

describe("RiskBanner", () => {
  const flags = [
    { reason: "declining", summary: "Score dropped.", acknowledged: false },
    { reason: "inactive", summary: "No practice.", acknowledged: false },
  ]
  const draw = (over: Partial<Parameters<typeof RiskBanner>[0]> = {}) =>
    renderToStaticMarkup(h(RiskBanner, { flags, onAcknowledge: () => {}, pendingReason: null, error: null, ...over }))

  it("shows the in-flight state on the flag being acknowledged and no other", () => {
    const buttons = tags(draw({ pendingReason: "inactive" }), "button")
    expect(buttons).toHaveLength(2)
    expect(buttons.filter((b) => b.includes('aria-busy="true"'))).toHaveLength(1)
    expect(draw({ pendingReason: null })).not.toContain("aria-busy")
  })

  it("announces a failed acknowledge in an alert, and nothing when there was none", () => {
    const failed = draw({ error: "Couldn't save that. Try again." })
    expect(failed).toMatch(/<p role="alert"[^>]*>/)
    expect(text(failed.slice(failed.indexOf('<p role="alert"'))).trim()).toBe("Couldn't save that. Try again.")
    expect(draw()).not.toContain('role="alert"')
  })

  it("never hides an acknowledged flag", () => {
    const markup = draw({ flags: flags.map((f) => ({ ...f, acknowledged: true })) })
    expect(markup.match(/>Acknowledged</g)).toHaveLength(2)
    expect(markup).not.toContain("<button")
    expect(text(markup)).toContain("At risk: Score dropped.")
  })
})

describe("TrendCard", () => {
  const monthLabel = () => "Jun"
  const draw = (over: Partial<Parameters<typeof TrendCard>[0]> = {}) => {
    const d = detail()
    return inRouter(
      h(TrendCard, { subjects: subjectRows(d), trendFor: (code: string) => trendFor(d, code), monthLabel, ...over }),
    )
  }

  it("labels the axis with the short label and the hidden table with the full date", () => {
    const markup = draw({ dateLabel: (iso: string) => iso.slice(0, 10) })
    const table = markup.slice(markup.indexOf("<table"), markup.indexOf("</table>"))
    expect(text(table)).toContain("2025-02-01 48%")
    expect(text(table)).not.toContain("Jun")
    expect(text(markup.slice(0, markup.indexOf("<table")))).toContain("Jun")
  })

  it("falls back to the axis label for the table when no date label is given", () => {
    const markup = draw()
    const table = markup.slice(markup.indexOf("<table"), markup.indexOf("</table>"))
    expect(text(table)).toContain("Jun 48%")
  })

  it("draws a chart for two papers and a ghost for one, naming whose trend it is", () => {
    const d = detail()
    expect(draw()).toContain("Percentage per paper, from 48% to 63%")
    const ghost = inRouter(
      h(TrendCard, { subjects: subjectRows(d), trendFor: (code: string) => trendFor(d, code === "0580" ? "0625" : code), monthLabel, sparseName: "Omar’s" }),
    )
    expect(text(ghost)).toContain("One more paper draws Omar’s trend.")
    expect(ghost).not.toContain("<table")
  })

  it("says 'the trend' when it has no name to give", () => {
    const d = sparseDetail()
    const markup = inRouter(h(TrendCard, { subjects: subjectRows(d), trendFor: (code: string) => trendFor(d, code), monthLabel }))
    expect(text(markup)).toContain("One more paper draws the trend.")
  })

  it("keeps the ghost sentence centred without a physical left or right offset", () => {
    const d = sparseDetail()
    const markup = inRouter(h(TrendCard, { subjects: subjectRows(d), trendFor: (code: string) => trendFor(d, code), monthLabel }))
    expect(markup).not.toMatch(/\b(?:left|right)-/)
  })

  /** Every circle's y and every label's y, from the markup of the chart the wide screen draws. */
  const plotted = (pcts: number[], gradeLine: number | null = null) => {
    const points = pcts.map((pct, i) => ({ x: `2025-0${i + 1}-01T00:00:00Z`, pct }))
    const model = { points, last: pcts.at(-1) ?? null, gradeLine: gradeLine === null ? null : { pct: gradeLine, label: "B from 60%" }, ariaLabel: "Percentage per paper" }
    const markup = inRouter(
      h(TrendCard, { subjects: [{ code: "0580", name: "Mathematics", grade: "B", line: "x" }], trendFor: () => model, monthLabel }),
    )
    const wide = markup.slice(markup.indexOf("<svg"), markup.indexOf("</svg>"))
    return {
      circles: [...wide.matchAll(/<circle[^>]*cy="([-\d.]+)"/g)].map((m) => Number(m[1])),
      texts: [...wide.matchAll(/<text[^>]*\sy="([-\d.]+)"/g)].map((m) => Number(m[1])),
      line: wide.match(/<line[^>]*y1="([-\d.]+)"/)?.[1],
    }
  }

  it("keeps every point and its label inside the chart for a weak student and for a top one", () => {
    for (const pcts of [[12, 30], [95, 98], [3, 97], [55, 70]]) {
      const { circles, texts } = plotted(pcts)
      expect(circles).toHaveLength(pcts.length)
      for (const y of circles) {
        expect(y, pcts.join()).toBeGreaterThanOrEqual(0)
        expect(y, pcts.join()).toBeLessThanOrEqual(170 - 26)
      }
      for (const y of texts) {
        expect(y, pcts.join()).toBeGreaterThan(0)
        expect(y, pcts.join()).toBeLessThanOrEqual(170)
      }
    }
  })

  it("puts a higher mark higher up the chart, and the grade line where its percentage sits", () => {
    const { circles } = plotted([40, 80])
    expect(circles[1]).toBeLessThan(circles[0])
    const withLine = plotted([40, 80], 60)
    expect(Number(withLine.line)).toBeGreaterThan(withLine.circles[1])
    expect(Number(withLine.line)).toBeLessThan(withLine.circles[0])
  })

  it("survives two papers recorded at the same instant", () => {
    const d = detail({ trend: [{ recordedAt: "2025-05-20T00:00:00Z", percentage: 48, subjectCode: "0580" }, { recordedAt: "2025-05-20T00:00:00Z", percentage: 63, subjectCode: "0580" }] })
    const markup = inRouter(h(TrendCard, { subjects: subjectRows(d), trendFor: (code: string) => trendFor(d, code), monthLabel }))
    expect(markup.match(/<tr>/g)).toHaveLength(3)
  })
})

describe("WeakTopics", () => {
  const item = { topic: "Algebra", lost: "−14", evidence: "41% accuracy · 4 questions" }

  it("says so when there is nothing to show yet", () => {
    expect(text(inRouter(h(WeakTopics, { items: [] })))).toContain("No weak topics yet.")
  })

  it("shows marks lost in Mono-friendly tabular figures, the evidence, and a way to practise it", () => {
    const markup = inRouter(h(WeakTopics, { items: [item], hint: "A hint." }))
    expect(text(markup)).toContain("−14 marks Algebra 41% accuracy · 4 questions Assign practice")
    expect(markup).toContain("tabular-nums")
    expect(text(markup)).toContain("A hint.")
    expect(assignLinks(markup)).toHaveLength(1)
  })

  it("lets a phone put the action under the topic instead of squeezing the topic to a sliver", () => {
    const markup = inRouter(h(WeakTopics, { items: [item] }))
    expect(markup).toContain("grid-cols-[76px_minmax(0,1fr)]")
    expect(markup).toContain("md:grid-cols-[76px_minmax(0,1fr)_auto]")
    expect(assignLinks(markup)[0]).toContain("col-start-2")
  })
})

describe("PaperRows", () => {
  const rows: PaperRowModel[] = [
    { key: "k1", attemptId: "a1", title: "0580/42 · May/Jun 2025", when: "2 days ago", toReview: "2 to review", marks: 50, outOf: 80, grade: "B" },
    { key: "k2", attemptId: "a2", title: "0580/22 · Feb/Mar 2025", when: "3 weeks ago", toReview: null, marks: 44, outOf: 80, grade: "C" },
  ]
  const draw = (props: Partial<Parameters<typeof PaperRows>[0]> = {}) => inRouter(h(PaperRows, { rows, ...props }))

  it("lists each paper with its marks out of the total and its grade", () => {
    const t = text(draw())
    expect(t).toContain("0580/42 · May/Jun 2025 2 days ago · 2 to review 50 /80")
    expect(t).toContain("0580/22 · Feb/Mar 2025 3 weeks ago 44 /80")
    expect(draw()).toContain('aria-label="Grade B"')
  })

  it("has no action column unless an action is given, and one per row when it is", () => {
    const without = draw()
    expect(without).not.toContain("Open")
    // An empty cell would push the row's last column onto a second grid line.
    expect(without).not.toContain("<span></span>")
    const grid = (m: string) => tags(m, "div").find((d) => d.includes("grid-cols-"))
    expect(grid(without)).toContain("md:grid-cols-[minmax(0,1fr)_90px_44px]")
    const withAction = draw({ action: (r: PaperRowModel) => h("a", { href: `/p/${r.key}` }, "Open") })
    expect(withAction.match(/>Open</g)).toHaveLength(2)
    expect(grid(withAction)).toContain("md:grid-cols-[minmax(0,1fr)_90px_44px_auto]")
  })

  it("draws the footer under the rows", () => {
    expect(text(draw({ footer: h("p", null, "Footer here") }))).toMatch(/50 \/80.*Footer here/)
  })

  it("is a list of hairline rows with the same facts on the native frame", () => {
    harness.native = true
    const t = text(draw())
    expect(t).toContain("0580/42 · May/Jun 2025")
    expect(t).toContain("2 days ago · 2 to review")
    expect(t).toContain("View table")
  })
})

describe("StudentFirstRun", () => {
  it("names the student by first name only and offers marking", () => {
    const markup = inRouter(h(StudentFirstRun, { name: "Omar Saleh" }))
    const t = text(markup)
    expect(t).toContain("No marked papers for Omar yet")
    expect(t).not.toContain("Omar Saleh yet")
    expect(markup).toMatch(/<button[^>]*>Mark papers<\/button>/)
    expect(markup).toMatch(/<h2 id="student-first-run"/)
    expect(markup).toContain('aria-labelledby="student-first-run"')
  })
})

describe("copy", () => {
  it("has no exclamation mark in any string the teacher reads on this screen", () => {
    const files = ["StudentDetail.tsx", "student/StudentHeader.tsx", "student/RiskBanner.tsx", "student/TrendCard.tsx", "student/WeakTopics.tsx", "student/PaperRows.tsx", "student/StudentFirstRun.tsx"]
    for (const file of files) {
      const literals = [...source(file).matchAll(/"([^"\n]*)"|`([^`\n]*)`|>([^<>{}\n]+)</g)].map((m) => m[1] ?? m[2] ?? m[3] ?? "")
      for (const s of literals) expect(s, `${file}: ${s}`).not.toMatch(/!(?!=)/)
    }
  })
})

// ── Focus after an acknowledge ──────────────────────────────────────────────

describe("createAckFocus", () => {
  const body = {}
  const element = (active: unknown = body) => {
    const focus = vi.fn()
    return { focus, ownerDocument: { body, activeElement: active } } as unknown as HTMLElement & { focus: ReturnType<typeof vi.fn> }
  }

  it("moves focus to the Acknowledged tag once it mounts, when focus fell to the body", () => {
    const f = createAckFocus()
    f.request("declining")
    const tag = element()
    f.claim("declining")(tag)
    expect(tag.focus).toHaveBeenCalledTimes(1)
  })

  it("does nothing without a request, for another flag's tag, or for an unmounting element", () => {
    const f = createAckFocus()
    const tag = element()
    f.claim("declining")(tag)
    f.request("declining")
    f.claim("inactive")(tag)
    f.claim("declining")(null)
    expect(tag.focus).not.toHaveBeenCalled()
  })

  it("spends the request on the first claim, so a re-render does not refocus", () => {
    const f = createAckFocus()
    f.request("declining")
    const tag = element()
    f.claim("declining")(tag)
    f.claim("declining")(tag)
    expect(tag.focus).toHaveBeenCalledTimes(1)
  })

  it("leaves focus alone when the teacher has already moved to something else", () => {
    const f = createAckFocus()
    f.request("declining")
    const tag = element({ tagName: "INPUT" })
    f.claim("declining")(tag)
    expect(tag.focus).not.toHaveBeenCalled()
  })

  it("drops the request when the acknowledge failed", () => {
    const f = createAckFocus()
    f.request("declining")
    f.cancel()
    const tag = element()
    f.claim("declining")(tag)
    expect(tag.focus).not.toHaveBeenCalled()
  })
})

describe("the banner hands focus to the tag", () => {
  it("claims through createAckFocus and cancels it when a failure shows", () => {
    const src = source("student/RiskBanner.tsx")
    expect(src).toMatch(/ref=\{focus\.claim\(f\.reason\)\}/)
    expect(src).toMatch(/focus\.request\(f\.reason\)/)
    expect(src).toMatch(/if \(error\) focus\.cancel\(\)/)
  })
})
