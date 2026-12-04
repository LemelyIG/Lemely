import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { gradeTextClass } from "@/portals/parent/screens/subject/gradeTone"
import { PaperToggle } from "@/portals/parent/screens/subject/PaperToggle"
import { SubjectSummary } from "@/portals/parent/screens/subject/SubjectSummary"

const noop = () => {}

describe("parent subject parts", () => {
  it("colours a grade letter and falls back for an unknown one", () => {
    expect(gradeTextClass("A*")).toBe("text-grade-a-star")
    expect(gradeTextClass("C")).toBe("text-grade-c-shell")
    expect(gradeTextClass("?")).toBe("text-on-surface-variant")
  })

  it("renders no toggle for a single paper and labelled pressed buttons for two", () => {
    const one = renderToStaticMarkup(h(PaperToggle, { tabs: [{ paperNumber: 4, label: "Paper 4" }], value: 4, onChange: noop }))
    expect(one).toBe("")
    const two = renderToStaticMarkup(
      h(PaperToggle, {
        tabs: [
          { paperNumber: 4, label: "Paper 4" },
          { paperNumber: 2, label: "Paper 2" },
        ],
        value: 2,
        onChange: noop,
      }),
    )
    expect(two).toContain('role="group" aria-label="Choose a paper"')
    expect(two).toMatch(/<button[^>]*aria-pressed="false"[^>]*>Paper 4<\/button>/)
    expect(two).toMatch(/<button[^>]*aria-pressed="true"[^>]*>Paper 2<\/button>/)
  })

  it("omits Target when the child has none", () => {
    const html = renderToStaticMarkup(h(SubjectSummary, { line: { predicted: "A", target: null, papers: "7 papers" } }))
    expect(html).toContain("Predicted")
    expect(html).not.toContain("Target")
    expect(html).toContain("7 papers")
  })
})
