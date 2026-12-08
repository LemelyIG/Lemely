import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement as h, isValidElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import { studentLoadFailureMessage } from "@/lib/studentOutcome"
import { FirstPaperNote } from "@/portals/student/screens/result/FirstPaperNote"
import { FullMarksNote } from "@/portals/student/screens/result/FullMarksNote"
import { NextStepCard } from "@/portals/student/screens/result/NextStepCard"
import { NoDetailNote } from "@/portals/student/screens/result/NoDetailNote"
import { ResultHero } from "@/portals/student/screens/result/ResultHero"
import { ResultError, ResultNotFound, ResultSkeleton } from "@/portals/student/screens/result/ResultStates"
import { ResultTitleRow } from "@/portals/student/screens/result/ResultTitleRow"
import { UNKNOWN_GRADE_COLOUR, nextStep, winRows } from "@/portals/student/screens/result/resultModel"

const DIR = join(import.meta.dirname, "..", "..", "src", "portals", "student", "screens", "result")
const CSS = readFileSync(join(DIR, "result.css"), "utf8")
const html = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node)
const noop = () => {}

function q(over: Partial<ResultQuestion> = {}): ResultQuestion {
  return {
    questionResultId: "qr-" + (over.questionId ?? "1"),
    questionId: "8",
    topic: "Algebra · simultaneous equations",
    awardedMarks: 2,
    maxMarks: 5,
    lostMarks: 3,
    confidence: 0.64,
    feedback: "Sign error in the constant",
    schemeText: null,
    hasCrop: true,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    confirmChallenge: false,
    minReasonChars: 20,
    needsSchemeTick: false,
    ...over,
  }
}

function r(over: Partial<PaperResult> = {}): PaperResult {
  return {
    attemptId: "a1",
    viewer: "student",
    subjectCode: "0580",
    subjectName: "Mathematics",
    paperNumber: 4,
    paperVariant: 2,
    sessionLabel: "May/Jun 2025",
    awardedMarks: 61,
    maxMarks: 80,
    percentage: 76,
    grade: "B",
    gradeNote: null,
    boundaryEstimated: false,
    nextGrade: "A",
    marksToNextGrade: 4,
    deltaVsLast: 4,
    isFirstPaper: false,
    recordedAt: "2026-11-15T10:00:00Z",
    questions: [q({ questionId: "8", topic: "Algebra · units" }), q({ questionId: "4(b)", topic: "Algebra · equations" })],
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: { teacherName: "Ms. Hanna", className: "10B" },
    ...over,
  }
}

const stepOf = (over: Partial<PaperResult> = {}) => {
  const result = r(over)
  const step = nextStep(result, winRows(result))
  if (!step) throw new Error("fixture has no next step")
  return step
}

const card = (over: Partial<Parameters<typeof NextStepCard>[0]> = {}) =>
  h(NextStepCard, { step: stepOf(), binnyMood: "wink", binnyPops: false, showBinny: true, onPractise: noop, onPlan: noop, onScan: noop, ...over })

