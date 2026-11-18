import { readFileSync } from "node:fs"
import { join } from "node:path"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it, vi } from "vitest"
import { oklchToSrgb, readTokenBlock } from "../../vite/brandTokens"
import { createFocusHandoff } from "@/portals/teacher/papers/components/focusHandoff"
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
  render(createElement(StudentRows, { rows: list, classId: "c1", onOpen: () => {}, showUnshare }))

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
    h.request("a1", "reshare")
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
    h.request("a1", "open")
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
    h.request("a1", "reshare")
    const moved = el({ some: "other control" })
    h.claim("a1", "reshare")(moved)
    expect(moved.focus).not.toHaveBeenCalled()
    const later = el()
    h.claim("a1", "reshare")(later)
    expect(later.focus).not.toHaveBeenCalled()
  })

  it("treats a null activeElement like <body> (focus dropped)", () => {
    const h = createFocusHandoff()
    h.request("a1", "open")
    const dropped = el(null)
    h.claim("a1", "open")(dropped)
    expect(dropped.focus).toHaveBeenCalledTimes(1)
  })

  it("ignores the null a ref reports on unmount, and cancel() drops a pending request", () => {
    const h = createFocusHandoff()
    h.request("a1", "open")
    expect(() => h.claim("a1", "open")(null)).not.toThrow()
    h.cancel()
    const open = el()
    h.claim("a1", "open")(open)
    expect(open.focus).not.toHaveBeenCalled()
  })

  it("a newer request replaces an older one", () => {
    const h = createFocusHandoff()
    h.request("a1", "reshare")
    h.request("a2", "open")
    const first = el()
    const second = el()
    h.claim("a1", "reshare")(first)
    h.claim("a2", "open")(second)
    expect(first.focus).not.toHaveBeenCalled()
    expect(second.focus).toHaveBeenCalledTimes(1)
  })
})

describe("StudentRows wires the focus handoff through refs", () => {
  const src = source("StudentRows.tsx")

  it("moves focus with refs, not a DOM query or a timer", () => {
    expect(src).not.toMatch(/querySelector|getElementById|setTimeout|requestAnimationFrame|setInterval/)
  })

  it("asks for Reshare after an Unshare succeeds", () => {
    const body = functionBody(src, "Unshare")
    expect(body).toMatch(/onSuccess:\s*\(\)\s*=>\s*\{[^}]*handoff\.request\(row\.attemptId,\s*"reshare"\)/)
  })

  it("asks for the row button after a Reshare succeeds", () => {
    const body = functionBody(src, "Reshare")
    expect(body).toMatch(/onSuccess:[^]*handoff\.request\(row\.attemptId,\s*"open"\)/)
  })

  it("attaches the claim ref to the Reshare button and to the open row's button", () => {
    expect(functionBody(src, "Reshare")).toMatch(/ref=\{handoff\.claim\(row\.attemptId,\s*"reshare"\)\}/)
    expect(src).toMatch(/ref=\{handoff\.claim\(row\.attemptId,\s*"open"\)\}/)
  })
})
