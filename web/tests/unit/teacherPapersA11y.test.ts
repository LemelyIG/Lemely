import { readFileSync } from "node:fs"
import { join } from "node:path"
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it, vi } from "vitest"
import { oklchToSrgb, readTokenBlock } from "../../vite/brandTokens"
import { classExamKeys } from "@/lib/classExamApi"
import {
  armHandoff,
  cancelOnUnmount,
  createFocusHandoff,
  fetchFingerprint,
  fetchSettled,
  refetching,
  settleOnIdle,
  subscribeToExamFetches,
} from "@/portals/teacher/papers/components/focusHandoff"
import { GhostExamTiles } from "@/portals/teacher/papers/components/GhostExamTiles"
import { StudentRows } from "@/portals/teacher/papers/components/StudentRows"
import type { StudentRowModel } from "@/portals/teacher/papers/papersViewModel"
import { functionBody, stripComments } from "./support/jsxSource"

/*
 * Review findings on the teacher papers building blocks (Task 8 fix pass):
 *
 *   1. an unshared row dimmed its marks, grade chip and delta with `opacity-50`;
 *      only the marks were meant to read as dimmed,
 *   2. that opacity put real text under WCAG AA (name and marks 3.54:1, the
 *      "/outOf" 2.21:1, light theme),
 *   3. the ghost tiles dimmed real copy under `opacity-70/75`, and the first-run
 *      line sat inside `aria-hidden`,
 *   4. after Unshare or Reshare succeeded the focused control unmounted and focus
 *      fell to `<body>`.
 *
 * This suite runs in Node with no DOM (D3.20), so (4) is covered as the
 * ref-based `createFocusHandoff` helper plus a check that the rows wire it, and
 * (1)-(3) as rendered markup plus a contrast figure computed from the real
 * tokens in index.css.
 */

const ROOT = join(import.meta.dirname, "..", "..")
const COMPONENTS = "src/portals/teacher/papers/components"
const source = (file: string) => stripComments(readFileSync(join(ROOT, COMPONENTS, file), "utf8"))
const INDEX_CSS = readFileSync(join(ROOT, "src/index.css"), "utf8")

// ── markup helpers ───────────────────────────────────────────────────────────

/** The open tags enclosing the first text node that contains `needle`. */
function ancestorsOf(html: string, needle: string): string[] {
  const stack: { name: string; tag: string }[] = []
  for (const m of html.matchAll(/<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>|([^<]+)/g)) {
    const [whole, closing, name, , selfClosing, text] = m
    if (text !== undefined) {
      if (text.includes(needle)) return stack.map((s) => s.tag)
    } else if (closing) {
      const at = stack.map((s) => s.name).lastIndexOf(name)
      if (at !== -1) stack.length = at
    } else if (!selfClosing) {
      stack.push({ name, tag: whole })
    }
  }
  throw new Error(`text ${JSON.stringify(needle)} not found in the markup`)
}

/** A plain `opacity-N` utility. A variant such as Button's `disabled:opacity-50` is a state, not a fade. */
const PLAIN_OPACITY = /(?<![\w:-])opacity-/
const hasOpacity = (tags: string[]) => tags.some((t) => PLAIN_OPACITY.test(t))
const hasAriaHidden = (tags: string[]) => tags.some((t) => /aria-hidden/.test(t))

function render(node: Parameters<typeof renderToStaticMarkup>[0]): string {
  // The Unshare confirm modal reads the router (dialog history), so rows render inside one.
  return renderToStaticMarkup(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: new QueryClient() }, node)))
}

const row = (over: Partial<StudentRowModel>): StudentRowModel => ({
  studentId: "s1",
  attemptId: "a1",
  name: "Zed Quillfeather",
  initials: "ZQ",
  marks: 53,
  outOf: 90,
  grade: "B",
  delta: { text: "+7%", tone: "up" },
  unshared: false,
  ...over,
})

