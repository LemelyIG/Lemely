import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { Alert, AutomationsOverview, Job, Run, RunDetail } from "@/lib/adminAutomations"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Phase 4 Task 12 markup: automations live in staging. Each state in words,
 * production offering nothing that changes anything, run reports as inert
 * text, alerts ten to a page. Rendered from seeded queries; nothing is fetched.
 */

vi.mock("@/components/ui/toast", () => ({
  useToast: () => ({ toast: () => {} }),
  ToastProvider: ({ children }: { children: ReactNode }) => children,
}))
vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const RENDER_TIMEOUT = 30_000
const OVERVIEW_KEY = ["env", "staging", "admin", "automations"]

let host: StubbedHost

const run = (extra: Partial<Run> = {}): Run => ({
  id: "run-1",
  jobId: "thresholds",
  trigger: "cron",
  status: "ok",
  createdAt: "2026-12-05T09:00:00Z",
  startedAt: "2026-12-05T09:00:05Z",
  finishedAt: "2026-12-05T09:00:09Z",
  summary: { found: 0, needsReview: 0 },
  ...extra,
})

const job = (extra: Partial<Job> = {}): Job => ({
  id: "thresholds",
  label: "Threshold watcher",
  enabled: false,
  revision: 1,
  intervalMinutes: 60,
  nextDueAt: "2026-12-05T10:00:00Z",
  failures: 0,
  lastRun: null,
  ...extra,
})

const OVERVIEW: AutomationsOverview = {
  jobs: [
    job({ lastRun: run({ status: "needs_review", summary: { found: 4, needsReview: 3 } }) }),
    job({ id: "anomaly_scan", label: "Anomaly scan", enabled: true, intervalMinutes: 1440, lastRun: run({ id: "run-2", jobId: "anomaly_scan" }) }),
    job({ id: "link_check", label: "Link check", intervalMinutes: 10080, lastRun: run({ id: "run-3", jobId: "link_check", status: "running", finishedAt: null }) }),
  ],
  alerts: { open: 12, high: 2 },
}

const alert = (n: number): Alert => ({
  id: `a-${n}`,
  kind: "job_failed",
  severity: n === 1 ? "high" : "normal",
  title: `Alert ${n}`,
  body: "The threshold watcher failed three times in a row.",
  link: null,
  createdAt: "2026-12-05T08:00:00Z",
  lastSeenAt: "2026-12-05T08:30:00Z",
  times: 3,
  emailedAt: null,
  resolvedAt: null,
  resolvedBy: null,
  resolvedByName: null,
  note: null,
})

