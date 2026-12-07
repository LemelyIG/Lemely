import { readFileSync, readdirSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import type { Changeset, Coverage, ReferenceRow, ReferenceSummary, SummaryId } from "@/lib/adminReference"
import { parseReferenceState, referenceKeys, rowQuery } from "@/portals/admin/screens/reference/referenceModel"
import { stubHost } from "./support/adminHost"
import { stripComments } from "./support/jsxSource"

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"
const DIR = join(import.meta.dirname, "../../src/portals/admin/screens/reference")
const DATASETS = ["grade_boundaries", "mark_schemes", "exam_dates", "catalogue", "corpus_files"] as const
const IDS: SummaryId[] = [...DATASETS, "question_papers"]

let adminEnv: typeof import("@/lib/adminEnv")

beforeAll(async () => {
  stubHost("admin.lemelyig.com")
  await import("@/portals/admin/screens/reference/ReferenceData")
}, 60_000)
beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  adminEnv = await import("@/lib/adminEnv")
})
afterEach(() => {
  vi.unstubAllGlobals()
})

function summary(env: Env, writable: boolean, drafts = 2): ReferenceSummary {
  return {
    environment: env,
    writable,
    schemaRevision: "0055",
    referenceVersion: 7,
    datasets: IDS.map((id) => ({
      id,
      label: id.replaceAll("_", " "),
      available: id !== "question_papers",
      count: id === "question_papers" ? null : id === "exam_dates" ? 0 : 1315,
      // The server floors to one decimal; the catalogue has no coverage at all.
      coveragePct: id === "question_papers" || id === "catalogue" ? null : 79.4,
      gaps: id === "question_papers" || id === "catalogue" ? null : 3,
      pendingDrafts: id === "question_papers" ? null : drafts,
    })),
  }
}

function row(over: Partial<ReferenceRow>): ReferenceRow {
  return { keyId: "k", key: {}, row: {}, rowSha256: "0".repeat(64), owner: null, lockedReason: null, draft: null, updatedAt: null, ...over }
}
const ROWS: ReferenceRow[] = [
  row({ keyId: "a", row: { kind: "component", subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 2, paperVariant: 2, maxMark: 70, thresholds: { "A*": 57, E: 12 }, verified: true, sourceUrl: "https://example.org/gt-s24.pdf", sha256: "a".repeat(64), filename: "sample.pdf" } }),
  row({ keyId: "b", lockedReason: "teacher", row: { sourceUrl: "javascript:alert(1)" } }),
  row({ keyId: "c", draft: { id: "d", op: "delete", revision: 1, payload: null, baseSha256: null, stale: false } }),
]
const COVERAGE: Coverage = {
  sessions: ["m24", "s24", "w24", "m25", "s25"],
  subjects: [
    {
      code: "0580",
      name: "Sample Mathematics",
      cells: (["loaded", "ready", "missing", "not_expected", "not_offered"] as const).map((state, i) => ({
        session: ["m24", "s24", "w24", "m25", "s25"][i],
        state,
        have: i === 0 ? 4 : 1,
        expected: 4,
      })),
    },
  ],
}
const CHANGESETS: Changeset[] = [
  { id: "c2", position: 2, kind: "rollback", datasets: ["exam_dates"], summary: { exam_dates: { added: 0, changed: 1, removed: 0 } }, reason: "", requestId: "r2", revertsId: "c1", rolledBackBy: null, createdBy: "11111111-2222-3333-4444-555555555555", createdAt: "2026-11-30T10:00:00Z" },
  { id: "c1", position: 1, kind: "publish", datasets: ["exam_dates"], summary: { exam_dates: { added: 5, changed: 1, removed: 2 } }, reason: "Sample reason", requestId: "r1", revertsId: null, rolledBackBy: "c2", createdBy: null, createdAt: "2026-11-29T10:00:00Z" },
]

interface Setup {
  env?: Env
  writable?: boolean
  search?: string
  fail?: "summary" | "rows" | "coverage" | "history"
  pending?: "summary" | "rows" | "coverage" | "history"
  rows?: ReferenceRow[]
  total?: number
  summaryEnv?: Env
  pendingDrafts?: number
  /** A background refetch failed: the last answer is still held. */
  refetchFailed?: "summary" | "rows"
  /** The history page as the server answered it. */
  history?: { rows: unknown[]; total: number }
}