const rows = (list: StudentRowModel[], showUnshare = true) =>
  render(createElement(StudentRows, { rows: list, classId: "c1", examKey: "e1", onOpen: () => {}, showUnshare }))

// ── finding 2: the muted token is real, AA, in both themes ───────────────────

describe("the muted text token that replaces opacity on unshared rows", () => {
  const luminance = ([r, g, b]: number[]) => {
    const [lr, lg, lb] = [r, g, b].map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * lr + 0.7152 * lg + 0.0722 * lb
  }
  const ratio = (a: number[], b: number[]) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
    return (hi + 0.05) / (lo + 0.05)
  }
  const blocks = { light: readTokenBlock(INDEX_CSS, ":root"), dark: readTokenBlock(INDEX_CSS, ':root[data-theme="dark"]') }
  /** `readTokenBlock` returns the raw OKLCH triple; contrast needs gamma-encoded sRGB. */
  const tok = (theme: "light" | "dark", name: string) => {
    const v = blocks[theme].get(name)
    if (!v) throw new Error(`no ${name} in the ${theme} block`)
    return oklchToSrgb(...v)
  }

  for (const theme of ["light", "dark"] as const) {
    for (const ground of ["md-surface", "md-surface-container-high", "md-primary-container"]) {
      it(`on-surface-variant reads at 4.5:1 or better on ${ground} (${theme})`, () => {
        expect(ratio(tok(theme, "md-on-surface-variant"), tok(theme, ground))).toBeGreaterThanOrEqual(4.5)
      })
    }
  }

  it("the opacity it replaces really did fail (the reviewer's 2.21:1), so the figure is not vacuous", () => {
    // 50% of on-surface-variant over surface, blended on the gamma-encoded channels the way browsers do.
    const fg = tok("light", "md-on-surface-variant")
    const bg = tok("light", "md-surface")
    const blended = fg.map((v, i) => v * 0.5 + bg[i] * 0.5)
    expect(ratio(blended, bg)).toBeLessThan(2.3)
  })
})

// ── findings 1 + 2: unshared rows ────────────────────────────────────────────

describe("StudentRows: an unshared row", () => {
  const html = rows([row({ unshared: true })])

  it("uses no opacity anywhere (state is the Unshared chip plus a muted token, not a fade)", () => {
    expect(html).not.toMatch(PLAIN_OPACITY)
  })

  it("mutes the name, the marks and the avatar with on-surface-variant", () => {
    const name = ancestorsOf(html, "Zed Quillfeather").at(-1) ?? ""
    expect(name).toContain("text-on-surface-variant")
    const marks = ancestorsOf(html, "53").at(-1) ?? ""
    expect(marks).toContain("text-on-surface-variant")
    const initials = ancestorsOf(html, "ZQ").at(-1) ?? ""
    expect(initials).toContain("text-on-surface-variant")
  })

  it("keeps the Unshared chip as the state cue and offers Reshare", () => {
    expect(html).toContain("Unshared")
    expect(html).toContain("Reshare Zed Quillfeather’s paper with the class")
  })

  it("leaves the grade chip and the delta at full strength", () => {
    expect(hasOpacity(ancestorsOf(html, "+7"))).toBe(false)
    expect(hasOpacity(ancestorsOf(html, "B"))).toBe(false)
  })

  it("a shared row stays at full strength in the default ink", () => {
    const shared = rows([row({ unshared: false })])
    expect(shared).not.toMatch(PLAIN_OPACITY)
    expect(ancestorsOf(shared, "Zed Quillfeather").at(-1)).not.toContain("text-on-surface-variant")
    expect(ancestorsOf(shared, "53").at(-1)).not.toContain("text-on-surface-variant")
  })
})

// ── finding 3: ghost tiles ───────────────────────────────────────────────────

