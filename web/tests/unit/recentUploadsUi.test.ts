import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ReceivedFiles, type ReceivedFile } from "@/components/scan/ReceivedFiles"
import { RecentUploads } from "@/components/scan/RecentUploads"
import type { RecentRow } from "@/lib/marking/viewModel"

const noop = (): void => undefined
const files: ReceivedFile[] = [
  { key: "a", name: "class-set.pdf", size: 2_000_000, skipped: null, state: "sent" },
  { key: "b", name: "notes.docx", size: 100, skipped: "not a PDF or image", state: "sending" },
  { key: "c", name: "big.pdf", size: 3_000_000, skipped: null, state: "failed" },
  { key: "d", name: "next.pdf", size: 1_000_000, skipped: null, state: "sending" },
]
const rows: RecentRow[] = [
  { key: "1", title: "Maths · 0580/42", sub: "1 paper · 2 min ago", paperId: "p1", status: { text: "Marking · 3 of 12", tone: "muted", bar: 0.25 }, action: null },
  { key: "2", title: "Physics", sub: "1 paper", paperId: "p2", status: { text: "No mark scheme", tone: "chip" }, action: { kind: "add_scheme", label: "Add mark scheme", tone: "outline" } },
  { key: "3", title: "Chem", sub: "1 paper", paperId: "p3", status: { text: "Marked", tone: "ok" }, action: { kind: "open", label: "Open", tone: "tonal" } },
]
const list = (over: Partial<Parameters<typeof RecentUploads>[0]> = {}): string =>
  renderToStaticMarkup(createElement(RecentUploads, { rows, loading: false, error: false, onRetry: noop, onAction: noop, onLinkAction: noop, onOpenBatch: noop, onChip: noop, ...over }))

describe("ReceivedFiles", () => {
  const html = renderToStaticMarkup(createElement(ReceivedFiles, { files, note: "Marking runs on the server." }))
  it("counts only files that finished sending, singular and plural", () => {
    expect(renderToStaticMarkup(createElement(ReceivedFiles, { files: [files[0], { ...files[0], key: "a2" }], note: "" }))).toContain("2 files received")
    expect(renderToStaticMarkup(createElement(ReceivedFiles, { files: files.slice(0, 1), note: "" }))).toContain("1 file received")
  })
  it("shows a sending state, not a tick, while files are still going up", () => {
    expect(html).toContain("1 of 2 files received")
    expect(html).not.toContain("bg-success")
    expect(html).toContain('data-state="sending"')
    const done = renderToStaticMarkup(createElement(ReceivedFiles, { files: [files[0]], note: "" }))
    expect(done).toContain("bg-success")
    expect(done).toContain('data-state="done"')
  })
  it("says what happened to every file in words", () => {
    expect(html).toContain("skipped · not a PDF or image")
    expect(html).toContain("couldn’t send")
    expect(html).toContain("sending ·")
    expect(html).toContain("1 paper ·")
  })
  it("shows each file's first page as soon as it is drawn, and keeps the row steady until then", () => {
    const withThumb = renderToStaticMarkup(createElement(ReceivedFiles, { files: [{ ...files[0], thumb: "blob:first" }, files[3]], note: "" }))
    expect(withThumb).toContain('src="blob:first"')
    expect(withThumb.match(/<img/g)).toHaveLength(1)
    expect(withThumb.match(/h-10 w-8/g)).toHaveLength(2)
  })
  it("shows a progress bar on a sending file that reports progress, and none on the others", () => {
    const html = renderToStaticMarkup(createElement(ReceivedFiles, { files: [{ ...files[3], progress: 0.4 }, files[0]], note: "" }))
    expect(html).toMatch(/role="progressbar"[^>]*aria-valuenow="40"/)
    expect(html).toContain("sending · 40%")
    expect(html.match(/role="progressbar"/g)).toHaveLength(1)
    expect(renderToStaticMarkup(createElement(ReceivedFiles, { files: [files[3]], note: "" }))).not.toContain("progressbar")
  })
  it("fills the sending bar with a transform, never by resizing it", () => {
    const html = renderToStaticMarkup(createElement(ReceivedFiles, { files: [{ ...files[3], progress: 0.4 }], note: "" }))
    expect(html).toContain("scaleX(0.4)")
    expect(html).toContain("origin-left")
    expect(html).not.toMatch(/style="[^"]*width:\s*40%/)
    expect(html).not.toContain("transition-[width]")
  })
  it("offers Try again only on a file that failed to send, and only when asked", () => {
    const withRetry = renderToStaticMarkup(createElement(ReceivedFiles, { files, note: "", onRetry: noop }))
    expect(withRetry.match(/>Try again</g)).toHaveLength(1)
    expect(withRetry).toMatch(/<button[^>]*aria-label="Try again, big\.pdf"/)
    expect(renderToStaticMarkup(createElement(ReceivedFiles, { files, note: "" }))).not.toContain("Try again")
  })
  it("never celebrates when nothing went through", () => {
    const bad = renderToStaticMarkup(createElement(ReceivedFiles, { files: [files[1], files[2]], note: "" }))
    expect(bad).not.toContain("received")
    expect(bad).toContain("No files sent")
    expect(bad).not.toContain("bg-success")
  })
  it("announces only the summary, politely, and shows the note", () => {
    expect(html.match(/role="status"/g)).toHaveLength(1)
    expect(html).toMatch(/role="status"[^>]*>(?:(?!<ul).)*received/)
    expect(html).toContain("Marking runs on the server.")
  })
})