let askedCoverage = false

async function render({ env = "staging", writable = env === "staging", search = "", fail, pending, rows = ROWS, total = rows.length, summaryEnv = env, pendingDrafts = 2, refetchFailed, history = { rows: CHANGESETS, total: 2 } }: Setup = {}) {
  adminEnv.setAdminEnv(env)
  const { ReferenceData } = await import("@/portals/admin/screens/reference/ReferenceData")
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryOnMount: false, staleTime: Infinity } } })
  const state = parseReferenceState(new URLSearchParams(search))
  const seed = (name: NonNullable<Setup["fail"]>, key: readonly unknown[], data: unknown) => {
    if (pending === name) return
    if (fail === name) {
      client.getQueryCache().build(client, { queryKey: key }).setState({ status: "error", error: new Error("SECRET server text"), fetchStatus: "idle" })
    } else client.setQueryData(key, data)
    if (refetchFailed === name) {
      client.getQueryCache().find({ queryKey: key })?.setState({ status: "error", error: new Error("SECRET server text"), fetchStatus: "idle" })
    }
  }
  seed("summary", referenceKeys.summary, summary(summaryEnv, writable, pendingDrafts))
  if (state.dataset !== "question_papers") {
    seed("rows", referenceKeys.rows(state.dataset, rowQuery(state)), { rows, total, page: state.page })
    if (state.dataset !== "catalogue") seed("coverage", referenceKeys.coverage(state.dataset), COVERAGE)
  }
  seed("history", referenceKeys.changesets(state.page), { ...history, page: state.page })
  const html = renderToStaticMarkup(
    createElement(QueryClientProvider, { client }, createElement(MemoryRouter, { initialEntries: [`/platform/reference?${search}`] }, createElement(ReferenceData))),
  )
  const catalogueCoverage = client.getQueryCache().find({ queryKey: referenceKeys.coverage("catalogue") })
  // Nothing fetches in a static render, so read the option the screen built the query with.
  askedCoverage = catalogueCoverage !== undefined && (catalogueCoverage.options as { enabled?: unknown }).enabled !== false
  client.clear()
  return html
}