describe("GhostExamTiles", () => {
  it("first-run: the line is readable text, not hidden from screen readers and not faded", () => {
    const html = render(createElement(GhostExamTiles, { variant: "first-run", onMark: () => {} }))
    const tags = ancestorsOf(html, "Your exams will appear here")
    expect(hasAriaHidden(tags)).toBe(false)
    expect(hasOpacity(tags)).toBe(false)
    expect(tags.at(-1)).toContain("text-on-surface-variant")
  })

  it("first-run: the decorative tile outlines stay hidden from screen readers", () => {
    const html = render(createElement(GhostExamTiles, { variant: "first-run", onMark: () => {} }))
    expect((html.match(/aria-hidden="true"/g) ?? []).length).toBeGreaterThanOrEqual(1)
    expect(html).toMatch(/aria-hidden="true"[^>]*>(?:(?!<\/div>).)*<i /)
  })

  it("sparse: neither card fades its copy", () => {
    const html = render(createElement(GhostExamTiles, { variant: "sparse", onMark: () => {} }))
    expect(html).not.toMatch(PLAIN_OPACITY)
    for (const text of ["Your next paper", "Trends", "Mark a second paper", "After 3 papers"]) {
      expect(hasOpacity(ancestorsOf(html, text))).toBe(false)
    }
  })
})

// ── finding 4: focus after Unshare / Reshare ─────────────────────────────────

describe("createFocusHandoff", () => {
  const body = {}
  const el = (activeElement: unknown = body) => {
    const node = { focus: vi.fn(), ownerDocument: { activeElement, body } }
    return node as unknown as HTMLElement & { focus: ReturnType<typeof vi.fn> }
  }

  it("focuses the control that replaces the one that unmounted, once", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare", true)
    const reshare = el()
    h.claim("a1", "reshare")(reshare)
    h.claim("a1", "reshare")(reshare) // a re-render re-attaches the ref
    expect(reshare.focus).toHaveBeenCalledTimes(1)
  })

  it("does nothing without a request, so first paint never grabs focus", () => {
    const h = createFocusHandoff()
    const open = el()
    h.claim("a1", "open")(open)
    expect(open.focus).not.toHaveBeenCalled()
  })

  it("ignores other rows and the wrong control, and keeps waiting for the right one", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    const other = el()
    const wrong = el()
    const right = el()
    h.claim("a2", "open")(other)
    h.claim("a1", "reshare")(wrong)
    h.claim("a1", "open")(right)
    expect(other.focus).not.toHaveBeenCalled()
    expect(wrong.focus).not.toHaveBeenCalled()
    expect(right.focus).toHaveBeenCalledTimes(1)
  })

  it("does not steal focus the user has already moved elsewhere, and drops the request", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare", true)
    const moved = el({ some: "other control" })
    h.claim("a1", "reshare")(moved)
    expect(moved.focus).not.toHaveBeenCalled()
    const later = el()
    h.claim("a1", "reshare")(later)
    expect(later.focus).not.toHaveBeenCalled()
  })

  it("treats a null activeElement like <body> (focus dropped)", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    const dropped = el(null)
    h.claim("a1", "open")(dropped)
    expect(dropped.focus).toHaveBeenCalledTimes(1)
  })

  it("ignores the null a ref reports on unmount, and cancel() drops a pending request", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    expect(() => h.claim("a1", "open")(null)).not.toThrow()
    h.cancel()
    const open = el()
    h.claim("a1", "open")(open)
    expect(open.focus).not.toHaveBeenCalled()
  })

  it("a newer request replaces an older one", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare", true)
    h.request("a2", "open", true)
    const first = el()
    const second = el()
    h.claim("a1", "reshare")(first)
    h.claim("a2", "open")(second)
    expect(first.focus).not.toHaveBeenCalled()
    expect(second.focus).toHaveBeenCalledTimes(1)
  })

  // ── a request must not outlive the replacement it was waiting for ──────────

  it("cancel(attemptId) drops that row's request and leaves another row's alone", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    h.cancel("a2")
    const kept = el()
    h.claim("a1", "open")(kept)
    expect(kept.focus).toHaveBeenCalledTimes(1)

    h.request("a1", "open", true)
    h.cancel("a1")
    const dropped = el()
    h.claim("a1", "open")(dropped)
    expect(dropped.focus).not.toHaveBeenCalled()
  })

  it("is not armed when no refetch is in flight: nothing is coming to take the focus", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", false)
    const late = el()
    h.claim("a1", "open")(late)
    expect(late.focus).not.toHaveBeenCalled()
  })

  it("settled() drops a request the swap did not claim, so a later unrelated mount keeps focus off", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare", true)
    // The refetch landed (success with no swap, or a failure) and its commit has run: no replacement came.
    h.settled()
    const late = el()
    h.claim("a1", "reshare")(late)
    expect(late.focus).not.toHaveBeenCalled()
  })

  it("a swap's own commit claims in the ref phase, before the settle effect runs", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare", true)
    const reshare = el()
    h.claim("a1", "reshare")(reshare) // layout phase of the commit that carries the refetched data
    h.settled() // passive effect of that same commit
    expect(reshare.focus).toHaveBeenCalledTimes(1)
  })

  it("settled() with nothing pending does nothing", () => {
    const h = createFocusHandoff()
    expect(() => h.settled()).not.toThrow()
    const open = el()
    h.claim("a1", "open")(open)
    expect(open.focus).not.toHaveBeenCalled()
  })
})