describe("RecentUploads", () => {
  it("lists rows with status text and action buttons", () => {
    const html = list()
    expect(html).toContain("Maths · 0580/42")
    expect(html).toContain("Marking · 3 of 12")
    expect(html).toContain("No mark scheme")
    expect(html).toContain("Add mark scheme")
    expect(html).toContain(">Open<")
  })
  it("renders extra rows first", () => {
    const extra: RecentRow = { key: "x", title: "Failed one", sub: "1 paper · just now", paperId: null, status: { text: "Couldn’t send · no connection", tone: "bad" }, action: { kind: "retry", label: "Retry", tone: "tonal" } }
    const html = list({ extraRows: [extra] })
    expect(html.indexOf("Failed one")).toBeLessThan(html.indexOf("Maths"))
  })
  it("loading shows busy skeleton rows, not the empty or error copy", () => {
    const html = list({ rows: [], loading: true })
    expect(html).toContain('aria-busy="true"')
    expect(html).not.toContain("Papers you upload show here")
  })
  it("empty is encouraging", () => {
    expect(list({ rows: [] })).toContain("Papers you upload show here while they’re marked.")
  })
  it("error shows an alert with Try again and no empty copy", () => {
    const html = list({ rows: [], error: true })
    expect(html).toContain('role="alert"')
    expect(html).toContain("Try again")
    expect(html).not.toContain("Papers you upload show here")
  })
  it("names the paper in each action and disables the one being worked on", () => {
    const html = list({ pendingPaperId: "p3" })
    expect(html).toContain('aria-label="Open, Chem"')
    expect(html).toMatch(/<button[^>]*aria-label="Open, Chem"[^>]*disabled/)
    expect(html).not.toMatch(/<button[^>]*aria-label="Add mark scheme, Physics"[^>]*disabled/)
  })
  it("uses tokens, not raw type or radius", () => {
    expect(list()).not.toMatch(/text-\[\d+(\.\d+)?px\]|rounded-\[\d+px\]/)
  })
  it("shows a single paper's name line and its Release button on the row itself", () => {
    const single: RecentRow = {
      key: "s", title: "Amira · 0580/42", sub: "1 paper · uploaded 2 min ago", paperId: "p9", batchId: "b9", paperCount: 1,
      status: { text: "Marked", tone: "ok" },
      link: { tone: "ok", text: "Marked as Amira Hassan", hint: null, actions: [{ kind: "change", label: "change" }] },
      action: { kind: "release", label: "Release", tone: "primary" },
    }
    const html = list({ rows: [single] })
    expect(html).toContain("Marked as Amira Hassan")
    expect(html).toMatch(/<button[^>]*aria-label="Release, Amira · 0580\/42"[^>]*>Release<\/button>/)
    expect(html).not.toContain("<select")
  })
  it("shows the review chip as its own button, apart from the status", () => {
    const row: RecentRow = {
      key: "c", title: "Class 10B", sub: "5 papers", paperId: "p1", batchId: "b1", paperCount: 5,
      status: { text: "Marked", tone: "ok" }, chip: { text: "3 to review", to: "/teacher/review" },
      action: { kind: "open", label: "Open", tone: "outline" },
    }
    const html = list({ rows: [row] })
    expect(html).toMatch(/<button[^>]*>3 to review<\/button>/)
  })
  it("fills a marking row's bar with a transform, never by resizing it", () => {
    const row: RecentRow = { key: "m", title: "Maths", sub: "1 paper", paperId: "p1", status: { text: "Marking 2 of 8", tone: "muted", bar: 0.25 }, action: null }
    const html = list({ rows: [row] })
    expect(html).toContain("scaleX(0.25)")
    expect(html).toContain("origin-left")
    expect(html).not.toMatch(/style="[^"]*width:\s*25%/)
    expect(html).not.toContain("transition-[width]")
  })
  it("opens a batch of several papers from its title", () => {
    const row: RecentRow = {
      key: "m", title: "Class 10B", sub: "5 papers", paperId: "p1", batchId: "b1", paperCount: 5,
      status: { text: "Marking 2 of 5", tone: "muted", bar: 0.4 }, action: null,
    }
    expect(list({ rows: [row] })).toMatch(/<button[^>]*aria-label="Check names for Class 10B"[^>]*>/)
    expect(list({ rows: [{ ...row, paperCount: 1 }] })).not.toMatch(/Check names for/)
  })
  it("styles a primary action as the primary button", () => {
    const row: RecentRow = { key: "r", title: "Class 10B", sub: "5 papers", paperId: "p1", status: { text: "Marked", tone: "ok" }, action: { kind: "release", label: "Release", tone: "primary" } }
    expect(list({ rows: [row] })).toMatch(/<button[^>]*\sbg-primary\s[^>]*>Release<\/button>/)
  })
})