async function signIn(envs: ("staging" | "production")[], active: "staging" | "production") {
  host.session.set("lemely.admin.env", active)
  const storage = await import("@/lib/auth/storage")
  const token = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`
  for (const env of envs) storage.setSession({ accessToken: token, refreshToken: `r-${env}`, userId: "ada", role: "platform_admin" }, env)
}

beforeEach(() => {
  vi.resetModules()
  host = stubHost("admin.lemelyig.com")
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})))
  vi.stubGlobal("document", Object.assign(new EventTarget(), { visibilityState: "visible", documentElement: { dataset: {} } }))
  vi.stubGlobal("window", Object.assign(new EventTarget(), { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function render(node: () => ReactNode, seed: (client: QueryClient) => void = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  seed(client)
  return renderToStaticMarkup(createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, node())))
}

async function screen(seed: (client: QueryClient) => void = (client) => client.setQueryData(OVERVIEW_KEY, OVERVIEW)) {
  const { Automations } = await import("@/portals/admin/screens/automations/Automations")
  return render(() => createElement(Automations), seed)
}

/** The opening tags of the buttons whose tag or content matches `pattern`. */
function named(html: string, pattern: RegExp): string[] {
  return [...html.matchAll(/(<button[^>]*>)([\s\S]*?<\/button>)/g)].filter(([, tag, rest]) => pattern.test(tag + rest)).map(([, tag]) => tag)
}

describe("automations screen", () => {
  it(
    "in staging names what each job does, its effect and its last run, with a live switch and Run now",
    async () => {
      await signIn(["staging", "production"], "staging")
      const html = await screen()
      expect(html).toContain("Automations never write to production. Promote staging through Releases.")
      expect(html).toContain("Threshold watcher")
      expect(html).toContain("Creates drafts for you to review")
      expect(html).toContain("Reports only. Never changes data.")
      expect(html).toMatch(/>Needs review</)
      expect(html).toContain('href="/platform/reference?review=1"')
      expect(html).toContain("Review 3 drafts")
      expect(html).toMatch(/>Running</)
      const switches = named(html, /role="switch"/)
      expect(switches).toHaveLength(3)
      for (const tag of switches) expect(tag).not.toMatch(/\sdisabled=""/)
      const runNow = named(html, />Run now</)
      expect(runNow).toHaveLength(2)
      for (const tag of runNow) expect(tag).not.toMatch(/\sdisabled=""/)
      // A job whose run is still open can't be started again.
      const running = named(html, />Running</)
      expect(running).toHaveLength(1)
      expect(running[0]).toMatch(/\sdisabled=""/)
      expect(html).toContain("Environment drift")
    },
    RENDER_TIMEOUT,
  )

  it(
    "in production offers nothing that changes anything and points to staging",
    async () => {
      await signIn(["staging", "production"], "production")
      const html = await screen((client) => {
        client.setQueryData(OVERVIEW_KEY, OVERVIEW)
        client.setQueryData(["env", "staging", "admin", "alerts", "open", 1], { rows: [alert(1)], total: 1, page: 1 })
      })
      expect(html).toContain("Switch to staging to change automations")
      const writes = [...named(html, /role="switch"/), ...named(html, />(Run now|Running)</), ...named(html, />Resolve</)]
      expect(writes.length).toBeGreaterThanOrEqual(5)
      for (const tag of writes) expect(tag).toMatch(/\sdisabled=""/)
      expect(html).toContain(">Switch to staging<")
    },
    RENDER_TIMEOUT,
  )

  it(
    "offers no mode, no auto-publish and no way to write to production",
    async () => {
      await signIn(["staging"], "staging")
      const html = (await screen()).toLowerCase()
      expect(html).not.toMatch(/auto-?publish|publish automatically|>mode<|dry run/)
      expect(html).not.toMatch(/type production/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "without a staging sign-in asks for one, and shows no jobs",
    async () => {
      await signIn(["production"], "production")
      const html = await screen()
      expect(html).toContain("Sign in to staging to see automations.")
      expect(html).not.toContain("Threshold watcher")
    },
    RENDER_TIMEOUT,
  )

  it(
    "while loading shows a skeleton, and with no jobs says so",
    async () => {
      await signIn(["staging"], "staging")
      const loading = await screen(() => {})
      expect(loading).not.toContain("Threshold watcher")
      expect(loading).toContain("animate-lm-pulse")
      const empty = await screen((client) => client.setQueryData(OVERVIEW_KEY, { jobs: [], alerts: { open: 0, high: 0 } }))
      expect(empty).toContain("No automations are set up yet.")
    },
    RENDER_TIMEOUT,
  )
})

describe("run report", () => {
  it(
    "only references a report panel when it exists",
    async () => {
      const { JobRow } = await import("@/portals/admin/screens/automations/JobRow")
      const row = (expanded: boolean) => render(() => createElement(JobRow, {
        job: job({ lastRun: run() }), why: null, busy: false, expanded,
        onExpand: () => {}, onSetEnabled: () => {}, onRunNow: () => {},
      }))
      const collapsed = await row(false)
      const expanded = await row(true)
      expect(named(collapsed, /Show the last run of Threshold watcher/)[0]).not.toContain("aria-controls")
      expect(named(expanded, /Hide the last run of Threshold watcher/)[0]).toContain('aria-controls="run-log-thresholds"')
      expect(expanded).toContain('id="run-log-thresholds"')
    },
    RENDER_TIMEOUT,
  )

  it(
    "shows every step as inert text with its level in words, and the drafts to review",
    async () => {
      await signIn(["staging"], "staging")
      const detail: RunDetail = {
        ...run({ status: "needs_review", summary: { found: 2, needsReview: 2 } }),
        steps: [
          { level: "ok", code: "fetched", message: "Read 3 threshold documents", ms: 1200, at: "2026-12-05T09:00:06Z" },
          { level: "warning", code: "dropped_grade", message: "Dropped grade A* for 0580/22: <script>alert(1)</script>", ms: null, at: "2026-12-05T09:00:07Z" },
          { level: "warning", code: "unverified", message: "0606/12 left unverified: no source page", ms: null, at: "2026-12-05T09:00:08Z" },
        ],
        draftCount: 2,
      }
      const { RunLog } = await import("@/portals/admin/screens/automations/RunLog")
      const html = await render(
        () => createElement(RunLog, { runId: "run-1", id: "log" }),
        (client) => client.setQueryData([...OVERVIEW_KEY, "run", "run-1"], detail),
      )
      expect(html).not.toContain("<script>")
      expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;")
      expect(html).toContain("3 steps · 2 warnings · no errors")
      expect(html).toContain("Warning: ")
      expect(html).toContain("0606/12 left unverified: no source page")
      expect(html).toContain("2 drafts waiting in staging")
      expect(html).toContain('href="/platform/reference?review=1"')
    },
    RENDER_TIMEOUT,
  )
})

describe("alerts inbox", () => {
  it(
    "pages twelve open alerts ten at a time, severity in words",
    async () => {
      await signIn(["staging"], "staging")
      const { AlertPanel } = await import("@/portals/admin/screens/automations/AlertPanel")
      const rows = Array.from({ length: 10 }, (_, i) => alert(i + 1))
      const html = await render(
        () => createElement(AlertPanel, { env: "staging", why: null, open: 12 }),
        (client) => client.setQueryData(["env", "staging", "admin", "alerts", "open", 1], { rows, total: 12, page: 1 }),
      )
      expect(html.match(/<h3/g)).toHaveLength(10)
      expect(html).toContain("Page 1 of 2")
      expect(html).toContain("Open (12)")
      expect(html).toMatch(/>High</)
      expect(html).toMatch(/>Normal</)
      expect(named(html, /aria-label="Previous page"/)[0]).toMatch(/\sdisabled=""/)
      expect(named(html, /aria-label="Next page"/)[0]).not.toMatch(/\sdisabled=""/)
      for (const tag of named(html, />Resolve</)) expect(tag).not.toMatch(/\sdisabled=""/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "names who resolved an alert, never their id",
    async () => {
      await signIn(["staging"], "staging")
      const { AlertRow } = await import("@/portals/admin/screens/automations/AlertPanel")
      const resolved = { ...alert(1), resolvedAt: "2026-12-05T09:00:00Z", resolvedBy: "4b1f0c2e-admin-id", note: "Source back up" }
      const row = (extra: Partial<Alert>) => render(() => createElement(AlertRow, { alert: { ...resolved, ...extra }, why: null, busy: false, onResolve: () => {} }))
      const named_ = await row({ resolvedByName: "Ada Admin" })
      expect(named_).toMatch(/by Ada Admin: Source back up/)
      expect(named_).not.toContain("4b1f0c2e")
      const anonymous = await row({ resolvedByName: null })
      expect(anonymous).not.toMatch(/\bby\b/)
      expect(anonymous).not.toContain("4b1f0c2e")
      expect(anonymous).toContain("Source back up")
    },
    RENDER_TIMEOUT,
  )
})