// ── the exact exam query is what the handoff watches ─────────────────────────

describe("watching the exam query the rows come from", () => {
  // A real timer: react-query tells its listeners from a `setTimeout(0)` flush, which `setImmediate` can beat.
  const settled = () => new Promise<void>((resolve) => setTimeout(resolve, 5))
  const examKey = classExamKeys.exam("c1", "e1")
  const questionKey = classExamKeys.question("c1", "e1", "q1") // a descendant of examKey
  const listKey = classExamKeys.list("c1") // a sibling under the class prefix
  const ANALYTICS = ["teacher", "class", "c1", "analytics"] as const

  /** An observed query whose fetches are counted, so a stray extra fetch shows up. */
  function observed(client: QueryClient, key: readonly unknown[], fail = { on: false }) {
    const calls = { n: 0 }
    const observer = new QueryObserver(client, {
      queryKey: key,
      queryFn: async () => {
        calls.n += 1
        await settled()
        if (fail.on) throw new Error("boom")
        return { same: "data" }
      },
    })
    const unsubscribe = observer.subscribe(() => {})
    return { calls, observer, unsubscribe }
  }
  const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })

  it("refetching() is true only while that exact query, observed, is fetching", async () => {
    const client = newClient()
    const exam = observed(client, examKey)
    const question = observed(client, questionKey)
    const list = observed(client, listKey)
    await settled()
    await settled()
    expect(refetching(client, examKey)).toBe(false)

    // Siblings and descendants fetching is not the exam fetching.
    void question.observer.refetch()
    void list.observer.refetch()
    expect(refetching(client, examKey)).toBe(false)
    await settled()
    await settled()

    void exam.observer.refetch()
    expect(refetching(client, examKey)).toBe(true)
    await settled()
    await settled()
    expect(refetching(client, examKey)).toBe(false)
    exam.unsubscribe()
    question.unsubscribe()
    list.unsubscribe()
  })

  it("refetching() is false for a query nobody observes (inactive) or that does not exist", async () => {
    const client = newClient()
    expect(refetching(client, examKey)).toBe(false)
    const exam = observed(client, examKey)
    await settled()
    await settled()
    exam.unsubscribe() // the screen left: inactive from here on
    void client.invalidateQueries({ queryKey: ["teacher", "class", "c1"], refetchType: "all" })
    expect(refetching(client, examKey)).toBe(false)
    await settled()
  })

  it("the fingerprint ignores query siblings and descendants settling, success or failure", async () => {
    const client = newClient()
    const exam = observed(client, examKey)
    const failing = { on: true }
    const question = observed(client, questionKey, failing)
    const analytics = observed(client, ANALYTICS, failing)
    await settled()
    await settled()
    const before = fetchFingerprint(client, examKey)
    void question.observer.refetch()
    void analytics.observer.refetch()
    await settled()
    await settled()
    failing.on = false
    void question.observer.refetch()
    await settled()
    await settled()
    expect(fetchFingerprint(client, examKey)).toBe(before)
    exam.unsubscribe()
    question.unsubscribe()
    analytics.unsubscribe()
  })

  it("the fingerprint moves when the exam fetch settles, even if success returns identical data", async () => {
    const client = newClient()
    const fail = { on: false }
    const exam = observed(client, examKey, fail)
    await settled()
    await settled()
    const idle = fetchFingerprint(client, examKey)
    expect(idle.startsWith("idle:")).toBe(true)

    void exam.observer.refetch()
    expect(fetchFingerprint(client, examKey).startsWith("busy:")).toBe(true)
    await settled()
    await settled()
    const afterSame = fetchFingerprint(client, examKey)
    expect(afterSame.startsWith("idle:")).toBe(true)
    expect(afterSame).not.toBe(idle) // structural sharing kept the data object; the count still moved

    fail.on = true
    void exam.observer.refetch()
    await settled()
    await settled()
    const afterFail = fetchFingerprint(client, examKey)
    expect(afterFail.startsWith("idle:")).toBe(true)
    expect(afterFail).not.toBe(afterSame)
    exam.unsubscribe()
  })

  it("a settle is visible in the same instant the observer's own result shows the new data", async () => {
    // What makes the settle effect safe against React's commit: the fingerprint and the data the rows are
    // built from come from one query state, so a render that sees one sees the other. A promise would not.
    const client = newClient()
    let n = 0
    const observer = new QueryObserver(client, {
      queryKey: examKey,
      queryFn: async () => {
        n += 1
        await settled()
        return { n }
      },
    })
    const seen: string[] = []
    const unsubscribe = observer.subscribe(() => {})
    await observer.refetch()
    await settled()
    const stop = subscribeToExamFetches(client, examKey, () => {
      const data = observer.getCurrentResult().data as { n: number }
      seen.push(`${fetchFingerprint(client, examKey).split(":")[0]}:n=${data.n}`)
    })
    await observer.refetch()
    await settled()
    stop()
    unsubscribe()
    expect(seen.at(-1)).toBe("idle:n=2")
    // Never a moment where the fetch reads finished but the rows would still be the old data.
    expect(seen).not.toContain("idle:n=1")
  })

  it("subscribeToExamFetches() hears the exam query only, and stops when told", async () => {
    const client = newClient()
    const exam = observed(client, examKey)
    const question = observed(client, questionKey)
    await settled()
    await settled()
    const heard = vi.fn()
    const stop = subscribeToExamFetches(client, examKey, heard)
    void question.observer.refetch()
    await settled()
    await settled()
    expect(heard).not.toHaveBeenCalled()
    void exam.observer.refetch()
    await settled()
    await settled()
    expect(heard).toHaveBeenCalled()
    stop()
    heard.mockClear()
    void exam.observer.refetch()
    await settled()
    await settled()
    expect(heard).not.toHaveBeenCalled()
    exam.unsubscribe()
    question.unsubscribe()
  })

  it("watching starts no fetch of its own", async () => {
    const client = newClient()
    const exam = observed(client, examKey)
    const question = observed(client, questionKey)
    await settled()
    await settled()
    const baseline = { exam: exam.calls.n, question: question.calls.n }
    const stop = subscribeToExamFetches(client, examKey, () => {})
    for (let i = 0; i < 5; i++) {
      refetching(client, examKey)
      fetchFingerprint(client, examKey)
    }
    await settled()
    await settled()
    stop()
    expect(exam.calls.n).toBe(baseline.exam)
    expect(question.calls.n).toBe(baseline.question)
    exam.unsubscribe()
    question.unsubscribe()
  })
})

