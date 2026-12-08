import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AnomalyAck, AnomalyPage, Finding } from "@/lib/adminReference"
import { stubHost } from "./support/adminHost"

/*
 * Phase 4 Task 13 markup: the anomaly view. Severity in words, Fix only on a
 * row there is to edit, Mark expected only in a writable staging, the source
 * link plain and safe, a cut-short list saying so, production read only.
 */

vi.mock("@/components/ui/toast", () => ({
  useToast: () => ({ toast: () => {} }),
  ToastProvider: ({ children }: { children: ReactNode }) => children,
}))
vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const TIMEOUT = 30_000
const PAPER = { board: "cie", subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2025, paperNumber: 4, paperVariant: 2 }

const finding = (extra: Partial<Finding & { ack: AnomalyAck | null }> = {}): Finding & { ack: AnomalyAck | null } => ({
  rule: "boundary_grades",
  severity: "high",
  dataset: "grade_boundaries",
  key: { kind: "component", ...PAPER },
  keyId: "k1",
  detail: { thresholds: { a: 50 }, maxMark: 80, outOfOrder: [], aboveMax: [], missingGrades: ["A*"] },
  findingSha256: "a".repeat(64),
  sourceUrl: null,
  ack: null,
  ...extra,
})

const page = (extra: Partial<AnomalyPage> = {}): AnomalyPage => ({
  findings: [
    finding(),
    finding({ rule: "scheme_missing", severity: "medium", dataset: "mark_schemes", keyId: null, key: PAPER, detail: {}, sourceUrl: "https://example.org/0580_s25_qp_42.pdf" }),
    finding({ rule: "row_unverified", severity: "low", keyId: "k3", detail: { verified: false }, sourceUrl: "javascript:alert(1)" }),
  ],
  counts: { total: 3, open: 3, acked: 0, byRule: {} },
  checkedAt: new Date(Date.now() - 4 * 60_000).toISOString(),
  truncated: false,
  page: 1,
  pageSize: 50,
  total: 3,
  ...extra,
} as AnomalyPage)

beforeEach(() => {
  vi.resetModules()
  stubHost("admin.lemelyig.com")
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})))
  vi.stubGlobal("document", Object.assign(new EventTarget(), { visibilityState: "visible", documentElement: { dataset: {} } }))
  vi.stubGlobal("window", Object.assign(new EventTarget(), { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function list(env: "staging" | "production", writable: boolean, data: AnomalyPage = page(), seed: (client: QueryClient) => void = () => {}, marked = false) {
  const { AnomalyList } = await import("@/portals/admin/screens/reference/AnomalyList")
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  client.setQueryData(["env", env, "admin", "reference", "anomalies", marked ? { page: 1, pageSize: 50, includeAcked: true } : { page: 1, pageSize: 50 }], data)
  seed(client)
  return renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client },
      createElement(MemoryRouter, null, createElement(AnomalyList, { env, writable, page: 1, onPage: () => {}, onFix: () => {}, marked, onMarked: () => {} })),
    ),
  )
}

const ACK: AnomalyAck = {
  id: "ack-1",
  rule: "boundary_grades",
  dataset: "grade_boundaries",
  key: { kind: "component", ...PAPER },
  keyId: "k1",
  findingSha256: "a".repeat(64),
  reason: "Cambridge left A* blank this session",
  ackedBy: "4b1f0c2e-admin-id",
  ackedByName: "Ada Admin",
  createdAt: "2026-12-05T09:00:00Z",
}

/** The opening tags of the buttons whose tag or content matches `pattern`. */

/** The switch itself; its name comes from the `<label for>` right after it. */
const switchFor = (html: string, label: string) => [...html.matchAll(/(<button[^>]*role="switch"[^>]*id="([^"]+)"[^>]*>|<button[^>]*id="([^"]+)"[^>]*role="switch"[^>]*>)/g)].filter((m) => html.includes(`for="${m[2] ?? m[3]}"`) && new RegExp(`for="${m[2] ?? m[3]}"[^>]*>\\s*<span[^>]*>${label}<`).test(html)).map((m) => m[1])