const binnyCount = (out: string) => (out.match(/class="rd-binny/g) ?? []).length

/* Handler wiring, read off the element tree. The parts are plain functions (no hooks), so calling one
   returns its elements without a DOM. A control is any element carrying an onClick, named by its
   aria-label or its text; the kit's EmptyState takes `{ label, onClick }` action props instead, and
   those count too. Markup alone cannot tell `onClick={onRetry}` from `onClick={onBack}`. */
type Control = { label: string; onClick: () => void }

const textOf = (node: unknown): string => {
  if (typeof node === "string" || typeof node === "number") return String(node)
  if (Array.isArray(node)) return node.map(textOf).join("")
  return isValidElement(node) ? textOf((node.props as { children?: unknown }).children) : ""
}

function controlsIn(node: unknown, found: Control[] = []): Control[] {
  if (Array.isArray(node)) {
    for (const child of node) controlsIn(child, found)
    return found
  }
  if (!isValidElement(node)) return found
  const props = node.props as Record<string, unknown>
  if (typeof props.onClick === "function") {
    const label = typeof props["aria-label"] === "string" ? props["aria-label"] : textOf(props.children)
    found.push({ label, onClick: props.onClick as () => void })
  }
  for (const value of Object.values(props)) {
    const action = value as { label?: unknown; onClick?: unknown } | null
    if (action && typeof action === "object" && !isValidElement(action) && !Array.isArray(action) && typeof action.label === "string" && typeof action.onClick === "function") {
      found.push({ label: action.label, onClick: action.onClick as () => void })
    }
  }
  return controlsIn(props.children, found)
}

/** Press the one control with this label, then check that exactly the named spy fired, once. */
function pressing(tree: unknown, label: string, spies: Record<string, ReturnType<typeof vi.fn>>, expected: string) {
  const matches = controlsIn(tree).filter((c) => c.label === label)
  expect(matches, `exactly one control labelled "${label}"`).toHaveLength(1)
  matches[0].onClick()
  for (const [name, spy] of Object.entries(spies)) {
    expect(spy, `${name} after pressing "${label}"`).toHaveBeenCalledTimes(name === expected ? 1 : 0)
  }
}

describe("ResultTitleRow", () => {
  it("shows the title and the mono meta line", () => {
    const out = html(h(ResultTitleRow, { title: "Mathematics", meta: "0580/42 · Paper 4" }))
    expect(out).toMatch(/<h1[^>]*class="[^"]*s1-title[^"]*"[^>]*>Mathematics<\/h1>/)
    expect(out).toMatch(/class="[^"]*s1-meta[^"]*"[^>]*>0580\/42 · Paper 4</)
  })
  it("renders no meta element when there is no meta", () => {
    expect(html(h(ResultTitleRow, { title: "Mathematics", meta: "" }))).not.toContain("s1-meta")
  })
  it("offers share only when the caller can share (history results)", () => {
    expect(html(h(ResultTitleRow, { title: "x", meta: "" }))).not.toContain("<button")
    const out = html(h(ResultTitleRow, { title: "x", meta: "", onShare: noop }))
    expect(out).toMatch(/<button[^>]*aria-label="Share result"[^>]*data-print="hide"|<button[^>]*data-print="hide"[^>]*aria-label="Share result"/)
    expect(out).toContain("s1-ic")
  })
})

describe("ResultHero", () => {
  it("dark: score, grade chip, delta, and the model's line", () => {
    const out = html(h(ResultHero, { result: r(), variant: "dark" }))
    expect(out).toContain('data-variant="dark"')
    expect(out).toContain('aria-label="Your mark"')
    expect(out).toContain("61")
    expect(out).toContain("/80")
    expect(out).toContain("61 out of 80 marks, 76 percent")
    expect(out).toContain('aria-label="Predicted grade B"')
    expect(out).toContain("--grade-b")
    expect(out).toContain("+4 vs last paper")
    expect(out).toContain("Solid B. 4 marks to an A.")
  })
  it("hands the score to assistive tech as one sentence, not a bare digit run", () => {
    const out = html(h(ResultHero, { result: r(), variant: "dark" }))
    expect(out).toMatch(/<span[^>]*aria-hidden="true"[^>]*>61<small>\/80<\/small><\/span>/)
    expect(out).toMatch(/<span class="sr-only">61 out of 80 marks, 76 percent<\/span>/)
    expect(out).not.toMatch(/<p[^>]*aria-label=/)
  })
  it("light: no line and no delta, a chip when given", () => {
    const out = html(h(ResultHero, { result: r(), variant: "light", chip: { label: "Your first paper", tone: "info" } }))
    expect(out).toContain('data-variant="light"')
    expect(out).toContain("Your first paper")
    expect(out).not.toContain("vs last paper")
    expect(out).not.toContain("Solid B")
  })
  it("states that a boundary-estimated grade is an estimate, in both variants", () => {
    for (const variant of ["dark", "light"] as const) {
      expect(html(h(ResultHero, { result: r({ boundaryEstimated: true }), variant }))).toContain("Grade estimated from past boundaries.")
      expect(html(h(ResultHero, { result: r(), variant }))).not.toContain("estimated")
    }
  })
  it("never invents a grade chip for an ungraded result", () => {
    const out = html(h(ResultHero, { result: r({ grade: null }), variant: "dark" }))
    expect(out).not.toContain("Predicted grade")
    expect(out).not.toContain("s1-gchip")
    expect(out).toContain("Here is where the marks are.")
  })
  it("says why there is no grade, in both variants, and shows no grade chip or estimate line", () => {
    const note = "No grade thresholds were published for June 2020, so we show your mark without a grade."
    for (const variant of ["dark", "light"] as const) {
      const out = html(h(ResultHero, { result: r({ grade: null, gradeNote: note }), variant }))
      expect(out).toContain(note)
      expect(out).not.toContain("s1-gchip")
      expect(out).not.toContain("estimated")
      expect(html(h(ResultHero, { result: r(), variant }))).not.toContain("No grade thresholds")
    }
  })
  it("omits the delta when there is no previous paper", () => {
    expect(html(h(ResultHero, { result: r({ deltaVsLast: null }), variant: "dark" }))).not.toContain("vs last paper")
  })
  it("paints the chip from the grade scale, and from the dark fallback when the grade is not on it", () => {
    const chip = (grade: string) => html(h(ResultHero, { result: r({ grade }), variant: "dark" }))
    expect(chip("B")).toContain("background:var(--grade-b)")
    expect(chip(" a* ")).toContain("background:var(--grade-a-star)")
    expect(chip("Z")).toContain(`background:${UNKNOWN_GRADE_COLOUR}`)
    expect(chip("Z")).not.toContain("--color-outline")
    expect(chip("Z")).not.toContain("--md-outline")
  })
})

describe("NextStepCard", () => {
  it("renders the model's headline, body, primary action and both quiet links", () => {
    const out = html(card())
    expect(out).toContain("Win back Q8 and Q4(b) with a 10-minute algebra set.")
    expect(out).toContain("Those two answers hold 6 of your 19 lost marks.")
    expect(out).toContain("Practise algebra")
    expect(out).toContain("Today’s study session")
    expect(out).toContain("Mark another paper")
    expect(out).toContain('aria-labelledby="s1-next"')
    expect(out).toContain('id="s1-next"')
  })
  it("drops the primary action without a practice link and the plan link without a subject", () => {
    const step = { ...stepOf(), primary: { label: "Practise these", href: null }, studyPlanHref: null }
    const out = html(card({ step }))
    expect(out).not.toContain("Practise these")
    expect(out).not.toContain("Today’s study session")
    expect(out).toContain("Mark another paper")
  })
  it("shows exactly one Binny, popping on the hand-over frame and idling after", () => {
    const popping = html(card({ binnyPops: true }))
    expect(binnyCount(popping)).toBe(1)
    expect(popping).toContain('data-motion="pop"')
    expect(popping).toContain('data-pop="true"')
    const idle = html(card())
    expect(binnyCount(idle)).toBe(1)
    expect(idle).toContain('data-motion="idle"')
    expect(idle).not.toContain("data-pop")
  })
  it("keeps the slot's footprint while the reveal's flying Binny is on screen, so nothing shifts", () => {
    const out = html(card({ showBinny: false }))
    expect(binnyCount(out)).toBe(0)
    expect(out).toContain("s1-nx-binny")
  })
  it("uses the mood it is given", () => {
    expect(html(card({ binnyMood: "sad" }))).toContain('data-mood="sad"')
  })
  it("hides its actions from print", () => {
    expect((html(card()).match(/data-print="hide"/g) ?? []).length).toBeGreaterThanOrEqual(3)
  })
})

describe("state notes", () => {
  it("first paper: the starting line, no Binny, one action", () => {
    const out = html(h(FirstPaperNote, { onScan: noop }))
    expect(out).toContain("This is your starting line.")
    expect(out).toContain("Mark your next paper and Lemely shows how you’re moving, and which topics keep costing you marks.")
    expect(out).toContain("Mark another paper")
    expect(out).toContain('data-tone="first"')
    expect(binnyCount(out)).toBe(0)
    expect(out).toMatch(/<svg[^>]*aria-hidden="true"/)
  })
  it("full marks: one happy Binny, honest copy, share only when it can", () => {
    const out = html(h(FullMarksNote, { onScan: noop, showBinny: true }))
    expect(out).toContain("Nothing to win back on this one.")
    expect(out).toContain("Mark another paper to keep it going.")
    expect(binnyCount(out)).toBe(1)
    expect(out).toContain('data-mood="happy"')
    expect(out).not.toContain("Share result")
    expect(html(h(FullMarksNote, { onScan: noop, onShare: noop, showBinny: true }))).toContain("Share result")
  })
  it("full marks: holds Binny's place while the flying Binny is out", () => {
    const out = html(h(FullMarksNote, { onScan: noop, showBinny: false }))
    expect(binnyCount(out)).toBe(0)
    expect(out).toContain("size-14")
  })
  it("never promises a paper it cannot know about", () => {
    expect(html(h(FullMarksNote, { onScan: noop, showBinny: true }))).not.toMatch(/Paper 4/)
  })
  it("no detail: says so plainly", () => {
    const out = html(h(NoDetailNote))
    expect(out).toContain("No per-question detail for this paper")
    expect(out).toContain("Per-question detail is only kept for papers marked in Lemely.")
  })
})

describe("page states", () => {
  it("loading: a labelled busy region shaped like the page", () => {
    const out = html(h(ResultSkeleton))
    expect(out).toContain('role="status"')
    expect(out).toContain('aria-busy="true"')
    expect(out).toContain('aria-label="Loading your result"')
    expect((out.match(/s1-skel /g) ?? []).length).toBe(5)
  })
  it("error: names the problem from the load failure, offers retry and a way out", () => {
    const err = new ApiError(0, "Failed to fetch")
    const out = html(h(ResultError, { error: err, onRetry: noop, onBack: noop }))
    expect(out).toContain('role="alert"')
    expect(out).toContain("Couldn’t load your result.")
    expect(out).toContain(studentLoadFailureMessage(err).replace(/'/g, "&#x27;"))
    expect(out).toContain("Try again")
    expect(out).toContain("Back to overview")
  })
  it("error: a non-API failure never leaks its raw message", () => {
    const out = html(h(ResultError, { error: new Error("TypeError: x is undefined"), onRetry: noop, onBack: noop }))
    expect(out).not.toContain("TypeError")
  })
  it("not found: the old address-level copy with both exits, and no kicker", () => {
    const out = html(h(ResultNotFound, { onCorrect: noop, onBack: noop }))
    expect(out).toContain("No paper recorded at this address")
    expect(out).toContain("Correct a paper")
    expect(out).toContain("Back to overview")
    expect(out).not.toMatch(/>Empty</)
  })
})

describe("what each control does", () => {
  const spies = () => ({ onPractise: vi.fn(), onPlan: vi.fn(), onScan: vi.fn(), onShare: vi.fn(), onRetry: vi.fn(), onBack: vi.fn(), onCorrect: vi.fn() })

  it("error: Try again retries, Back to overview leaves", () => {
    for (const [label, expected] of [["Try again", "onRetry"], ["Back to overview", "onBack"]] as const) {
      const s = spies()
      pressing(ResultError({ error: new Error("x"), onRetry: s.onRetry, onBack: s.onBack }), label, s, expected)
    }
  })
  it("not found: Correct a paper goes to correction, Back to overview leaves", () => {
    for (const [label, expected] of [["Correct a paper", "onCorrect"], ["Back to overview", "onBack"]] as const) {
      const s = spies()
      pressing(ResultNotFound({ onCorrect: s.onCorrect, onBack: s.onBack }), label, s, expected)
    }
  })
  it("next step: practise, today's session and mark another each reach their own handler", () => {
    for (const [label, expected] of [["Practise algebra", "onPractise"], ["Today’s study session", "onPlan"], ["Mark another paper", "onScan"]] as const) {
      const s = spies()
      pressing(NextStepCard({ step: stepOf(), binnyMood: "wink", binnyPops: false, showBinny: true, onPractise: s.onPractise, onPlan: s.onPlan, onScan: s.onScan }), label, s, expected)
    }
  })
  it("title row: Share result shares", () => {
    const s = spies()
    pressing(ResultTitleRow({ title: "Mathematics", meta: "", onShare: s.onShare }), "Share result", s, "onShare")
  })
  it("full marks: Mark another paper scans, Share result shares", () => {
    for (const [label, expected] of [["Mark another paper", "onScan"], ["Share result", "onShare"]] as const) {
      const s = spies()
      pressing(FullMarksNote({ onScan: s.onScan, onShare: s.onShare, showBinny: true }), label, s, expected)
    }
  })
  it("first paper: Mark another paper scans", () => {
    const s = spies()
    pressing(FirstPaperNote({ onScan: s.onScan }), "Mark another paper", s, "onScan")
  })
})

describe("rules that bind this screen", () => {
  const everything = () => [
    html(h(ResultTitleRow, { title: "Mathematics", meta: "0580/42", onShare: noop })),
    html(h(ResultHero, { result: r({ boundaryEstimated: true }), variant: "dark", chip: { label: "Full marks", tone: "ok" } })),
    html(card()),
    html(h(FirstPaperNote, { onScan: noop })),
    html(h(FullMarksNote, { onScan: noop, onShare: noop, showBinny: true })),
    html(h(NoDetailNote)),
    html(h(ResultSkeleton)),
    html(h(ResultError, { error: new Error("x"), onRetry: noop, onBack: noop })),
    html(h(ResultNotFound, { onCorrect: noop, onBack: noop })),
  ]
  it("has no exclamation mark in any copy", () => {
    for (const out of everything()) expect(out.replace(/<[^>]*>/g, "")).not.toContain("!")
  })
  it("never puts two Binnys on one card or note", () => {
    for (const out of everything()) expect(binnyCount(out)).toBeLessThanOrEqual(1)
  })
  it("keeps every radius, display size and mono size in result.css, not in utility literals", () => {
    for (const file of ["ResultTitleRow", "ResultHero", "NextStepCard", "FirstPaperNote", "FullMarksNote", "NoDetailNote", "ResultStates"]) {
      const source = readFileSync(join(DIR, `${file}.tsx`), "utf8")
      expect(source, file).not.toMatch(/rounded-\[|text-\[\d|h-\[\d|w-\[\d/)
      expect(source, file).toMatch(/Hallmark · pre-emit critique: P[3-5] H[3-5] E[3-5] S[3-5] R[3-5] V[3-5]/)
    }
  })
  it("declares no custom properties and no gold", () => {
    expect(CSS).not.toMatch(/:root/)
    expect(CSS).not.toMatch(/gold/i)
  })
  it("paints the scrollbar gutter the overlay's colour for every phase, so no light strip shows beside it", () => {
    expect(CSS).toMatch(/html:has\(\.s1-ov\)\s*\{\s*background:\s*var\(--color-primary-container\)/)
    expect(CSS).toMatch(/html:has\(\.s1-ov\[data-phase="hold"\]\)\s*\{\s*background:\s*var\(--color-inverse-surface\)/)
    expect(CSS).toMatch(/html\[data-theme="dark"\]:has\(\.s1-ov\[data-phase="hold"\]\)\s*\{\s*background:\s*var\(--color-surface\)/)
    expect(CSS).toMatch(/html:has\(\.s1-ov\[data-tier="d"\]/)
    expect(CSS).toMatch(/html:has\(\.s1-ov\[data-phase="out"\]\)/)
  })
  it("never draws overlay text in an inverse-on-surface colour, which turns dark on the dark night", () => {
    const source = readFileSync(join(DIR, "RevealOverlay.tsx"), "utf8")
    expect(source).not.toMatch(/inverse-on-surface/)
  })
  it("honours reduced motion for the skeleton pulse and the rise", () => {
    const block = CSS.slice(CSS.indexOf("@media (prefers-reduced-motion: reduce)"))
    expect(block).toMatch(/\.s1-skel\s*\{\s*animation:\s*none/)
    expect(block).toMatch(/\.s1-rise\s*\{\s*transition:\s*none/)
  })
  it("carries the mock's values for the hero, the card and the notes", () => {
    expect(CSS).toMatch(/\.s1-hero\s*\{[^}]*border-radius:\s*32px/)
    expect(CSS).toMatch(/\.s1-score\s*\{[^}]*font:\s*800 88px\/0\.9/)
    expect(CSS).toMatch(/\.s1-nx\s*\{[^}]*border-radius:\s*24px[^}]*padding:\s*18px/)
    expect(CSS).toMatch(/\.s1-nx-binny\s*\{[^}]*width:\s*72px;\s*height:\s*79px/)
    expect(CSS).toMatch(/\.s1-nx-more\s*\{[^}]*min-height:\s*44px/)
    expect(CSS).toMatch(/\.s1-ic\s*\{[^}]*width:\s*44px[^}]*height:\s*44px/)
    expect(CSS).toMatch(/@keyframes s1-skp/)
  })
  it("gives every control a visible keyboard focus ring", () => {
    expect(CSS).toMatch(/\.s1-ic:focus-visible/)
    expect(CSS).toMatch(/\.s1-nx-more:focus-visible/)
  })
})