/*
 * What StudentRows runs around `createFocusHandoff`, as the pure helpers it calls: arm a request when the exam
 * query is mid-refetch, settle on the fetch's end, cancel when the requesting control unmounts. They were
 * inline effects that only a source pattern could check; run here against a real QueryClient and observer, so
 * inverting the settle condition, arming unconditionally, or a cancel that does nothing turns a test red.
 */
describe("the handoff's glue, run for real", () => {
  const settled = () => new Promise<void>((resolve) => setTimeout(resolve, 5))
  const tick = () => new Promise<void>((resolve) => setTimeout(resolve, 0))
  const examKey = classExamKeys.exam("c1", "e1")
  const body = {}
  const el = () => {
    const node = { focus: vi.fn(), ownerDocument: { activeElement: body, body } }
    return node as unknown as HTMLElement & { focus: ReturnType<typeof vi.fn> }
  }
  async function observedExam() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const observer = new QueryObserver(client, {
      queryKey: examKey,
      queryFn: async () => {
        await settled()
        return { same: "data" }
      },
    })
    const unsubscribe = observer.subscribe(() => {})
    await settled()
    await settled()
    return { client, observer, unsubscribe }
  }

  it("fetchSettled reads the fingerprint: idle is settled, busy is not", async () => {
    const { client, observer, unsubscribe } = await observedExam()
    expect(fetchSettled(fetchFingerprint(client, examKey))).toBe(true)
    void observer.refetch()
    expect(fetchSettled(fetchFingerprint(client, examKey))).toBe(false)
    await settled()
    await settled()
    expect(fetchSettled(fetchFingerprint(client, examKey))).toBe(true)
    unsubscribe()
  })

  it("settleOnIdle keeps a request while the fetch is busy and drops it once the fetch is idle", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    settleOnIdle(h, "busy:1:0")
    const swap = el()
    h.claim("a1", "open")(swap)
    expect(swap.focus).toHaveBeenCalledTimes(1)

    h.request("a1", "open", true)
    settleOnIdle(h, "idle:2:0")
    const late = el()
    h.claim("a1", "open")(late)
    expect(late.focus).not.toHaveBeenCalled()
  })

  it("armHandoff arms only while the exact exam query is refetching", async () => {
    const { client, observer, unsubscribe } = await observedExam()
    const h = createFocusHandoff()
    armHandoff(h, client, examKey, "a1", "open")
    const idle = el()
    h.claim("a1", "open")(idle)
    expect(idle.focus).not.toHaveBeenCalled()

    void observer.refetch()
    armHandoff(h, client, examKey, "a1", "open")
    const busy = el()
    h.claim("a1", "open")(busy)
    expect(busy.focus).toHaveBeenCalledTimes(1)
    await settled()
    await settled()
    unsubscribe()
  })

  it("a request armed mid-refetch survives the fetch starting and is dropped when it ends", async () => {
    const { client, observer, unsubscribe } = await observedExam()
    const h = createFocusHandoff()
    const stop = subscribeToExamFetches(client, examKey, () => settleOnIdle(h, fetchFingerprint(client, examKey)))

    void observer.refetch()
    armHandoff(h, client, examKey, "a1", "reshare")
    await tick() // the busy notification has been delivered: it must not settle anything
    const duringFetch = el()
    h.claim("a1", "reshare")(duringFetch)
    expect(duringFetch.focus).toHaveBeenCalledTimes(1)

    void observer.refetch()
    armHandoff(h, client, examKey, "a1", "reshare")
    await settled()
    await settled() // the fetch ended with no swap: nothing claimed it
    const afterFetch = el()
    h.claim("a1", "reshare")(afterFetch)
    expect(afterFetch.focus).not.toHaveBeenCalled()
    stop()
    unsubscribe()
  })

  it("cancelOnUnmount cancels its own row's request when the cleanup runs, not before, and not another row's", () => {
    const h = createFocusHandoff()
    h.request("a1", "open", true)
    const cleanup = cancelOnUnmount(h, "a1")
    const early = el()
    h.claim("a1", "open")(early)
    expect(early.focus).toHaveBeenCalledTimes(1) // registering the effect cancelled nothing

    h.request("a1", "open", true)
    cancelOnUnmount(h, "a2")()
    const otherRow = el()
    h.claim("a1", "open")(otherRow)
    expect(otherRow.focus).toHaveBeenCalledTimes(1) // another row unmounting leaves it alone

    h.request("a1", "open", true)
    cleanup()
    const dropped = el()
    h.claim("a1", "open")(dropped)
    expect(dropped.focus).not.toHaveBeenCalled()
  })
})