const buttons = (html: string) => [...html.matchAll(/<button[^>]*>([\s\S]*?)<\/button>/g)].map(([, inner]) => inner.replace(/<[^>]+>/g, "").trim())

describe("anomaly view", () => {
  it(
    "in a writable staging offers Fix on rows there are to edit and Mark expected on each",
    async () => {
      const html = await list("staging", true)
      expect(html).toMatch(/Checked staging <span[^>]*>4 min ago<\/span>/)
      expect(html).toContain("most serious first.")
      for (const word of [">High<", ">Medium<", ">Low<"]) expect(html).toContain(word)
      expect(html).toContain("A* threshold is blank")
      const names = buttons(html)
      // Two rows have a row to open; the missing scheme has nothing to edit.
      expect(names.filter((name) => name === "Fix")).toHaveLength(2)
      expect(names.filter((name) => name === "Mark expected")).toHaveLength(3)
      expect(names).toContain("Scan again")
    },
    TIMEOUT,
  )

  it(
    "links a source only over https, opening safely in a new tab",
    async () => {
      const html = await list("staging", true)
      const links = [...html.matchAll(/<a\b[^>]*>[\s\S]*?View source[\s\S]*?<\/a>/g)].map(([tag]) => tag)
      expect(links).toHaveLength(1)
      expect(links[0]).toContain('href="https://example.org/0580_s25_qp_42.pdf"')
      expect(links[0]).toContain('rel="noopener noreferrer"')
      expect(links[0]).toContain("(opens in a new tab)")
      expect(html).not.toContain("javascript:")
    },
    TIMEOUT,
  )

  it.each([
    ["production", true],
    ["production", false],
    ["staging", false],
  ] as const)(
    "%s writable=%s shows the findings with nothing that writes",
    async (env, writable) => {
      const html = await list(env, writable)
      expect(html).toContain("A* threshold is blank")
      const names = buttons(html)
      expect(names).not.toContain("Fix")
      expect(names).not.toContain("Mark expected")
      expect(html).not.toMatch(/<form|<textarea/)
    },
    TIMEOUT,
  )

  it(
    "in production adds the computed schema gap when staging runs ahead",
    async () => {
      const storage = await import("@/lib/auth/storage")
      const token = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`
      storage.setSession({ accessToken: token, refreshToken: "r", userId: "ada", role: "platform_admin" }, "staging")
      // The revision is an opaque id: only the dataset versions say who is behind.
      const summary = (schemaRevision: string, grades: number) => ({ environment: "x", writable: false, schemaRevision, referenceVersion: 1, datasets: [], schemaVersions: { grade_boundaries: grades, mark_schemes: 1, exam_dates: 1, catalogue: 1, corpus_files: 1 }, liveRelease: null })
      const html = await list("production", false, page({ findings: [], total: 0, counts: { total: 0, open: 0, acked: 0, byRule: {} } }), (client) => {
        client.setQueryData(["env", "staging", "admin", "releases", "summary"], summary("a1", 10))
        client.setQueryData(["env", "production", "admin", "releases", "summary"], summary("ff", 9))
      })
      expect(html).toContain("Production is behind staging")
      expect(html).toContain("Production is behind on Grade boundaries")
      expect(html).toMatch(/>1<\/span>\s*finding, most serious first/)
      // Revisions that differ while the versions match are not a gap.
      const same = await list("production", false, page({ findings: [], total: 0, counts: { total: 0, open: 0, acked: 0, byRule: {} } }), (client) => {
        client.setQueryData(["env", "staging", "admin", "releases", "summary"], summary("a1", 9))
        client.setQueryData(["env", "production", "admin", "releases", "summary"], summary("ff", 9))
      })
      expect(same).not.toContain("Production is behind")
    },
    TIMEOUT,
  )

  it(
    "in production says it can't compare when staging gives nothing to compare with",
    async () => {
      const html = await list("production", false, page({ findings: [], total: 0, counts: { total: 0, open: 0, acked: 0, byRule: {} } }), (client) => {
        client.setQueryData(["env", "production", "admin", "releases", "summary"], { environment: "production", writable: false, schemaRevision: "ff", referenceVersion: 1, datasets: [], schemaVersions: { grade_boundaries: 9 }, liveRelease: null })
      })
      expect(html).toMatch(/Can(&#x27;|')t compare with staging: sign in to staging/)
      expect(html).not.toContain("Production is behind")
    },
    TIMEOUT,
  )

  it(
    "counts findings marked expected and, when asked, lists them with Undo in a writable staging",
    async () => {
      const marked = page({ counts: { total: 4, open: 3, acked: 1, byRule: {} } })
      const closed = await list("staging", true, marked)
      expect(closed).toMatch(/>1<\/span>\s*marked expected/)
      const toggle = switchFor(closed, "Show marked")
      expect(toggle).toHaveLength(1)
      expect(toggle[0]).toMatch(/role="switch"/)
      expect(toggle[0]).toMatch(/aria-checked="false"/)

      const shown = page({ findings: [...page().findings, finding({ ack: ACK })], total: 4, counts: { total: 4, open: 3, acked: 1, byRule: {} } })
      const open = await list("staging", true, shown, () => {}, true)
      expect(switchFor(open, "Show marked")[0]).toMatch(/aria-checked="true"/)
      expect(open).toMatch(/>3<\/span>\s*findings, most serious first/)
      expect(open).toContain("Marked expected by Ada Admin: Cambridge left A* blank this session")
      expect(open).not.toContain("4b1f0c2e")
      expect(buttons(open).filter((label) => label === "Undo")).toHaveLength(1)
      // A marked row is not offered for marking again.
      expect(buttons(open).filter((label) => label === "Mark expected")).toHaveLength(3)

      for (const [env, writable] of [["production", false], ["staging", false]] as const) {
        const html = await list(env, writable, shown, () => {}, true)
        expect(html).toContain("Marked expected by Ada Admin")
        expect(buttons(html)).not.toContain("Undo")
      }
      const nameless = await list("staging", true, page({ findings: [finding({ ack: { ...ACK, ackedByName: null } })], total: 1 }), () => {}, true)
      expect(nameless).toContain("Marked expected: Cambridge left A* blank")
      expect(nameless).not.toContain("4b1f0c2e")
    },
    TIMEOUT,
  )

  it(
    "says when the list was cut short, and when nothing is unusual",
    async () => {
      expect(await list("staging", true, page({ truncated: true }))).toContain("Some checks found more than this list holds.")
      const empty = await list("staging", true, page({ findings: [], total: 0, counts: { total: 0, open: 0, acked: 0, byRule: {} } }))
      expect(empty).toContain("Nothing unusual.")
      expect(empty).toContain("No anomalies in staging")
    },
    TIMEOUT,
  )
})

describe("release checks", () => {
  it("warn about open high-severity anomalies without blocking", async () => {
    const { ReleaseChecks } = await import("@/portals/admin/screens/releases/ReleaseChecks")
    const preview = { checks: [], impact: { students: 0, subjects: 0 } } as never
    const two = renderToStaticMarkup(createElement(ReleaseChecks, { preview, highAnomalies: 2 }))
    expect(two).toContain("2 high-severity anomalies open in staging")
    expect(renderToStaticMarkup(createElement(ReleaseChecks, { preview, highAnomalies: 0 }))).toContain("No high-severity anomalies in staging")
    // A warning, never a failure.
    expect(two).toMatch(/Warning:<\/span>\s*2 high-severity anomalies/)
    expect(two).not.toContain("Failed:")
  })
})
