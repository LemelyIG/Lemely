import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { BatchSheetBody, ReleaseConfirmBody, batchSheetBottomPadding } from "@/components/scan/BatchSheet"
import { ClassPickerList } from "@/components/scan/ClassPicker"
import { ApiError } from "@/lib/api"
import { releaseErrorCopy } from "@/lib/marking/viewModel"
import type { Batch, BatchPaper } from "@/lib/markingTypes"

const noop = (): void => undefined
const AMIRA = { studentId: "s1", displayName: "Amira Hassan" }
const paper = (over: Partial<BatchPaper>): BatchPaper => ({
  paperId: "p1", status: "complete", link: { state: "auto", student: AMIRA }, released: false, notShown: false, ...over,
})
const batch = (over: Partial<Batch> = {}): Batch => ({
  batchId: "b1", released: false, releasedAt: null, namesNeedYou: 1, readyToRelease: 2, classResults: [],
  papers: [
    paper({ paperId: "p1" }),
    paper({ paperId: "p2", link: { state: "confirmed", student: { studentId: "s2", displayName: "Omar Yusuf" } } }),
    paper({ paperId: "p3", link: { state: "weak", student: null } }),
  ],
  ...over,
})

function body(over: Partial<Parameters<typeof BatchSheetBody>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(BatchSheetBody, { batch: batch(), thumbs: {}, titles: {}, onRelease: noop, onLinkAction: noop, onTryAgain: noop, ...over }),
  )
}

describe("BatchSheetBody", () => {
  it("lists one row per paper with who it is marked as or what to do", () => {
    const html = body()
    expect(html.match(/data-paper-row/g)).toHaveLength(3)
    expect(html).toContain("Marked as Amira Hassan")
    expect(html).toContain("Marked as Omar Yusuf")
    expect(html).toContain("Who is this paper for?")
    expect(html).toContain("Choose student")
  })
  it("shows each paper's marking state in words", () => {
    const html = body({ batch: batch({ papers: [paper({ paperId: "a", status: "processing" }), paper({ paperId: "b", status: "failed" }), paper({ paperId: "c", status: "pending" }), paper({ paperId: "d" })] }) })
    expect(html).toContain("Marking")
    expect(html).toContain("Stopped")
    expect(html).toContain("Waiting")
    expect(html).toContain("Marked")
  })
  it("draws the thumbnail made in the browser, and a steady placeholder for the rest", () => {
    const html = body({ thumbs: { p1: "blob:first" } })
    expect(html).toContain('src="blob:first"')
    expect(html.match(/<img/g)).toHaveLength(1)
    expect(html.match(/h-14 w-11/g)).toHaveLength(3)
  })
  it("keeps Release to students on a sticky footer, enabled when papers are ready", () => {
    const html = body()
    expect(html).toMatch(/<button(?![^>]*\sdisabled="")[^>]*>Release to students<\/button>/)
    expect(html).toContain("sticky")
  })
  it("holds Release to students when nothing is ready", () => {
    expect(body({ batch: batch({ readyToRelease: 0 }) })).toMatch(/<button[^>]*\sdisabled=""[^>]*>Release to students<\/button>/)
  })
  it("holds Release to students, and says why, while files are still going up", () => {
    const html = body({ releaseHeld: true })
    expect(html).toMatch(/<button[^>]*\sdisabled=""[^>]*>Release to students<\/button>/)
    expect(html).toContain("Still sending files. You can release once they’re all in.")
    expect(body()).not.toContain("Still sending files")
  })
  it("replaces the button with a calm note once released", () => {
    const html = body({ batch: batch({ released: true, releasedAt: "2026-12-04T10:00:00Z" }) })
    expect(html).not.toContain("Release to students</button>")
    expect(html).toContain("Released to students")
  })
  it("says a paper is not shown to the student yet, with Try again", () => {
    const html = body({ batch: batch({ released: true, papers: [paper({ notShown: true })] }) })
    expect(html).toContain("Not shown to the student yet")
    expect(html).toMatch(/<button[^>]*>Try again<\/button>/)
  })
  it("is never a native select", () => {
    expect(body()).not.toContain("<select")
  })
})

