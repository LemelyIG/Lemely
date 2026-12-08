import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Plan Task 12 markup: what each environment offers, status in words, a
 * blocked rollback named row by row, a half-done transfer offering Resume and
 * Abandon. Rendered from seeded queries; nothing is fetched.
 */

vi.mock("@/components/ui/modal", () => ({
  Modal: (p: { open: boolean; title: string; description?: string; children: ReactNode; footer?: ReactNode }) =>
    p.open ? createElement("div", { role: "dialog" }, createElement("h2", null, p.title), p.description, p.children, p.footer) : null,
}))

vi.mock("@/components/ui/toast", () => ({
  useToast: () => ({ toast: () => {} }),
  ToastProvider: ({ children }: { children: ReactNode }) => children,
}))

const RENDER_TIMEOUT = 30_000

let host: StubbedHost

beforeEach(() => {
  host = stubHost("admin.lemelyig.com")
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})))
  vi.stubGlobal("document", Object.assign(new EventTarget(), { visibilityState: "visible", documentElement: { dataset: {} } }))
  vi.stubGlobal("window", Object.assign(new EventTarget(), { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const changeset = (extra: Record<string, unknown>) => ({
  id: "c",
  position: 1,
  kind: "release",
  datasets: ["grade_boundaries"],
  summary: { grade_boundaries: { added: 1, changed: 0, removed: 0 } },
  reason: "",
  requestId: "r",
  revertsId: null,
  rolledBackBy: null,
  createdBy: "ada",
  createdAt: "2026-12-01T09:00:00+00:00",
  releaseNo: 1,
  kept: null,
  status: null,
  revertTargetId: null,
  ...extra,
})

const HISTORY = {
  rows: [
    changeset({ id: "c3", position: 3, releaseNo: 3, status: "live", revertTargetId: "c3" }),
    changeset({ id: "c2", position: 2, releaseNo: 2, status: "rolled_back", revertTargetId: "c2r" }),
    changeset({ id: "c1", position: 1, releaseNo: 1, status: "superseded", revertTargetId: "c1" }),
  ],
  total: 3,
  page: 1,
}

async function render(node: (mods: { client: QueryClient }) => ReactNode, seed: (client: QueryClient) => void = () => {}) {
  const { ToastProvider } = await import("@/components/ui/toast")
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  seed(client)
  return renderToStaticMarkup(
    createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, createElement(ToastProvider, null, node({ client })))),
  )
}

describe("release history", () => {
  it(
    "in production names each status in words and offers Roll back or Restore",
    async () => {
      const { ReleaseHistory } = await import("@/portals/admin/screens/releases/ReleaseHistory")
      const html = await render(
        () => createElement(ReleaseHistory, { env: "production", onAction: () => {} }),
        (client) => client.setQueryData(["env", "production", "admin", "releases", "history", 1], HISTORY),
      )
      for (const word of ["Live", "Rolled back", "Superseded"]) expect(html).toContain(`>${word}<`)
      expect(html).toContain('aria-label="Roll back R-0003"')
      expect(html).toContain('aria-label="Restore R-0002"')
      // R14: a superseded release can still be rolled back.
      expect(html).toContain('aria-label="Roll back R-0001"')
    },
    RENDER_TIMEOUT,
  )

  it(
    "in staging shows the same history with no rollback control (R17)",
    async () => {
      const { ReleaseHistory } = await import("@/portals/admin/screens/releases/ReleaseHistory")
      const html = await render(
        () => createElement(ReleaseHistory, { env: "staging", onAction: () => {} }),
        (client) => client.setQueryData(["env", "production", "admin", "releases", "history", 1], HISTORY),
      )
      expect(html).toContain("R-0003")
      expect(html).not.toMatch(/Roll back|Restore/)
    },
    RENDER_TIMEOUT,
  )
  it(
    "locks Roll back and Restore while another confirmation is out",
    async () => {
      const { ReleaseHistory } = await import("@/portals/admin/screens/releases/ReleaseHistory")
      const html = await render(
        () => createElement(ReleaseHistory, { env: "production", locked: true, onAction: () => {} }),
        (client) => client.setQueryData(["env", "production", "admin", "releases", "history", 1], HISTORY),
      )
      expect(html.match(/<button[^>]*aria-label="(Roll back|Restore) R-\d+"/g)?.length).toBe(3)
      expect(html.match(/<button[^>]*disabled=""[^>]*aria-label="(Roll back|Restore) R-\d+"|<button[^>]*aria-label="(Roll back|Restore) R-\d+"[^>]*disabled=""/g)?.length).toBe(3)
    },
    RENDER_TIMEOUT,
  )
})

const blocker = (keyId: string, reason: string, extra: Record<string, unknown> = {}) => ({
  dataset: "grade_boundaries",
  key: { subjectCode: "0580", paperNumber: 4, paperVariant: 2, sessionMonth: "may_june", sessionYear: 2024 },
  keyId,
  reason,
  byRelease: null,
  message: null,
  ...extra,
})

async function rollbackHtml(preview: unknown, env: "staging" | "production" = "production", op: "rollback" | "restore" = "rollback") {
  const { RollbackDialog } = await import("@/portals/admin/screens/releases/RollbackDialog")
  const { releaseKeys } = await import("@/portals/admin/screens/releases/releaseModel")
  return render(
    () => createElement(RollbackDialog, { env, action: { op, target: "c3", label: "R-0003" }, adminName: "Ada", onClose: () => {} }),
    (client) => client.setQueryData(releaseKeys.rollbackPreview("c3"), preview),
  )
}

describe("the rollback dialog", () => {
  it(
    "names the restore in a partial restore, never Undo",
    async () => {
      const html = await rollbackHtml({ previewSha256: "p1", counts: { undoable: 7, blocked: 1 }, blocked: [blocker("k1", "teacher")] }, "production", "restore")
      expect(html).toContain("Restore the other 7 rows and keep this one as it is")
      expect(html).toMatch(/<button[^>]*disabled=""[^>]*>[^<]*Restore R-0003/)
      expect(html).not.toContain("Undo")
    },
    RENDER_TIMEOUT,
  )
  it(
    "names every blocked row with its reason, and offers no whole rollback until a partial one is chosen",
    async () => {
      const html = await rollbackHtml({
        previewSha256: "p1",
        counts: { undoable: 40, blocked: 2 },
        blocked: [blocker("k1", "teacher"), blocker("k2", "changed", { byRelease: 4 })],
      })
      expect(html).toContain("0580/42 · s24")
      expect(html).toContain("R-0004")
      expect(html).toContain("The whole release can’t go back while these rows are blocked.")
      expect(html).toContain("Undo the other 40 rows and keep these as they are")
      // The action exists only as a disabled button until the partial box is ticked.
      expect(html).toMatch(/<button[^>]*disabled=""[^>]*>[^<]*Roll back R-0003/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "with nothing blocked offers the whole rollback",
    async () => {
      const html = await rollbackHtml({ previewSha256: "p1", counts: { undoable: 40, blocked: 0 }, blocked: [] })
      expect(html).not.toContain("Undo the other")
      expect(html).toMatch(/<button(?![^>]*disabled="")[^>]*>[^<]*Roll back R-0003/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "with every row blocked offers no action at all",
    async () => {
      const html = await rollbackHtml({ previewSha256: "p1", counts: { undoable: 0, blocked: 1 }, blocked: [blocker("k1", "teacher")] })
      expect(html).toContain("Every row is blocked, so nothing can go back.")
      expect(html).not.toMatch(/Roll back R-0003<\/button>|Undo the other/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "never opens outside production (R17)",
    async () => {
      const html = await rollbackHtml({ previewSha256: "p1", counts: { undoable: 40, blocked: 0 }, blocked: [] }, "staging")
      expect(html).toBe("")
    },
    RENDER_TIMEOUT,
  )
})

describe("the release builder", () => {
  const summary = (environment: string) => ({
    environment,
    writable: environment === "staging",
    datasets: [{ id: "grade_boundaries", label: "Grade boundaries", available: true, rows: 10, pendingDrafts: 0 }],
    schemaVersions: { grade_boundaries: 1 },
    liveRelease: null,
  })

  async function builderHtml(env: "staging" | "production", locked = false) {
    const { ReleaseBuilder } = await import("@/portals/admin/screens/releases/ReleaseBuilder")
    const { releaseKeys } = await import("@/portals/admin/screens/releases/releaseModel")
    return render(
      () => createElement(ReleaseBuilder, { env, adminName: "Ada", locked }),
      (client) => {
        client.setQueryData(releaseKeys.summary("staging"), summary("staging"))
        client.setQueryData(releaseKeys.summary("production"), summary("production"))
      },
    )
  }

  it(
    "locks the Include list while a rollback is in its window or sending",
    async () => {
      const fieldset = /<fieldset[^>]*>/
      expect((await builderHtml("production")).match(fieldset)?.[0]).not.toMatch(/disabled=""/)
      expect((await builderHtml("production", true)).match(fieldset)?.[0]).toMatch(/disabled=""/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "offers Resume and Abandon for a transfer a reload left half done",
    async () => {
      host.session.set("lemely.admin.release", JSON.stringify({ bundleId: "b1", transferId: "t1", datasets: ["grade_boundaries"] }))
      const html = await builderHtml("production")
      expect(html).toMatch(/>Resume</)
      expect(html).toMatch(/>Abandon</)
    },
    RENDER_TIMEOUT,
  )

  async function footerHtml(env: "staging" | "production", extra: Record<string, unknown>, busy = false) {
    const { ReleaseFooter } = await import("@/portals/admin/screens/releases/ReleaseFooter")
    const { releaseAction, NO_TICKS } = await import("@/portals/admin/screens/releases/releaseModel")
    const preview = {
      previewSha256: "p1",
      nextReleaseNo: 4,
      label: "R-0004",
      counts: { grade_boundaries: { added: 1, changed: 0, removed: 0 } },
      samples: [],
      checks: [{ code: "rows", level: "ok", message: "Rows read", count: 1 }],
      issues: [],
      impact: { students: 3, subjects: 1 },
      driftSha256: null,
      removalsSha256: null,
      committable: true,
      ...extra,
    }
    return render(() =>
      createElement(ReleaseFooter, { preview: preview as never, action: releaseAction(env, preview as never, NO_TICKS), busy, onRelease: () => {}, onSwitch: () => {} }),
    )
  }

  const releaseButton = /<button[^>]*>(?:(?!<\/button>).)*Release R-0004 to production/

  it(
    "in staging has no production write control, even with a releasable preview",
    async () => {
      const html = await footerHtml("staging", {})
      expect(html).toContain("Switch to production to release")
      expect(html).not.toMatch(releaseButton)
      // The one control there switches environments, so it is never a dead disabled button.
      expect(html).toMatch(/<button(?![^>]*disabled="")[^>]*>(?:(?!<\/button>).)*Switch to production to release/)
      expect(html).not.toMatch(/Roll back/)
    },
    RENDER_TIMEOUT,
  )

  it(
    "in production releases only a committable preview, and not while a confirmation is out",
    async () => {
      const enabled = (html: string) => releaseButton.test(html) && !/<button[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Release R-0004 to production/.test(html)
      expect(enabled(await footerHtml("production", {}))).toBe(true)
      expect(enabled(await footerHtml("production", {}, true))).toBe(false)
      expect(enabled(await footerHtml("production", { committable: false, checks: [{ code: "x", level: "error", message: "Broken rows", count: 2 }] }))).toBe(false)
      expect(enabled(await footerHtml("production", { driftSha256: "d1" }))).toBe(false)
    },
    RENDER_TIMEOUT,
  )
})
