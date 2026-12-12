import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { CheckPaper } from "@/components/scan/CheckPaper"
import { confirmControl } from "@/lib/marking/viewModel"
import type { DetectResult } from "@/lib/markingTypes"

const noop = (): void => undefined
const detect = {
  schemeSource: "official",
  paper: { subjectCode: "0580", subjectName: "Mathematics", paperNumber: 2, variant: 1, sessionMonth: "May/June", sessionYear: 2023, code: "0580/21/M/J/23", expectedPages: 8 },
} as unknown as DetectResult

function check(over: Partial<Parameters<typeof CheckPaper>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(CheckPaper, {
      detect, detecting: false, detectFailed: false, pageCount: 5, thumbs: [], emailVerified: true, starting: false, schemePending: false,
      canAddPages: true, onRetryDetect: noop, onConfirm: noop, onChange: noop, onUploadScheme: noop, onBack: noop, onDownload: noop,
      ...over,
    }),
  )
}

describe("Check your paper with missing pages", () => {
  it("offers two clear choices: add the pages, or mark without them", () => {
    const out = check()
    expect(out).toContain("3 pages are missing from this scan.")
    expect(out).toContain("Add missing pages")
    expect(out).toContain("Mark without them")
  })

  it("is honest about what marking without them costs", () => {
    expect(check()).toContain("Questions on those pages won’t be marked.")
  })

  it("keeps the old single-button path when nothing is missing", () => {
    const out = check({ pageCount: 8 })
    expect(out).toContain("Yes, mark it")
    expect(out).not.toContain("Mark without them")
    expect(out).not.toContain("Add missing pages")
  })

  it("a PDF cannot take extra pages, so the way back asks for a complete file", () => {
    const out = check({ canAddPages: false })
    expect(out).toContain("Choose a complete file")
    expect(out).not.toContain("Add missing pages")
    expect(out).toContain("Mark without them")
  })

  it("keeps the confirm gating on the continue action", () => {
    const off = (over: Partial<Parameters<typeof CheckPaper>[0]>): string => check(over).match(/<button[^>]*>Mark without them<\/button>|<button[^>]*>Adding your mark scheme…<\/button>/)?.[0] ?? ""
    expect(off({ emailVerified: false })).toContain('disabled=""')
    expect(off({ starting: true })).toContain('disabled=""')
    expect(off({ schemePending: true })).toContain('disabled=""')
    expect(off({})).not.toContain('disabled=""')
  })
})

describe("confirmControl", () => {
  const base = { canConfirm: true, detecting: false, starting: false, emailVerified: true, schemePending: false }

  it("relabels the continue action when pages are missing", () => {
    expect(confirmControl({ ...base, missingPages: 2 }).label).toBe("Mark without them")
    expect(confirmControl(base).label).toBe("Yes, mark it")
  })

  it("never lets missing pages bypass the gates", () => {
    expect(confirmControl({ ...base, missingPages: 2, emailVerified: false }).disabled).toBe(true)
    expect(confirmControl({ ...base, missingPages: 2, schemePending: true }).disabled).toBe(true)
    expect(confirmControl({ ...base, missingPages: 2, detecting: true }).disabled).toBe(true)
  })

  it("a pending scheme still reads as pending", () => {
    expect(confirmControl({ ...base, missingPages: 2, schemePending: true }).label).toBe("Adding your mark scheme…")
  })
})
