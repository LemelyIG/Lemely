import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import type { DraftListing, ReferenceRow } from "@/lib/adminReference"
import { stubHost } from "./support/adminHost"

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const HASH = "a".repeat(64)
const KEY = { kind: "component", board: "caie", subjectCode: "9001", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 1, paperVariant: 1 }
const LIVE = { ...KEY, maxMark: 56, thresholds: { "A*": 44, A: 37 }, verified: false, sourceUrl: "https://example.org/sample.pdf" }
const ROW: ReferenceRow = { keyId: "k1", key: KEY, row: LIVE, rowSha256: HASH, owner: null, lockedReason: null, draft: null, updatedAt: null }

let model: typeof import("@/portals/admin/screens/reference/draftModel")

beforeAll(async () => {
  stubHost("admin.lemelyig.com")
  await Promise.all([
    import("@/portals/admin/screens/reference/ConflictNotice"),
    import("@/portals/admin/screens/reference/ReviewSheet"),
    import("@/portals/admin/screens/reference/UploadPanel"),
    import("@/portals/admin/screens/reference/RowEditor"),
    import("@/portals/admin/screens/reference/RollbackPanel"),
  ])
}, 60_000)
beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  model = await import("@/portals/admin/screens/reference/draftModel")
})
afterEach(() => {
  vi.unstubAllGlobals()
})

const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ")
const buttons = (html: string) => (html.match(/<button\b[\s\S]*?<\/button>/g) ?? []).map(text)

describe("the conflict notice", () => {
  const current = { key: KEY, keyId: "k1", row: { ...LIVE, maxMark: 60 }, owner: "corpus:x", rowSha256: "b".repeat(64) }

  async function render(conflict: import("@/portals/admin/screens/reference/draftModel").Conflict) {
    const { ConflictNotice } = await import("@/portals/admin/screens/reference/ConflictNotice")
    const session = model.typed(model.openSession("grade_boundaries", ROW, "staging"), "maxMark", "70")
    return renderToStaticMarkup(createElement(ConflictNotice, { session: { ...session, conflict }, onRestart: () => {} }))
  }

  it("keeps the typed values beside the current row, with no way to overwrite it", async () => {
    const html = await render({ code: "row_changed", current })
    expect(html).toContain('role="alert"')
    expect(text(html)).toMatch(/Max mark\s+70\s+60/)
    expect(buttons(html)).toEqual([expect.stringMatching(/Start again from the current row/)])
    for (const name of buttons(html)) expect(name).not.toMatch(/overwrite|anyway|keep mine|force|replace|save/i)
  })

  it("says when the row was removed, and offers nothing to restart from", async () => {
    const html = await render({ code: "row_changed", current: null })
    expect(text(html)).toMatch(/removed/i)
    expect(text(html)).toMatch(/70/)
    expect(buttons(html)).toEqual([])
  })

  it("lists what the server found wrong, without its raw text", async () => {
    const html = await render({ code: "invalid", issues: [{ field: "maxMark", message: "Must be above the A threshold." }] })
    expect(text(html)).toContain("Must be above the A threshold.")
    const other = await render({ code: "other", message: "We couldn't save that." })
    expect(other).not.toContain("SECRET")
  })
})

function listing(over: Partial<DraftListing>): DraftListing {
  return {
    id: "d1", dataset: "grade_boundaries", key: KEY, keyId: "k1", op: "upsert", payload: { ...LIVE, maxMark: 60 }, baseSha256: HASH, revision: 1,
    origin: "admin", status: "pending", importId: null, uploadId: null, changesetId: null, createdBy: null, createdAt: "2026-11-30T10:00:00Z",
    live: { row: LIVE, owner: null }, stale: false, ...over,
  }
}

describe("the review list", () => {
  async function render(drafts: DraftListing[], selected: Set<string>, frozen = false) {
    const { DraftList } = await import("@/portals/admin/screens/reference/ReviewSheet")
    return renderToStaticMarkup(createElement(DraftList, { drafts, selected, frozen, onToggle: () => {}, onDiscard: () => {}, discarding: null }))
  }

  it("will not select a stale draft for publishing", async () => {
    const html = await render([listing({ id: "fresh" }), listing({ id: "old", stale: true, keyId: "k2" })], new Set(["fresh"]))
    const boxes = html.match(/<input[^>]*type="checkbox"[^>]*>/g) ?? []
    expect(boxes).toHaveLength(2)
    expect(boxes[0]).toContain("checked")
    expect(boxes[1]).toMatch(/disabled/)
    expect(boxes[1]).not.toMatch(/checked/)
    expect(text(html)).toMatch(/Out of date/)
  })

  it("shows each draft's change field by field", async () => {
    const html = await render([listing({})], new Set(["d1"]))
    expect(text(html)).toMatch(/max mark/i)
    expect(text(html)).toMatch(/56/)
    expect(text(html)).toMatch(/60/)
  })

  it("holds the selection still while a publish waits for an answer", async () => {
    const html = await render([listing({})], new Set(["d1"]), true)
    expect(html.match(/<input[^>]*type="checkbox"[^>]*>/)?.[0]).toMatch(/disabled/)
  })
})

