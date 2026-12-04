import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it } from "vitest"
import { GradeChip } from "@/portals/teacher/papers/components/GradeChip"
import { Spread } from "@/portals/teacher/papers/components/Spread"
import { StudentRows } from "@/portals/teacher/papers/components/StudentRows"
import { fullMarksNote, type StudentRowModel } from "@/portals/teacher/papers/papersViewModel"

const row = (delta: StudentRowModel["delta"]): StudentRowModel => ({
  studentId: "s1",
  attemptId: "a1",
  name: "Layla",
  initials: "L",
  marks: 29,
  outOf: 40,
  grade: "B",
  delta,
  unshared: false,
})

const renderRows = (delta: StudentRowModel["delta"]): string =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: new QueryClient() },
      createElement(
        MemoryRouter,
        null,
        createElement(StudentRows, { rows: [row(delta)], classId: "c1", examKey: "e1", onOpen: () => undefined }),
      ),
    ),
  )

describe("grade chip in right-to-left pages", () => {
  it("isolates the letter so A* never renders as *A", () => {
    expect(renderToStaticMarkup(createElement(GradeChip, { grade: "A*" }))).toContain('dir="ltr"')
  })
})

describe("score delta in right-to-left pages", () => {
  it("isolates the text inside the box, so the signed text keeps its sign on the left", () => {
    expect(renderRows({ text: "+13%", tone: "up" })).toContain('<bdi dir="ltr">+13%</bdi>')
  })

  it("leaves the fixed-width box without a forced direction, so it aligns to the page's start", () => {
    const html = renderRows({ text: "+13%", tone: "up" })
    const box = html.match(/<span class="[^"]*\bw-12\b[^"]*"[^>]*>/)
    expect(box).not.toBeNull()
    expect(box?.[0]).not.toContain("dir=")
  })
})

describe("grade histogram in right-to-left pages", () => {
  it("isolates each letter under its column", () => {
    const html = renderToStaticMarkup(
      createElement(Spread, {
        average: 72,
        caption: "average",
        columns: [{ grade: "A*", count: 2, heightPct: 40, className: "x" }],
      } as never),
    )
    expect(html).toMatch(/dir="ltr"[^>]*>A\*/)
  })
})

describe("full-marks note", () => {
  it("is singular for one question and plural otherwise", () => {
    expect(fullMarksNote(1)).toBe("+ 1 question with full marks")
    expect(fullMarksNote(3)).toBe("+ 3 questions with full marks")
  })
})