describe("ReleaseConfirmBody", () => {
  const confirm = (over: Partial<Parameters<typeof ReleaseConfirmBody>[0]> = {}): string =>
    renderToStaticMarkup(createElement(ReleaseConfirmBody, { ready: 3, missing: 0, onConfirm: noop, onCancel: noop, pending: false, ...over }))
  it("asks to release the count to students, and says who will see the marks", () => {
    const html = confirm()
    expect(html).toContain("Release 3 papers to students?")
    expect(html).toContain("Each student and their parents will see their marks.")
    expect(html).toMatch(/<button[^>]*>Release<\/button>/)
    expect(html).toMatch(/<button[^>]*>Not yet<\/button>/)
  })
  it("adds how many papers still need a name", () => {
    expect(confirm({ missing: 2 })).toContain("2 papers still need a name. They’ll be released when you choose one.")
    expect(confirm()).not.toContain("still need")
  })
  it("holds both buttons while releasing", () => {
    expect(confirm({ pending: true })).toMatch(/<button[^>]*\sdisabled=""[^>]*>Releasing/)
  })
  it("lets Release through when papers are ready and nothing is loading", () => {
    expect(confirm()).toMatch(/<button(?![^>]*\sdisabled="")[^>]*>Release<\/button>/)
  })
  it("holds Release when no paper is ready, so an empty batch cannot be released", () => {
    expect(confirm({ ready: 0 })).toMatch(/<button[^>]*\sdisabled=""[^>]*>Release<\/button>/)
    expect(confirm({ ready: 0 })).toMatch(/<button(?![^>]*\sdisabled="")[^>]*>Not yet<\/button>/)
  })
  it("holds Release while the batch loads or while files are still going up, but never Not yet", () => {
    expect(confirm({ blocked: true })).toMatch(/<button[^>]*\sdisabled=""[^>]*>Release<\/button>/)
    expect(confirm({ blocked: true })).toMatch(/<button(?![^>]*\sdisabled="")[^>]*>Not yet<\/button>/)
  })
  it("shows the failure above the buttons", () => {
    expect(confirm({ error: "We couldn’t release these papers. Try again." })).toContain("We couldn’t release these papers. Try again.")
    expect(confirm()).not.toContain("role=\"alert\"")
  })
  it("says nothing is ready, not 'try again', when the server refuses an empty release (409 nothing_to_release)", () => {
    const refused = new ApiError(409, "No paper in this batch is ready to release yet.", { code: "nothing_to_release", message: "No paper in this batch is ready to release yet." })
    expect(releaseErrorCopy(refused)).toBe("Nothing is ready to release yet.")
    const html = confirm({ ready: 0, error: releaseErrorCopy(refused) })
    expect(html).toContain("Nothing is ready to release yet.")
    expect(html).not.toContain("Try again")
  })
  it("keeps 'try again' for every other release failure", () => {
    const retry = "We couldn’t release these papers. Try again."
    expect(releaseErrorCopy(new ApiError(500, "500 Internal Server Error"))).toBe(retry)
    expect(releaseErrorCopy(new ApiError(409, "Conflict", { code: "something_else" }))).toBe(retry)
    expect(releaseErrorCopy(new ApiError(403, "Forbidden", { code: "nothing_to_release" }))).toBe(retry)
    expect(releaseErrorCopy(new TypeError("Failed to fetch"))).toBe(retry)
  })
  it("is never a native dialog or select", () => {
    const html = confirm()
    expect(html).not.toContain("<select")
    expect(html).not.toContain("<dialog")
  })
})

describe("ClassPickerList", () => {
  const classes = [
    { classId: "c1", className: "10B", examKey: "0580-42", papers: 3 },
    { classId: "c2", className: "10C", examKey: "0580-42", papers: 1 },
  ]
  it("lists each class with its paper count, most papers first as given", () => {
    const html = renderToStaticMarkup(createElement(ClassPickerList, { classes, onPick: noop }))
    expect(html).toContain("10B · 3 papers")
    expect(html).toContain("10C · 1 paper")
    expect(html.indexOf("10B")).toBeLessThan(html.indexOf("10C"))
  })
  it("is never a native select", () => {
    expect(renderToStaticMarkup(createElement(ClassPickerList, { classes, onPick: noop }))).not.toContain("<select")
  })
})

describe("BatchSheet footer", () => {
  it("drops the sheet's bottom padding only for a loaded batch, so the pinned Release footer ends flush with the sheet", () => {
    expect(batchSheetBottomPadding(batch())).toBe("pb-0")
    expect(body()).toMatch(/sticky bottom-0[^"]*bg-surface\b/)
  })

  it("keeps the bottom padding, and the home-indicator inset, while the batch loads or fails", () => {
    const padding = batchSheetBottomPadding(undefined)
    expect(padding).not.toContain("pb-0")
    expect(padding).toContain("env(safe-area-inset-bottom)")
  })

  it("keeps the bottom padding and inset for a loaded batch with no papers, which renders no footer", () => {
    const empty = batch({ papers: [] })
    expect(body({ batch: empty })).not.toContain("sticky bottom-0")
    const padding = batchSheetBottomPadding(empty)
    expect(padding).not.toContain("pb-0")
    expect(padding).toContain("env(safe-area-inset-bottom)")
  })

  it("lays the sheet out without a fixed bottom padding of its own (it comes from batchSheetBottomPadding)", () => {
    const src = readFileSync(join(import.meta.dirname, "..", "..", "src", "components", "scan", "BatchSheet.tsx"), "utf8")
    const sheet = src.match(/<SheetContent[\s\S]*?className=\{cn\("([^"]*)"/)?.[1] ?? ""
    expect(sheet).not.toMatch(/\bp-4\b|\bpb-/)
    expect(src).toContain("batchSheetBottomPadding(batch.data)")
  })
})