describe("the upload plan", () => {
  const file = (name: string) => new File([new Uint8Array(4)], name)

  it("asks for a paper or an explicit no paper on every unmatched file", async () => {
    const { PlanList } = await import("@/portals/admin/screens/reference/UploadPanel")
    const items = await model.planFiles([file("9001_s24_qp_12.pdf"), file("notes.pdf")])
    const html = renderToStaticMarkup(createElement(PlanList, { items, progress: {}, disabled: false, onChange: () => {} }))
    expect(text(html)).toMatch(/9001\/12/)
    expect(text(html)).toMatch(/notes\.pdf/)
    expect(html).toMatch(/aria-label="Paper for notes\.pdf"/)
    expect(buttons(html).some((name) => /No paper/.test(name))).toBe(true)
  })

  it("lists the server's issues as plain text under a refusal", async () => {
    const { PlanList } = await import("@/portals/admin/screens/reference/UploadPanel")
    const items = await model.planFiles([file("9001_s24_qp_12.pdf")])
    const progress = { [items[0].id]: { state: "refused" as const, message: "This file didn't pass its checks, so it wasn't saved.", issues: ["paper: <b>no such paper</b>"] } }
    const html = renderToStaticMarkup(createElement(PlanList, { items, progress, disabled: false, onChange: () => {} }))
    expect(html).toMatch(/<li[^>]*>paper: &lt;b&gt;no such paper&lt;\/b&gt;<\/li>/)
    expect(html).not.toMatch(/<b>no such/)
  })
})

describe("the row editor form", () => {
  it("labels every field and leaves the key alone", async () => {
    const { EditorForm } = await import("@/portals/admin/screens/reference/RowEditor")
    const session = model.openSession("grade_boundaries", ROW, "staging")
    const html = renderToStaticMarkup(createElement(EditorForm, { session, errors: {}, disabled: false, onType: () => {} }))
    expect(html).toMatch(/Max mark/)
    expect(html).toMatch(/Grade A\*/)
    expect(html).not.toMatch(/<select/)
    expect(html).not.toMatch(/name="subjectCode"|name="paperNumber"/)
  })

  it("tells the admin when the row moved under the open editor", async () => {
    const { EditorForm } = await import("@/portals/admin/screens/reference/RowEditor")
    const session = { ...model.openSession("grade_boundaries", ROW, "staging"), liveMoved: true }
    const html = renderToStaticMarkup(createElement(EditorForm, { session, errors: {}, disabled: false, onType: () => {} }))
    expect(html).toContain('role="status"')
    expect(text(html)).toMatch(/changed in staging since you opened it/)
  })
})

describe("a refused rollback", () => {
  it("shows the issues of a validation refusal with no way to try again", async () => {
    const { RollbackProblemView } = await import("@/portals/admin/screens/reference/RollbackPanel")
    const problem = { message: "Rolling back would leave rows that fail their checks:", retry: false, issues: ["maximumMark: The paper total changed."], rows: [] }
    const html = renderToStaticMarkup(createElement(RollbackProblemView, { problem, onRetry: () => {} }))
    expect(html).toContain('role="alert"')
    expect(text(html)).toMatch(/The paper total changed/)
    expect(buttons(html)).toHaveLength(0)
  })

  it("offers to try again only when no answer came", async () => {
    const { RollbackProblemView } = await import("@/portals/admin/screens/reference/RollbackPanel")
    const problem = { message: "No answer.", retry: true, issues: [], rows: [] }
    const html = renderToStaticMarkup(createElement(RollbackProblemView, { problem, onRetry: () => {} }))
    expect(buttons(html)).toEqual([expect.stringMatching(/Try again/)])
  })
})

describe("a draft of a row not live yet", () => {
  it("is listed as a new row", async () => {
    const { DraftList } = await import("@/portals/admin/screens/reference/ReviewSheet")
    const draft = { id: "n", dataset: "grade_boundaries", key: KEY, keyId: "k9", op: "upsert", payload: LIVE, baseSha256: null, revision: 1, origin: "admin", status: "pending", importId: null, uploadId: null, changesetId: null, createdBy: null, createdAt: "2026-11-30T10:00:00Z", live: null, stale: false } as unknown as DraftListing
    const html = renderToStaticMarkup(createElement(DraftList, { drafts: [draft], selected: new Set(["n"]), frozen: false, onToggle: () => {}, onDiscard: () => {}, discarding: null }))
    expect(text(html)).toMatch(/New row/)
    expect(html).not.toMatch(/Out of date/)
  })
})