/** Every control, as a reader of the page would name it. */
function controls(html: string): string[] {
  const found = html.match(/<(button|a)\b[\s\S]*?<\/\1>|<(input|select|textarea)\b[^>]*>|<[a-z]+[^>]*role="(?:menuitem|button|switch|checkbox)"[^>]*>/g) ?? []
  return found.map((tag) => [...tag.matchAll(/(?:aria-label|title|placeholder|type|value)="([^"]*)"/g)].map((m) => m[1]).join(" ") + " " + tag.replace(/<[^>]+>/g, " "))
}
const WRITE = /\b(edit|import|upload|publish|roll ?back|delete|discard|promote|release|save|add|new|revert|undo|replace|remove|submit)\b/i

describe("there is nothing to write with", () => {
  // Production, and staging whenever its server says it may not write.
  const readOnly = [
    { env: "production" as Env, writable: true },
    { env: "production" as Env, writable: false },
    { env: "staging" as Env, writable: false },
  ]
  const cases = readOnly.flatMap(({ env, writable }) => IDS.flatMap((dataset) => ["rows", "coverage", "history"].map((view) => ({ env, writable, dataset, view }))))
  it.each(cases)("$env writable=$writable $dataset $view", async ({ env, writable, dataset, view }) => {
    const html = await render({ env, writable, search: `dataset=${dataset}&view=${view}` })
    const names = controls(html)
    // The six dataset tabs, plus the view's own controls wherever it has data.
    expect(names.length).toBeGreaterThan(dataset === "question_papers" ? IDS.length - 1 : IDS.length)
    // The release strip's link (plan Task 12) moves to Releases; it writes nothing here.
    const strip = /<a\b[^>]*href="\/platform\/releases"[^>]*>\s*(?:New release from staging|Promote to production)\s*(?:<[^>]+>\s*)*<\/a>/g
    expect(html.match(strip)).toHaveLength(1)
    for (const name of controls(html.replace(strip, ""))) {
      // Opening a stored file is a read, and the dataset tab is named after them.
      expect(name.replace(/Open file sample\.pdf|Open file|corpus files|\(opens in a new tab\)/g, "")).not.toMatch(WRITE)
    }
    expect(html).not.toMatch(/<form|type="file"|<select|type="checkbox"|contenteditable|draggable="true"/)
  })

  it("says so wherever the server refuses writes", async () => {
    expect(await render({ env: "production" })).toContain("Read only")
    expect(await render({ env: "production", writable: true })).toContain("Read only")
    expect(await render({ env: "staging", writable: false })).toContain("Read only")
    expect(await render({ env: "staging", writable: true })).not.toContain("Read only")
  })

  // The writing lives in these files alone, and each is loaded only once a write is allowed.
  const WRITERS = ["ArmButton.tsx", "RowEditor.tsx", "ImportDialog.tsx", "ReviewSheet.tsx", "UploadPanel.tsx", "ConflictNotice.tsx", "RollbackPanel.tsx", "UnsavedConfirm.tsx", "useArm.ts", "useUnsaved.ts", "draftModel.ts", "ExpectForm.tsx"]
  const files = readdirSync(DIR).filter((file) => /\.tsx?$/.test(file) && !WRITERS.includes(file))
  it.each(files)("%s loads no writer except lazily", (file) => {
    const source = stripComments(readFileSync(join(DIR, file), "utf8"))
    for (const writer of WRITERS) {
      const name = writer.replace(/\.tsx?$/, "")
      expect(source).not.toMatch(new RegExp(`from "\\./${name}"`))
    }
  })
  it.each(files)("%s calls no write", (file) => {
    const source = stripComments(readFileSync(join(DIR, file), "utf8"))
    expect(source).not.toMatch(
      /\b(saveDraft|discardDraft|previewImport|commitImport|publishDrafts|rollbackChangeset|createCorpusUpload|finalizeCorpusUpload|useMutation|corpusUpload|zipEntries|corpusFilename)\b/,
    )
    expect(source).not.toMatch(/<form|type="file"|onDrop|<select\b|method:/)
    expect(source).not.toMatch(/\bfetch\(|lib\/api"/)
  })

  it("offers editing in a writable staging, and only there", async () => {
    const html = await render({ env: "staging", writable: true })
    const names = controls(html)
    // Row "b" is a teacher's and locked, so two of the three rows can be edited.
    expect(names.filter((name) => /^Edit /.test(name.trim()))).toHaveLength(2)
    expect(names.some((name) => /Import file/.test(name))).toBe(true)
    const files = await render({ env: "staging", writable: true, search: "dataset=corpus_files" })
    expect(controls(files).some((name) => /Upload files/.test(name))).toBe(true)
    expect(await render({ env: "staging", writable: true, search: "dataset=question_papers" })).not.toMatch(/Import file|Upload files/)
  })

  it("never offers to edit a row that is gone", async () => {
    const html = await render({ env: "staging", writable: true, rows: [row({ keyId: "gone", key: { subjectCode: "9001" }, row: null, rowSha256: null })] })
    expect(controls(html).filter((name) => /^Edit /.test(name.trim()))).toHaveLength(0)
    expect(html.replace(/<[^>]+>/g, " ")).toMatch(/Removed since this page loaded/)
    // A refresh prompt, never an edit made from a row that is no longer there.
    expect(controls(html).some((name) => /Refresh/.test(name))).toBe(true)
  })

  it("lists a draft of a row not live yet without offering to edit it there", async () => {
    const html = await render({
      env: "staging",
      writable: true,
      rows: [row({ keyId: "new", key: { subjectCode: "9001" }, row: null, rowSha256: null, draft: { id: "d", op: "upsert", revision: 1, payload: { subjectCode: "9001", maxMark: 50 }, baseSha256: null, stale: false } })],
    })
    expect(controls(html).filter((name) => /^Edit /.test(name.trim()))).toHaveLength(0)
    expect(html.replace(/<[^>]+>/g, " ")).toMatch(/New row drafted/)
    expect(html).not.toMatch(/Removed since this page loaded/)
  })

  it("shows the review bar only in a writable staging with drafts waiting", async () => {
    const waiting = (env: "staging" | "production", writable: boolean) => render({ env, writable, pendingDrafts: 3 })
    expect(controls(await waiting("staging", true)).some((name) => /Review changes/.test(name))).toBe(true)
    expect(await render({ env: "staging", writable: true, pendingDrafts: 0 })).not.toMatch(/Review changes/)
    expect(await waiting("staging", false)).not.toMatch(/Review changes/)
    expect(await waiting("production", true)).not.toMatch(/Review changes/)
  })

  it("never says editing in production", async () => {
    for (const view of ["rows", "coverage", "history"]) {
      for (const dataset of IDS) {
        const text = (await render({ env: "production", search: `dataset=${dataset}&view=${view}` })).replace(/<[^>]+>/g, " ")
        expect(text).not.toMatch(/\bedit/i)
      }
    }
  })

  it("keeps the table's text at full strength while the next page loads", async () => {
    const { RowsTable } = await import("@/portals/admin/screens/reference/RowsTable")
    const html = renderToStaticMarkup(
      createElement(RowsTable, { dataset: "grade_boundaries", rows: ROWS, names: {}, sort: null, dir: "asc", stale: true, onSort: () => {} }),
    )
    expect(html).toContain('aria-busy="true"')
    expect(html).toMatch(/data-refreshing="true"/)
    expect(html).not.toMatch(/\bopacity-\d/)
    const idle = renderToStaticMarkup(
      createElement(RowsTable, { dataset: "grade_boundaries", rows: ROWS, names: {}, sort: null, dir: "asc", stale: false, onSort: () => {} }),
    )
    expect(idle).not.toMatch(/data-refreshing|aria-busy/)
  })

  it("refuses to show one environment's data under the other's name", async () => {
    const html = await render({ env: "production", summaryEnv: "staging" })
    expect(html).toContain('role="alert"')
    expect(html).not.toContain("1,315")
    expect(html).not.toContain("0580/22")
    expect(html).not.toContain('role="tab"')
  })
})

describe("dataset tabs", () => {
  it("are one tab list with one tab in the tab order", async () => {
    const html = await render({ search: "dataset=mark_schemes" })
    const tabs = html.match(/<button[^>]*role="tab"[\s\S]*?<\/button>/g) ?? []
    expect(tabs).toHaveLength(6)
    expect(tabs.filter((tab) => tab.includes('aria-selected="true"'))).toHaveLength(1)
    expect(tabs.filter((tab) => tab.includes('tabindex="0"'))).toHaveLength(1)
    expect(tabs[1]).toContain('aria-selected="true"')
    const panel = /<[a-z]+[^>]*role="tabpanel"[^>]*>/.exec(html)![0]
    const id = /\bid="([^"]+)"/.exec(panel)![1]
    expect(tabs[1]).toContain(`aria-controls="${id}"`)
    expect(tabs[1]).toContain(`id="${/aria-labelledby="([^"]+)"/.exec(panel)![1]}"`)
  })

  it("show the figures, and nothing for a dataset that has none", async () => {
    const html = await render()
    const tabs = html.match(/<button[^>]*role="tab"[\s\S]*?<\/button>/g)!
    const text = tabs.map((tab) => tab.replace(/<[^>]+>/g, ""))
    expect(text[0]).toContain("1,315")
    expect(text[0]).toContain("79.4% covered")
    expect(text[3]).not.toMatch(/covered|gaps?\b/)
    expect(text[0]).toContain("3 gaps")
    expect(text[0]).toContain("2 drafts")
    expect(text[5]).toContain("Not loaded yet")
    expect(text[5]).not.toMatch(/\d|null|covered/)
  })

  it("say question papers are not loaded yet, with no table", async () => {
    const html = await render({ search: "dataset=question_papers" })
    const panel = html.slice(html.indexOf('role="tabpanel"'))
    expect(panel).toContain("Not loaded yet")
    expect(panel).not.toContain("<table")
  })
})

describe("the catalogue", () => {
  it("has no coverage, so offers no coverage view, subject or session", async () => {
    const html = await render({ search: "dataset=catalogue&view=coverage&subject=0580&session=s24" })
    expect(askedCoverage).toBe(false)
    expect(html).toContain("<table")
    const names = controls(html).join("\n")
    expect(names).not.toMatch(/\bCoverage\b|\bSubject\b|\bSession\b/)
    expect(names).toMatch(/\bRows\b/)
    expect(names).toMatch(/\bStatus\b/)
  })

  it("still asks for coverage everywhere else", async () => {
    await render({ search: "dataset=corpus_files&view=coverage" })
    expect(controls(await render({ search: "dataset=corpus_files" })).join("\n")).toMatch(/\bSession\b/)
  })
})

describe("rows", () => {
  it("shows every row with its status in words", async () => {
    const html = await render()
    for (const words of ["0580/22", "s24 · Sample Mathematics", "Verified", "Locked", "Added by a teacher", "Removal drafted"]) expect(html).toContain(words)
    expect(html).toMatch(/<a[^>]*href="https:\/\/example\.org\/gt-s24\.pdf"[^>]*>/)
    expect(html).toMatch(/rel="noopener noreferrer"/)
    expect(html).not.toContain('href="javascript:')
  })

  it.each(DATASETS)("lays out %s", async (dataset) => {
    const html = await render({ search: `dataset=${dataset}` })
    expect(html).toContain("<table")
    expect(html).not.toMatch(/undefined|NaN|\[object/)
  })

  it("keeps the filters of the URL on screen", async () => {
    const html = await render({ search: "subject=0580&session=s24&status=draft&source=import&q=22" })
    for (const words of ["0580", "s24", "Draft", "Imported"]) expect(html.replace(/<[^>]+>/g, "|")).toContain(words)
    expect(html).toContain('value="22"')
  })

  it("marks the sorted column", async () => {
    const html = await render({ search: "sort=maxMark&dir=desc" })
    expect(html.match(/aria-sort="descending"/g)).toHaveLength(1)
  })

  it("pages", async () => {
    const html = await render({ search: "page=2", total: 120 })
    expect(html).toContain("51–100 of 120")
    expect(html).toMatch(/aria-label="Previous page"/)
    expect(html).toMatch(/aria-label="Next page"/)
  })

  it("loads, is empty, matches nothing, overruns and fails in words", async () => {
    expect(await render({ pending: "rows" })).toContain('aria-label="Loading"')
    expect(await render({ rows: [] })).toContain("No rows yet")
    const filtered = await render({ rows: [], search: "subject=0580" })
    expect(filtered).toContain("No rows match")
    expect(filtered).toContain("Clear filters")
    expect(await render({ rows: [], total: 12, search: "page=9" })).toContain("First page")
    const failed = await render({ fail: "rows" })
    expect(failed).toContain('role="alert"')
    expect(failed).not.toContain("SECRET")
  })

  it("still shows rows when coverage, which only names the filters, fails", async () => {
    expect(await render({ fail: "coverage" })).toContain("0580/22")
  })
})

describe("coverage", () => {
  it("writes every state in the cell, not only as a colour", async () => {
    const html = await render({ search: "view=coverage" })
    const cells = (html.match(/<td[\s\S]*?<\/td>/g) ?? []).map((cell) => cell.replace(/<[^>]+>/g, " "))
    expect(cells).toHaveLength(5)
    ;["Loaded", "Ready", "Missing", "Not due yet", "Not offered"].forEach((label, i) => expect(cells[i]).toContain(label))
    expect(cells[0]).toContain("4/4")
    expect(html).toMatch(/<th[^>]*scope="row"/)
    expect(html).toMatch(/<th[^>]*scope="col"/)
  })

  it("names each figure before it, as a description list must", async () => {
    const html = await render({ search: "view=coverage" })
    const list = html.match(/<dl[\s\S]*?<\/dl>/)?.[0] ?? ""
    const order = list.match(/<d[td]\b/g) ?? []
    expect(order.length).toBeGreaterThan(0)
    expect(order.join("")).toBe("<dt<dd".repeat(order.length / 2))
  })

  it("opens rows only from a session that can have them", async () => {
    const html = await render({ search: "view=coverage" })
    const cells = html.match(/<td[\s\S]*?<\/td>/g)!
    expect(cells.map((cell) => cell.includes("<button"))).toEqual([true, true, true, false, false])
  })

  it("loads, is empty and fails in words", async () => {
    expect(await render({ search: "view=coverage", pending: "coverage" })).toContain('aria-label="Loading"')
    const failed = await render({ search: "view=coverage", fail: "coverage" })
    expect(failed).toContain('role="alert"')
    expect(failed).not.toContain("SECRET")
    expect(await render({ search: "view=coverage&subject=9999" })).toContain("No coverage")
  })
})

describe("history", () => {
  it("lists publishes and their counts, and no internal ids", async () => {
    const html = await render({ search: "view=history" })
    const text = html.replace(/<[^>]+>/g, " ")
    for (const words of ["Published", "Rolled back", "5 added", "1 changed", "2 removed", "Sample reason"]) expect(text).toContain(words)
    expect(html).not.toContain("11111111-2222")
    expect(html.match(/View changes/g)!.length).toBeGreaterThanOrEqual(2)
  })

  it("shows a change field by field", async () => {
    const { ChangeList } = await import("@/portals/admin/screens/reference/ChangesetSheet")
    const html = renderToStaticMarkup(
      createElement(ChangeList, {
        rows: [
          { dataset: "grade_boundaries", key: { subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 2, paperVariant: 2 }, before: { row: { maxMark: 70, thresholds: { A: 46 } }, owner: null }, after: { row: { maxMark: 70, thresholds: { A: 47 } }, owner: null } },
          { dataset: "grade_boundaries", key: {}, before: null, after: { row: { maxMark: 5 }, owner: null } },
          { dataset: "grade_boundaries", key: {}, before: { row: { maxMark: 5 }, owner: null }, after: null },
        ],
      }),
    ).replace(/<[^>]+>/g, " ")
    for (const words of ["0580/22 · s24", "thresholds A", "46", "47", "Changed", "Added", "Removed"]) expect(html).toContain(words)
    expect(html).not.toContain("70")
  })

  it("past the last page, says so and offers the first page instead of claiming there is no history", async () => {
    const html = await render({ search: "view=history&page=4", history: { rows: [], total: 2 } })
    expect(html).not.toContain("No changes yet")
    expect(html).toContain("Nothing on this page")
    expect(html).toMatch(/<button[^>]*>[^<]*First page/)
    expect(await render({ search: "view=history", history: { rows: [], total: 0 } })).toContain("No changes yet")
  })

  it("fails in words", async () => {
    const failed = await render({ search: "view=history", fail: "history" })
    expect(failed).toContain('role="alert"')
    expect(failed).not.toContain("SECRET")
  })
})

describe("the page as a whole", () => {
  it("loads and fails in words", async () => {
    expect(await render({ pending: "summary" })).toContain('aria-label="Loading"')
    const failed = await render({ fail: "summary" })
    expect(failed).toContain('role="alert"')
    expect(failed).not.toContain("SECRET")
  })

  it("has one h1 in every state", async () => {
    for (const setup of [{}, { pending: "summary" as const }, { fail: "summary" as const }, { env: "production" as const, summaryEnv: "staging" as const }]) {
      expect((await render(setup)).match(/<h1/g)).toHaveLength(1)
    }
  })
})

describe("a refresh that failed keeps what was already shown", () => {
  it("keeps the rows, and the edit buttons on them, with a note that the refresh failed", async () => {
    const html = await render({ refetchFailed: "rows" })
    expect(html).toContain("0580/22")
    expect(html).toMatch(/Edit/)
    expect(html).toMatch(/role="alert"[^>]*>[\s\S]*?couldn&#x27;t refresh/)
    expect(html).not.toContain("We couldn&#x27;t load these rows")
    expect(html).not.toContain("SECRET")
  })

  it("keeps the whole screen when the summary's refresh fails", async () => {
    const html = await render({ refetchFailed: "summary" })
    expect(html).toContain('role="tablist"')
    expect(html).toContain("0580/22")
    expect(html).toMatch(/couldn&#x27;t refresh/)
    expect(html).not.toContain("We couldn&#x27;t load the reference data")
    expect(html).not.toContain("SECRET")
  })
})
