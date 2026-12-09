import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { MarkingStates, type MarkingStatesProps } from "@/components/scan/MarkingStates"
import { GhostTiles, PageTiles, TileBoard } from "@/components/scan/MarkingBoard"
import { shouldFollowActiveRun, type BoardTile, type MarkingView } from "@/lib/marking/viewModel"

const noop = (): void => undefined
const tiles: BoardTile[] = [
  { key: "1", label: "1", state: "done", note: null },
  { key: "2", label: "2", state: "now", note: "Marking" },
  { key: "3", label: "3", state: "waiting", note: null },
  { key: "4", label: "4", state: "blank", note: "Blank" },
  { key: "5", label: "5", state: "missing", note: "Page missing" },
  { key: "6", label: "6", state: "stopped", note: "Stopped" },
]

function screen(view: MarkingView, over: Partial<MarkingStatesProps> = {}): string {
  return renderToStaticMarkup(createElement(MarkingStates, { view, role: "student", sub: "0580/42 · Paper 4", liveText: "", onBack: noop, onRetry: noop, ...over }))
}

describe("TileBoard", () => {
  const html = renderToStaticMarkup(createElement(TileBoard, { tiles }))
  it("labels every tile with its state for screen readers", () => {
    expect(html).toContain('aria-label="1, marked"')
    expect(html).toContain('aria-label="2, marking now"')
    expect(html).toContain('aria-label="3, waiting"')
    expect(html).toContain('aria-label="4, blank"')
    expect(html).toContain('aria-label="5, page missing"')
    expect(html).toContain('aria-label="6, stopped"')
  })
  it("is 4 columns, 7 from tablet, and 7 when wide", () => {
    expect(html).toContain("grid-cols-4")
    expect(html).toContain("tablet:grid-cols-7")
    expect(renderToStaticMarkup(createElement(TileBoard, { tiles, wide: true }))).toContain("grid-cols-7")
  })
  it("never shows state by colour alone: notes carry the words", () => {
    expect(html).toContain("Page missing")
    expect(html).toContain("Blank")
  })
  it("ghost tiles are hidden from assistive tech", () => {
    expect(renderToStaticMarkup(createElement(GhostTiles, {}))).toContain('aria-hidden="true"')
  })
  it("uses tokens, not raw type or radius", () => {
    expect(html).not.toMatch(/text-\[\d+(\.\d+)?px\]|rounded-\[\d+px\]/)
  })
})

describe("PageTiles", () => {
  const html = renderToStaticMarkup(createElement(PageTiles, { thumbs: ["blob:p1", null, "blob:p3"] }))
  it("numbers every page, picture or not", () => {
    expect(html).toContain(">1<")
    expect(html).toContain(">2<")
    expect(html).toContain(">3<")
  })
  it("fills a tile with its thumbnail and leaves the rest as numbered placeholders", () => {
    expect(html).toContain('src="blob:p1"')
    expect(html).toContain('src="blob:p3"')
    expect(html.match(/<img/g)).toHaveLength(2)
  })
  it("is decorative for assistive tech, and uses tokens", () => {
    expect(html).toContain('aria-hidden="true"')
    expect(html).not.toMatch(/text-\[\d+(\.\d+)?px\]|rounded-\[\d+px\]/)
  })
})

