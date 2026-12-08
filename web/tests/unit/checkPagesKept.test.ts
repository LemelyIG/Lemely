import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { CheckPages } from "@/components/scan/CheckPages"
import { CheckPaper } from "@/components/scan/CheckPaper"
import { PageTiles } from "@/components/scan/MarkingBoard"
import type { PaperPickerProps } from "@/components/scan/PaperPicker"
import type { DetectResult } from "@/lib/markingTypes"

const noop = (): void => undefined
const PAPER: DetectResult = {
  schemeSource: "official",
  paper: { subjectCode: "0625", subjectName: "Physics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2023, code: "0625/42", expectedPages: 9 },
}
const thumbs = Array.from({ length: 9 }, (_, i) => `blob:${i + 1}`)
const picker: PaperPickerProps = { subjects: [{ code: "0625", name: "Physics", papers: [{ number: 4 }] }], initial: null, onChosen: noop, onCancel: noop, pending: false, error: null }

function check(over: Partial<Parameters<typeof CheckPaper>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(CheckPaper, {
      detect: PAPER, detecting: false, detectFailed: false, pageCount: 9, thumbs, emailVerified: true, starting: false, schemePending: false,
      onRetryDetect: noop, onConfirm: noop, onChange: noop, onUploadScheme: noop, onReviewOrder: noop, onBack: noop, onDownload: noop, ...over,
    }),
  )
}
const count = (html: string, re: RegExp): number => html.match(re)?.length ?? 0

describe("the check screen shows every page", () => {
  it("lists all the pages once, in order, in place of the three-page fan", () => {
    const html = check()
    expect(count(html, /<section aria-label="Your pages"/g)).toBe(1)
    expect(count(html, /<img /g)).toBe(9)
    expect(html).not.toContain("-rotate-4")
    expect(html).toContain("Review order")
  })

  it("rings and tags the pages added since the first check, and says which in words", () => {
    const html = check({ fresh: [5, 8, 9] })
    expect(html).toContain("3 new")
    expect(count(html, />New<\/span>/g)).toBe(3)
    expect(html).toContain("New pages: 5, 8 and 9.")
    expect(html).toContain("New pages stay marked until you tap Yes, mark it.")
  })

  it("has no New marks when nothing was added", () => {
    const html = check()
    expect(html).not.toContain(">New<")
    expect(html).not.toContain("new</span>")
  })

  it("keeps the pages on screen when there is no mark scheme, so Upload keeps them", () => {
    const html = check({ detect: { ...PAPER, schemeSource: "none" } })
    expect(html).toContain("Upload mark scheme")
    expect(count(html, /<img /g)).toBe(9)
  })

  it("offers Review order only when there are pages to order (not for a file)", () => {
    expect(check({ onReviewOrder: undefined })).not.toContain("Review order")
  })

  it("keeps a missing page's place in the grid", () => {
    const html = check({ pageCount: 6, thumbs: thumbs.slice(0, 6) })
    expect(count(html, /border-dashed/g)).toBe(3)
  })
})

describe("Change paper, in place", () => {
  it("turns the paper card into the picker and keeps the pages", () => {
    const html = check({ picker, fresh: [5, 8, 9] })
    expect(html).toContain("Choose your paper")
    expect(html).toContain('id="paper-picker"')
    expect(html).toContain("Use this paper")
    expect(html).toContain("Cancel")
    expect(html).toContain("Your 9 pages stay with this scan.")
    expect(html).toContain("9 pages · kept")
    // The card, the question and the buttons of the check are gone while choosing; the pages are not.
    expect(html).not.toContain("0625/42")
    expect(html).not.toContain("Yes, mark it")
    expect(html).not.toContain("No, change it")
    expect(count(html, /<img /g)).toBeGreaterThanOrEqual(9)
    expect(html).not.toContain(">New<")
  })

  it("opens nothing on top: no dialog and no sheet", () => {
    const html = check({ picker })
    expect(html).not.toContain('role="dialog"')
    expect(html).not.toContain("data-slot=\"sheet")
  })

  it("keeps the picker's lists themed, never the browser's", () => {
    const html = check({ picker })
    expect(html).not.toContain("<select")
    expect(html).toContain('aria-haspopup="listbox"')
  })

  it("flashes the card once the paper is changed, with a new key each time", () => {
    expect(check({ paperFlash: 0 })).toContain("lm-in")
  })
})

describe("the page tiles", () => {
  const tiles = (fresh?: ReadonlySet<number>, dense = false): string =>
    renderToStaticMarkup(createElement(PageTiles, { thumbs: thumbs.slice(0, 6), fresh, dense }))
  it("marks only the new tiles, and the marking board's tiles are unchanged without marks", () => {
    expect(count(tiles(new Set([1, 4])), />New<\/span>/g)).toBe(2)
    expect(tiles()).not.toContain(">New<")
  })
  it("the dense grid is five across on a phone and on a desktop", () => {
    expect(tiles(undefined, true)).toContain("--tile-cols-phone:5")
    expect(tiles(undefined, true)).toContain("--tile-cols:5")
    expect(tiles()).toContain("--tile-cols-phone:3")
  })
  it("CheckPages with no pages marked says nothing about new", () => {
    const html = renderToStaticMarkup(createElement(CheckPages, { thumbs, expected: null, fresh: [], kept: false }))
    expect(html).not.toContain("new")
  })
})
