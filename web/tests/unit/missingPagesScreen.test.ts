import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"

import type { FeatureSwitch, HistoryRow, MissingPagesState } from "../../src/lib/missing-pages-api"
import {
  DrainDialogBody,
  type DrainPhase,
  MissingPagesView,
  type MissingPagesViewProps,
  SwitchDialogBody,
} from "../../src/portals/admin/screens/MissingPages"
import { switchEffect } from "../../src/lib/missing-pages-api"
import { platformAdminRoute } from "../../src/portals/admin"
import { platformNavItems } from "../../src/portals/admin/data"

/*
 * S6 · the missing-pages panel. Renders every state of the pure view and dialog bodies
 * (Modal portals can't render statically) and checks the words: plain, counted, and free
 * of internal names, epochs, ids and error codes.
 */

const INTERNAL = /missing_pages|epoch|drain_|busy_retry|not_draining|switch_on|switch_off|row-\d|u-\d|emailed/i

const sw = (over: Partial<FeatureSwitch> = {}): FeatureSwitch => ({
  name: "missing_pages",
  enabled: true,
  draining: false,
  epoch: 7,
  changedAt: "2026-12-01T09:30:00Z",
  changedBy: { id: "u-1", name: "Sara Ali" },
  ...over,
})

const row = (over: Partial<HistoryRow> = {}): HistoryRow => ({
  id: "row-1",
  at: "2026-12-03T14:05:00Z",
  lastAt: "2026-12-03T14:05:00Z",
  admin: { id: "u-1", name: "Sara Ali" },
  switch: "missing_pages_mcq",
  action: "switch_off",
  before: { enabled: true, draining: false, epoch: 6 },
  after: { enabled: false, draining: true, epoch: 7 },
  reason: "Too many wrong MCQ results",
  ...over,
})

function view(state: MissingPagesState, over: Partial<MissingPagesViewProps> = {}) {
  return renderToStaticMarkup(
    createElement(MissingPagesView, {
      state,
      hasMore: false,
      onLoadMore: () => {},
      onToggle: () => {},
      onClearOut: () => {},
      ...over,
    }),
  )
}

const text = (html: string) => html.replace(/<[^>]+>/g, " ")

describe("MissingPagesView", () => {
  it("shows both switches in order with plain states and themed switch controls", () => {
    const html = view({
      switches: [sw({ name: "missing_pages_mcq" }), sw()],
      history: { rows: [row()], nextCursor: null },
    })
    expect(html.indexOf("Missing-pages marking</h3>")).toBeLessThan(html.indexOf("Multiple-choice papers</h3>"))
    expect(html.match(/role="switch"/g)).toHaveLength(2)
    expect(html).not.toMatch(/type="checkbox"|<select/)
    expect(text(html)).toContain("multiple-choice papers included")
    expect(text(html)).not.toMatch(INTERNAL)
  })

  it("off and draining shows the clear-out box with the paper count", () => {
    const html = view(
      { switches: [sw(), sw({ name: "missing_pages_mcq", enabled: false, draining: true })], history: { rows: [], nextCursor: null } },
      { extra: { missing_pages_mcq: { toClear: 14 } } },
    )
    expect(html).toContain("Off, results to clear out")
    expect(html).toContain("14 papers still to clear out")
    expect(html).toMatch(/<button[^>]*>Clear out<\/button>/)
    expect(html).not.toContain("coming soon")
  })

  it("nothing left to clear out: no Clear out button", () => {
    const html = view(
      { switches: [sw({ enabled: false, draining: true })], history: { rows: [], nextCursor: null } },
      { extra: { missing_pages: { toClear: 0, nothingLeft: true } } },
    )
    expect(html).toContain("Nothing left to clear out")
    expect(html).not.toMatch(/>Clear out<\/button>/)
  })

  it("501 disables Clear out and says it's coming soon", () => {
    const html = view(
      { switches: [sw({ enabled: false, draining: true })], history: { rows: [], nextCursor: null } },
      { extra: { missing_pages: { unavailable: true } } },
    )
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Clear out<\/button>/)
    expect(html).toContain("Clearing out from here is coming soon.")
  })

  it("notes MCQ has no effect while main is off", () => {
    const html = view({
      switches: [sw({ enabled: false }), sw({ name: "missing_pages_mcq" })],
      history: { rows: [], nextCursor: null },
    })
    expect(html).toContain("The main switch is off, so this has no effect right now.")
  })

  it("first run: never-changed switches and an explanation instead of history", () => {
    const fresh = { epoch: 0, changedAt: null, changedBy: null, enabled: false, missing: true }
    const html = view({
      switches: [sw(fresh), sw({ ...fresh, name: "missing_pages_mcq" })],
      history: { rows: [], nextCursor: null },
    })
    expect(html).toContain("Nothing has changed yet")
    expect(html).toContain("marks the questions it can see")
    expect(html).toContain("Never changed.")
    expect(html).not.toContain("Load more")
  })

  it("history rows: who, when, switch, what changed, reason; loads more by cursor", () => {
    const html = view(
      {
        switches: [sw()],
        history: {
          rows: [
            row(),
            row({ id: "row-2", admin: null, switch: "missing_pages", action: "drain", after: { enabled: false, draining: false, epoch: 7, done: true, records: 3 } }),
          ],
          nextCursor: "c1",
        },
      },
      { moreRows: [row({ id: "row-3", action: "switch_on", reason: "Fixed" })], hasMore: true },
    )
    const t = text(html)
    expect(t).toContain("Turned off")
    expect(t).toContain("Cleared out: 3 papers")
    expect(t).toContain("Turned on")
    expect(t).toContain("A former admin")
    expect(t).toContain("Sara Ali")
    expect(t).toContain("3 Dec 2026")
    expect(t).toContain("Too many wrong MCQ results")
    expect(html.match(/<li /g)).toHaveLength(3)
    expect(html).toContain("Load more")
    expect(t).not.toMatch(INTERNAL)
  })

  it("shows a load-more failure in words", () => {
    const html = view({ switches: [sw()], history: { rows: [row()], nextCursor: "c" } }, { hasMore: true, loadMoreError: "Couldn't load more history." })
    expect(html).toContain('role="alert"')
  })
})