describe("MarkingStates", () => {
  it("shows the student's own pages as numbered tiles while sending, ghost tiles when there are none", () => {
    const view: MarkingView = { kind: "sending", big: "42", unit: "%", detail: "sending", fraction: 0.42 }
    expect(screen(view, { pages: ["blob:p1", null] })).toContain('src="blob:p1"')
    expect(screen(view, { pages: ["blob:p1", null] })).not.toContain("opacity-55")
    expect(screen(view)).toContain("opacity-55")
  })
  it("keeps the page tiles on next in line and reading", () => {
    expect(screen({ kind: "next_in_line" }, { pages: ["blob:p1"] })).toContain('src="blob:p1"')
    expect(screen({ kind: "reading" }, { pages: ["blob:p1"] })).toContain('src="blob:p1"')
  })
  it("sending: percent, progressbar, keep-open footer, Binny", () => {
    const html = screen({ kind: "sending", big: "42", unit: "%", detail: "sending 16 pages · 1.2 of 3.0 MB", fraction: 0.42 })
    expect(html).toContain("42")
    expect(html).toContain('role="progressbar"')
    expect(html).toContain('aria-valuenow="42"')
    expect(html).toContain("Keep Lemely open until sending finishes.")
  })
  it("sending with unknown total has no aria-valuenow", () => {
    const html = screen({ kind: "sending", big: "1.2", unit: "MB", detail: "sending", fraction: null })
    expect(html).not.toContain("aria-valuenow")
  })
  it("saved offline names the file and offers Try now", () => {
    const html = screen({ kind: "saved_offline", savedAt: Date.now(), pages: 16, title: "Paper 4" }, { onTryNow: noop })
    expect(html).toContain("Saved. Waiting for a connection.")
    expect(html).toContain("Paper 4")
    expect(html).toContain("Try now")
  })
  it("marking shows progress, tiles and the missing-page alert with Add page", () => {
    const html = screen({ kind: "marking", done: 3, total: 6, eta: "about 2 min", tiles, alert: "Page 5 is missing." }, { onAddPage: noop })
    expect(html).toContain("questions marked")
    expect(html).toContain("about 2 min")
    expect(html).toContain('aria-label="Questions"')
    expect(html).toContain("Page 5 is missing.")
    expect(html).toContain("Add page")
    expect(html).toContain("Safe to leave.")
  })
  it("teacher marking has no Binny", () => {
    const student = screen({ kind: "reading" })
    const teacher = screen({ kind: "reading" }, { role: "teacher" })
    expect(student.length).toBeGreaterThan(teacher.length)
  })
  it("stopped is blameless, retries, and says what retry does", () => {
    const html = screen({ kind: "stopped", sent: true, tiles: [], message: null }, { onCheckPages: noop })
    expect(html).toContain("Marking stopped")
    expect(html).not.toContain("Nothing you did")
    expect(html).toContain("Start marking again")
    expect(html).toContain("re-marks the same file")
    expect(html).toContain("Check pages")
  })
  it("stopped retry is disabled while pending", () => {
    expect(screen({ kind: "stopped", sent: false, tiles: [], message: null }, { retryPending: true })).toMatch(/<button[^>]*disabled[^>]*>Try again/)
  })
  it("no mark scheme offers upload and change paper", () => {
    const html = screen({ kind: "no_scheme" }, { onUploadScheme: noop, onChangePaper: noop })
    expect(html).toContain("We don’t have the mark scheme")
    expect(html).toContain("Upload mark scheme")
    expect(html).toContain("No, change paper")
  })
  it("a refused paper says why in the server's words, never that something went wrong", () => {
    const message = "Lemely marks theory and multiple-choice papers; practical tests are assessed in the lab."
    const html = screen({ kind: "refused", message }, { onScanNew: noop, onChangePaper: noop })
    expect(html).toContain("practical tests are assessed in the lab")
    expect(html).toContain("Scan a new paper")
    expect(html).toContain("No, change paper")
    expect(html).not.toMatch(/went wrong|Marking stopped|mark scheme|Start marking again/i)
    expect(html).not.toContain("bg-error-container")
  })
  it("a mark scheme being added disables its button and says so", () => {
    const html = screen({ kind: "no_scheme" }, { onUploadScheme: noop, schemePending: true })
    expect(html).toMatch(/<button[^>]*\sdisabled=""[^>]*>Adding your mark scheme…/)
  })
  it("status error offers Try again", () => {
    const html = screen({ kind: "status_error" }, { onRetryStatus: noop })
    expect(html).toContain("Couldn’t check on this paper.")
    expect(html).toContain("Try again")
  })
  it("loading shows only ghost tiles; live region is polite", () => {
    const html = screen({ kind: "loading" }, { liveText: "Reading your answers" })
    expect(html).toContain('aria-live="polite"')
    expect(html).toContain("Reading your answers")
    expect(html).not.toContain('role="progressbar"')
  })
  it("download shows the tablet text button and hides the icon from tablet", () => {
    const html = screen({ kind: "reading" }, { onDownload: noop })
    expect(html).toContain("Download PDF")
    expect(html).toContain("tablet:hidden")
  })
  it("uses tokens, not raw type or radius", () => {
    expect(screen({ kind: "marking", done: 1, total: 6, eta: null, tiles, alert: null })).not.toMatch(/text-\[\d+(\.\d+)?px\]|rounded-\[\d+px\]/)
  })
})

describe("a stopped or lost run is not a trap (I3)", () => {
  it("offers a fresh scan on the stopped board, only when the screen can act on it", () => {
    const view: MarkingView = { kind: "stopped", sent: true, tiles: [], message: null }
    expect(screen(view, { onScanNew: noop })).toContain("Scan a new paper")
    expect(screen(view)).not.toContain("Scan a new paper")
  })

  it("does not hand the scan screen over to a lost run", () => {
    expect(shouldFollowActiveRun({ status: "processing", stale: false }, false)).toBe(true)
    expect(shouldFollowActiveRun({ status: "failed", stale: false }, false)).toBe(true)
    expect(shouldFollowActiveRun({ status: "processing", stale: true }, false)).toBe(false)
    expect(shouldFollowActiveRun({ status: "processing", stale: false }, true)).toBe(false)
    expect(shouldFollowActiveRun(null, false)).toBe(false)
  })
})