describe("StudentRows wires the focus handoff through refs", () => {
  const src = source("StudentRows.tsx")

  it("moves focus with refs, not a DOM query or a timer", () => {
    expect(src).not.toMatch(/querySelector|getElementById|setTimeout|requestAnimationFrame|setInterval/)
  })

  it("asks for Reshare after an Unshare succeeds", () => {
    const body = functionBody(src, "Unshare")
    expect(body).toMatch(/onSuccess:\s*\(\)\s*=>\s*\{[^}]*armHandoff\(handoff,\s*queryClient,\s*examQueryKey,\s*row\.attemptId,\s*"reshare"\)/)
  })

  it("asks for the row button after a Reshare succeeds", () => {
    const body = functionBody(src, "Reshare")
    expect(body).toMatch(/onSuccess:[^]*armHandoff\(handoff,\s*queryClient,\s*examQueryKey,\s*row\.attemptId,\s*"open"\)/)
  })

  it("arms every request through armHandoff, which checks the exam query is mid-refetch, never with a bare request()", () => {
    expect(src).not.toMatch(/handoff\.request\(/)
    expect(functionBody(src, "Unshare")).toMatch(/armHandoff\(handoff,\s*queryClient,\s*examQueryKey,/)
    expect(functionBody(src, "Reshare")).toMatch(/armHandoff\(handoff,\s*queryClient,\s*examQueryKey,/)
  })

  it("watches the exact exam key, not the class prefix its siblings share", () => {
    expect(src).toMatch(/classExamKeys\.exam\(classId,\s*examKey\)/)
    expect(src).not.toMatch(/\["teacher",\s*"class"/)
  })

  it("settles the handoff from a commit effect keyed on the exam fetch, never from a promise", () => {
    const body = functionBody(src, "StudentRows")
    expect(body).toMatch(/useSyncExternalStore\(/)
    expect(body).toMatch(/useEffect\([^]*settleOnIdle\(handoff,\s*fingerprint\)[^]*\[[^\]]*fingerprint[^\]]*\]/)
    expect(src).not.toMatch(/handoff\.settled\(/) // the condition lives in settleOnIdle, which is run above
    expect(src).not.toMatch(/\.then\(|\.catch\(|await /)
  })

  it("starts no fetch of its own: it observes the refetch the mutation hooks already started", () => {
    expect(src).not.toMatch(/invalidateQueries|refetchQueries|fetchQuery|\.refetch\(|prefetchQuery/)
    expect(source("focusHandoff.ts")).not.toMatch(/invalidateQueries|refetchQueries|fetchQuery|\.refetch\(|prefetchQuery|\.fetch\(/)
  })

  it("cancels its own request when the control unmounts without a replacement", () => {
    for (const name of ["Unshare", "Reshare"]) {
      expect(functionBody(src, name)).toMatch(/useEffect\(\(\)\s*=>\s*cancelOnUnmount\(handoff,\s*row\.attemptId\)/)
    }
  })

  it("attaches the claim ref to the Reshare button and to the open row's button", () => {
    expect(functionBody(src, "Reshare")).toMatch(/ref=\{handoff\.claim\(row\.attemptId,\s*"reshare"\)\}/)
    expect(src).toMatch(/ref=\{handoff\.claim\(row\.attemptId,\s*"open"\)\}/)
  })
})