describe("dialogs", () => {
  const noop = () => {}

  it("switch dialog explains the effect and asks for a reason", () => {
    const html = renderToStaticMarkup(
      createElement(SwitchDialogBody, { name: "missing_pages", next: false, blockedByDrain: false, reason: "", onReason: noop }),
    )
    expect(html).toContain("stops straight away for every school")
    expect(html).toContain("Reason")
    expect(html).toContain("Shown in the history")
    expect(switchEffect("missing_pages_mcq", false)).toContain("papers whose type can't be confirmed")
    expect(switchEffect("missing_pages", true)).toContain("don't come back")
  })

  it("turning on while a clear-out is due says to clear out first", () => {
    const html = renderToStaticMarkup(
      createElement(SwitchDialogBody, { name: "missing_pages", next: true, blockedByDrain: true, reason: "", onReason: noop }),
    )
    expect(html).toContain("Use Clear out first")
    expect(html).not.toContain("Reason")
  })

  const body = (phase: DrainPhase) =>
    text(renderToStaticMarkup(createElement(DrainDialogBody, { name: "missing_pages_mcq", phase, reason: "", onReason: noop })))
  const totals = { records: 12, publicationsRetired: 9, restorableFinalised: 0, generationsWithdrawn: 1, claimsSuperseded: 0, runsReleased: 2, notices: 9 }
  const pv = { epoch: 8, pending: true, records: 12, livePublications: 9, restorablePublications: 0, generationsToWithdraw: 1, claimsToSupersede: 0, blockers: 0, notices: 9, owners: 4, students: 5 }

  it("drain confirm lists the preview counts and never says emailed", () => {
    const t = body({
      kind: "confirm",
      preview: pv,
    })
    expect(t).toContain("12 papers")
    expect(t).toContain("9 results that students can see now will be withdrawn.")
    expect(t).toContain("4 uploaders and 5 students will see a notice on the paper in the app.")
    expect(t).toContain("No email is sent")
    expect(t).toContain("Reason")
    expect(t).not.toMatch(INTERNAL)
  })

  it("drain phases read plainly", () => {
    expect(body({ kind: "running", progress: { totals: { ...totals, records: 3 }, remaining: 9 } })).toContain("3 of 12 papers cleared out")
    expect(body({ kind: "done", totals })).toContain("12 papers cleared out.")
    expect(body({ kind: "done", totals })).toContain("2 papers went back to ordinary marking.")
    expect(body({ kind: "confirm", preview: pv, stale: true })).toContain("check the counts again")
    expect(body({ kind: "confirm", preview: pv })).not.toContain("check the counts again")
    expect(body({ kind: "blocked", blockers: 3, totals })).toContain("3 papers are in a state")
    expect(body({ kind: "blocked", blockers: 2, totals })).toContain("2 papers are in a state")
    expect(body({ kind: "busy", totals })).toContain("Try again in a few seconds")
    expect(body({ kind: "unavailable" })).toContain("coming soon")
    expect(body({ kind: "nothing" })).toContain("Nothing left to clear out")
    expect(body({ kind: "preview-busy" })).toContain("Try again in a few seconds")
    expect(body({ kind: "failed", totals })).toContain("Nothing was lost")
  })
})

describe("admin wiring", () => {
  it("has a nav item and a titled route", () => {
    expect(platformNavItems.some((n) => n.to === "/platform/missing-pages")).toBe(true)
    const child = platformAdminRoute.children?.find((c) => c.path === "missing-pages")
    expect((child?.handle as { title?: string } | undefined)?.title).toBeTruthy()
  })
})
