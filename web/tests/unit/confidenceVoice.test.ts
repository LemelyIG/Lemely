import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ConfidenceIndicator, ConfidenceIndicatorSummary } from "@/components/ui/confidence-indicator"

describe("confidence copy keeps the student's voice by default", () => {
  it("summary and chip say your teacher unless told otherwise", () => {
    const summary = renderToStaticMarkup(createElement(ConfidenceIndicatorSummary, { confident: 1, uncertain: 1, needsReview: 0 }))
    expect(summary).toContain("flagged for your teacher")
    const chip = renderToStaticMarkup(createElement(ConfidenceIndicator, { tier: "uncertain" }))
    expect(chip).toContain("your teacher may take a look")
  })
  it("parent voice says their teacher", () => {
    const summary = renderToStaticMarkup(createElement(ConfidenceIndicatorSummary, { confident: 1, uncertain: 1, needsReview: 0, voice: "parent" }))
    expect(summary).toContain("flagged for their teacher")
    expect(summary).not.toContain("your teacher")
    const chip = renderToStaticMarkup(createElement(ConfidenceIndicator, { tier: "uncertain", voice: "parent" }))
    expect(chip).toContain("their teacher may take a look")
  })
})
