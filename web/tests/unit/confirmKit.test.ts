import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { stubHost, type StubbedHost } from "./support/adminHost"
import type { ConfirmController, ConfirmState } from "@/portals/admin/confirm/confirmMachine"

/*
 * Review Focus 2 and 5: a production release, rollback or restore lands once or
 * not at all, and an environment switch, a replaced session or an expired
 * elevation before the send means nothing is sent. Every case runs for the four
 * confirmations that share the kit.
 */

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))
// No DOM here: render the dialog's parts in place of the portal.
vi.mock("@/components/ui/modal", () => ({
  Modal: (p: { open: boolean; title: string; description?: string; children: ReactNode; footer?: ReactNode }) =>
    p.open ? createElement("div", { role: "dialog" }, createElement("h2", null, p.title), p.description, p.children, p.footer) : null,
}))

type Machine = typeof import("@/portals/admin/confirm/confirmMachine")
type Copy = typeof import("@/portals/admin/confirm/confirmCopy")
type Subject = import("@/portals/admin/confirm/confirmCopy").ConfirmSubject

let host: StubbedHost
let machine: Machine
let copyMod: Copy
let api: typeof import("@/lib/api")
let storage: typeof import("@/lib/auth/storage")
let envSwitch: typeof import("@/lib/adminEnvSwitch")
let adminEnv: typeof import("@/lib/adminEnv")
let page: EventTarget & { visibilityState: "visible" | "hidden" }

const subjects: [string, Subject][] = [
  [
    "release",
    { op: "release", releaseNo: "R-0004", counts: { grade_boundaries: { added: 12, changed: 3, removed: 1 } }, students: 1240, drift: 2, kept: 5 },
  ],
  ["full rollback", { op: "rollback", releaseNo: "R-0004", undoable: 40, blocked: [], partial: false }],
  [
    "partial rollback",
    {
      op: "rollback",
      releaseNo: "R-0004",
      undoable: 38,
      blocked: [
        { dataset: "mark_schemes", key: "0580/22/s24", reason: "teacher", byRelease: null },
        { dataset: "grade_boundaries", key: "0580 s24", reason: "changed", byRelease: "R-0005" },
      ],
      partial: true,
    },
  ],
  ["restore", { op: "restore", releaseNo: "R-0003", undoable: 12, blocked: [], partial: false }],
]

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date", "performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] })
  host = stubHost("admin.lemelyig.com")
  host.session.set("lemely.admin.env", "production")
  page = Object.assign(new EventTarget(), {
    visibilityState: "visible" as "visible" | "hidden",
    documentElement: { dataset: {} as Record<string, string> },
  })
  vi.stubGlobal("document", page)
  vi.stubGlobal("window", new EventTarget())
  machine = await import("@/portals/admin/confirm/confirmMachine")
  copyMod = await import("@/portals/admin/confirm/confirmCopy")
  api = await import("@/lib/api")
  storage = await import("@/lib/auth/storage")
  envSwitch = await import("@/lib/adminEnvSwitch")
  adminEnv = await import("@/lib/adminEnv")
  storage.setSession({ accessToken: "a.b.c", refreshToken: "ada-refresh", userId: "ada", role: "platform_admin" }, "production")
  storage.setSession({ accessToken: "a.b.c", refreshToken: "ada-refresh-s", userId: "ada", role: "platform_admin" }, "staging")
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function setVisibility(state: "visible" | "hidden"): void {
  page.visibilityState = state
  page.dispatchEvent(new Event("visibilitychange"))
}

interface Rig {
  c: import("@/portals/admin/confirm/confirmMachine").ConfirmController
  submit: ReturnType<typeof vi.fn>
  check: ReturnType<typeof vi.fn>
  phase(): string
  state(): import("@/portals/admin/confirm/confirmMachine").ConfirmState
  elevation: { left: number }
  skew: { ms: number }
}

// Rendering tests import the icon set cold, which is slow when the full suite loads every worker.
const RENDER_TIMEOUT = 30_000

function rig(submitImpl: (signal?: AbortSignal) => Promise<unknown> = () => Promise.resolve({ id: "cs1" })): Rig {
  const elevation = { left: 600 }
  const skew = { ms: 0 }
  const submit = vi.fn(submitImpl)
  const check = vi.fn(() => Promise.resolve({ landed: true, result: { id: "cs1" } }))
  const c = machine.createConfirmController({
    submit,
    check,
    elevation: () => elevation.left,
    now: () => performance.now() + skew.ms,
  })
  c.start()
  return { c, submit, check, phase: () => c.getSnapshot().state.phase, state: () => c.getSnapshot().state, elevation, skew }
}

/** Opens, reads 3,000 ms, confirms. */
function toWindow(r: Rig): void {
  r.c.open()
  vi.advanceTimersByTime(3000)
  r.c.confirm()
  expect(r.phase()).toBe("window")
}

describe.each(subjects)("%s", (_name, subject) => {
  const copy = () => copyMod.confirmCopy(subject)

  it("needs 3,000 ms of visible reading before confirm", () => {
    const r = rig()
    r.c.open()
    vi.advanceTimersByTime(2999)
    r.c.confirm()
    expect(r.phase()).toBe("reading")
    vi.advanceTimersByTime(1)
    r.c.confirm()
    expect(r.phase()).toBe("window")
  })

  it("sends nothing at 9,999 ms and once at 10,000 ms", async () => {
    const r = rig()
    toWindow(r)
    vi.advanceTimersByTime(9999)
    expect(r.submit).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(r.submit).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(r.submit).toHaveBeenCalledTimes(1)
    expect(r.phase()).toBe("done")
  })

  it("sends once on a double click or a held Enter", async () => {
    const r = rig()
    r.c.open()
    for (let t = 0; t < 3200; t += 30) {
      r.c.confirm()
      vi.advanceTimersByTime(30)
    }
    r.c.confirm()
    r.c.confirm()
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.submit).toHaveBeenCalledTimes(1)
  })

  it("sends once however it is pressed while the answer is out", async () => {
    let answer: (value: unknown) => void = () => {}
    const r = rig(() => new Promise((resolve) => (answer = resolve)))
    toWindow(r)
    vi.advanceTimersByTime(10_000)
    expect(r.phase()).toBe("sending")
    for (let i = 0; i < 5; i++) {
      vi.advanceTimersByTime(300)
      r.c.confirm()
      r.c.cancel()
      r.c.open()
      r.c.elevated(Symbol())
      r.c.changed()
      r.c.dismiss()
    }
    answer({ id: "cs1" })
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.submit).toHaveBeenCalledTimes(1)
    expect(r.phase()).toBe("done")
  })

  it("sends nothing after Cancel in the last millisecond", async () => {
    const r = rig()
    toWindow(r)
    vi.advanceTimersByTime(9999)
    r.c.cancel()
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.submit).not.toHaveBeenCalled()
    expect(r.state()).toEqual({ phase: "cancelled", reason: "user" })
  })

  it("does not count 4 s hidden during reading", () => {
    const r = rig()
    r.c.open()
    vi.advanceTimersByTime(1000)
    setVisibility("hidden")
    vi.advanceTimersByTime(4000)
    setVisibility("visible")
    vi.advanceTimersByTime(1999)
    r.c.confirm()
    expect(r.phase()).toBe("reading")
    vi.advanceTimersByTime(1)
    r.c.confirm()
    expect(r.phase()).toBe("window")
  })

  it("cancels on a late tick or a page hidden in the window, with the operation's words", async () => {
    for (const late of [true, false]) {
      const r = rig()
      toWindow(r)
      vi.advanceTimersByTime(4000)
      if (late) r.skew.ms += 2500
      else setVisibility("hidden")
      vi.advanceTimersByTime(250)
      setVisibility("visible")
      await vi.advanceTimersByTimeAsync(20_000)
      expect(r.submit).not.toHaveBeenCalled()
      expect(r.state()).toEqual({ phase: "cancelled", reason: "background" })
      r.c.stop()
    }
    const expected = { release: "Not released", rollback: "Not rolled back", restore: "Not restored" }[subject.op]
    expect(copy().cancelledText("background")).toBe(`${expected}: the page was in the background.`)
  })

  it("holds the window while the leave question is open: nothing sent, switch refused; Stay gives a fresh 10 s", async () => {
    const r = rig()
    toWindow(r)
    vi.advanceTimersByTime(9000)
    r.c.hold()
    expect(r.phase()).toBe("held")
    vi.advanceTimersByTime(60_000)
    expect(r.submit).not.toHaveBeenCalled()
    expect(await envSwitch.switchAdminEnv("staging")).toBe("unsaved")
    expect(copy().heldText).toMatch(/paused\. Nothing has been sent\.$/)
    r.c.resume()
    expect(r.phase()).toBe("window")
    vi.advanceTimersByTime(9999)
    expect(r.submit).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(r.submit).toHaveBeenCalledTimes(1)
  })

  it("leaving from the held window sends nothing", () => {
    const r = rig()
    toWindow(r)
    r.c.hold()
    r.c.cancel("left")
    vi.advanceTimersByTime(30_000)
    expect(r.phase()).toBe("cancelled")
    expect(r.submit).not.toHaveBeenCalled()
  })

  it("refuses an environment switch in the window and while sending, and sends in production", async () => {
    let answer: (v: unknown) => void = () => {}
    const r = rig(() => new Promise((resolve) => (answer = resolve)))
    toWindow(r)
    expect(await envSwitch.switchAdminEnv("staging")).toBe("unsaved")
    vi.advanceTimersByTime(10_000)
    expect(r.phase()).toBe("sending")
    expect(await envSwitch.switchAdminEnv("staging")).toBe("unsaved")
    expect(adminEnv.activeEnv()).toBe("production")
    answer({ id: "cs1" })
    await vi.advanceTimersByTimeAsync(0)
    expect(r.phase()).toBe("done")
    expect(r.submit).toHaveBeenCalledTimes(1)
  })

  it("cancels when the environment switches before the window", async () => {
    const r = rig()
    r.c.open()
    vi.advanceTimersByTime(3000)
    // What `switchAdminEnv` does once nothing refuses it (its fade needs a DOM).
    adminEnv.setAdminEnv("staging")
    r.c.confirm()
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.state()).toEqual({ phase: "cancelled", reason: "env" })
    expect(r.submit).not.toHaveBeenCalled()
  })

  it("cancels when the session is replaced or signed out in the window", async () => {
    for (const change of ["replace", "signout"]) {
      const r = rig()
      toWindow(r)
      vi.advanceTimersByTime(2000)
      if (change === "replace") {
        storage.setSession({ accessToken: "x.y.z", refreshToken: `bob-${change}`, userId: "bob", role: "platform_admin" }, "production")
      } else {
        storage.clearSession("production")
      }
      await vi.advanceTimersByTimeAsync(20_000)
      expect(r.state()).toEqual({ phase: "cancelled", reason: "session" })
      expect(r.submit).not.toHaveBeenCalled()
      r.c.stop()
      storage.setSession({ accessToken: "a.b.c", refreshToken: "ada-refresh", userId: "ada", role: "platform_admin" }, "production")
    }
  })

  it("cancels when the elevation ends in the window", async () => {
    const r = rig()
    toWindow(r)
    vi.advanceTimersByTime(2000)
    r.elevation.left = 0
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.state()).toEqual({ phase: "cancelled", reason: "elevation" })
    expect(r.submit).not.toHaveBeenCalled()
  })

  it("ignores closed and superseded password attempts and counts only visible reading time", () => {
    const r = rig()
    r.elevation.left = 0
    r.c.open()
    const closed = r.c.beginReauth()!
    r.c.cancel()
    r.c.open()
    r.c.elevated(closed)
    expect(r.phase()).toBe("reauth")
    const superseded = r.c.beginReauth()!
    const active = r.c.beginReauth()!
    r.c.elevated(superseded)
    expect(r.phase()).toBe("reauth")
    setVisibility("hidden")
    r.c.elevated(active)
    vi.advanceTimersByTime(1000)
    r.c.changed()
    vi.advanceTimersByTime(4000)
    expect(r.phase()).toBe("reading")
    setVisibility("visible")
    vi.advanceTimersByTime(2999)
    expect(r.phase()).toBe("reading")
    vi.advanceTimersByTime(1)
    expect(r.phase()).toBe("ready")
  })

  it("asks for a fresh sign-in when elevation is missing or under 30 s", () => {
    const r = rig()
    r.elevation.left = 0
    r.c.open()
    expect(r.state()).toEqual({ phase: "reauth", resend: false })
    r.elevation.left = 29
    r.c.elevated(r.c.beginReauth()!)
    vi.advanceTimersByTime(3000)
    r.c.confirm()
    expect(r.state()).toEqual({ phase: "reauth", resend: false })
    r.elevation.left = 600
    r.c.elevated(r.c.beginReauth()!)
    vi.advanceTimersByTime(3000)
    r.c.confirm()
    expect(r.phase()).toBe("window")
  })

  it("resends the same body once after elevation_required, after reading and the window again", async () => {
    const refusal = new api.ApiError(403, "no", { code: "elevation_required" })
    const r = rig()
    r.submit.mockImplementationOnce(() => Promise.reject(refusal))
    toWindow(r)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(r.state()).toEqual({ phase: "reauth", resend: true })
    r.c.elevated(r.c.beginReauth()!)
    await vi.advanceTimersByTimeAsync(0)
    expect(r.submit).toHaveBeenCalledTimes(1)
    r.c.confirm()
    expect(r.phase()).toBe("reading")
    await vi.advanceTimersByTimeAsync(3000)
    r.c.confirm()
    expect(r.phase()).toBe("window")
    await vi.advanceTimersByTimeAsync(9_999)
    expect(r.submit).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(r.submit).toHaveBeenCalledTimes(2)
    expect(r.phase()).toBe("done")

    const twice = rig(() => Promise.reject(refusal))
    toWindow(twice)
    await vi.advanceTimersByTimeAsync(10_000)
    twice.c.elevated(twice.c.beginReauth()!)
    await vi.advanceTimersByTimeAsync(3000)
    twice.c.confirm()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(twice.submit).toHaveBeenCalledTimes(2)
    expect(twice.state()).toEqual({ phase: "failed", error: "elevation_required" })
  })

  it("goes to unknown on a lost answer and only checks again", async () => {
    const r = rig(() => Promise.reject(new api.ApiError(0, "network")))
    toWindow(r)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(r.state()).toEqual({ phase: "unknown", checking: false })
    r.c.open()
    expect(r.phase()).toBe("unknown")
    r.c.check()
    r.c.check()
    r.c.dismiss()
    expect(r.phase()).toBe("unknown")
    await vi.advanceTimersByTimeAsync(0)
    expect(r.check).toHaveBeenCalledTimes(1)
    expect(r.phase()).toBe("done")
    expect(r.submit).toHaveBeenCalledTimes(1)
    const words = JSON.stringify(copy())
    expect(words).not.toMatch(/(Release|Roll back|Restore) again/i)
  })

  it("lets an unanswered send be closed without sending anything more", async () => {
    const r = rig(() => Promise.reject(new api.ApiError(0, "network")))
    toWindow(r)
    await vi.advanceTimersByTimeAsync(10_000)
    r.c.dismiss()
    expect(r.phase()).toBe("idle")
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.submit).toHaveBeenCalledTimes(1)
    expect(r.check).not.toHaveBeenCalled()
  })

  it("aborts the request it sent when the screen stops (route change, unmount)", async () => {
    let signal: AbortSignal | undefined
    const r = rig()
    r.submit.mockImplementation((given?: AbortSignal) => {
      signal = given
      return new Promise(() => {})
    })
    toWindow(r)
    vi.advanceTimersByTime(10_000)
    expect(r.phase()).toBe("sending")
    expect(signal?.aborted).toBe(false)
    r.c.stop()
    expect(signal?.aborted).toBe(true)
  })

  it("cancels a confirmation not yet sent on route change or pagehide", async () => {
    const r = rig()
    toWindow(r)
    r.c.stop()
    const p = rig()
    toWindow(p)
    window.dispatchEvent(new Event("pagehide"))
    await vi.advanceTimersByTimeAsync(20_000)
    expect([r.state(), p.state()]).toEqual([
      { phase: "cancelled", reason: "left" },
      { phase: "cancelled", reason: "left" },
    ])
    expect(r.submit).not.toHaveBeenCalled()
    expect(p.submit).not.toHaveBeenCalled()
  })

  it("resets on a changed preview or choice", async () => {
    const r = rig()
    r.c.open()
    vi.advanceTimersByTime(3000)
    r.c.changed()
    r.c.confirm()
    expect(r.phase()).toBe("reading")
    vi.advanceTimersByTime(3000)
    r.c.confirm()
    r.c.changed()
    await vi.advanceTimersByTimeAsync(20_000)
    expect(r.state()).toEqual({ phase: "cancelled", reason: "changed" })
    expect(r.submit).not.toHaveBeenCalled()
  })

  it("renders all its copy, no text input, and nothing about recalculating", { timeout: RENDER_TIMEOUT }, async () => {
    const { CountdownConfirmDialog } = await import("@/portals/admin/confirm/CountdownConfirmDialog")
    const { CancelWindowToast } = await import("@/portals/admin/confirm/CancelWindowToast")
    const c = copy()
    const dialog = renderToStaticMarkup(
      createElement(CountdownConfirmDialog, { open: true, copy: c, msLeft: 2000, onConfirm: () => {}, onCancel: () => {} }),
    )
    const toast = renderToStaticMarkup(
      createElement(CancelWindowToast, { text: c.windowText(9), announce: c.windowText(10), msLeft: 9000, onCancel: () => {} }),
    )
    const html = dialog + toast
    for (const text of [c.title, ...c.lines.map((l) => l.text), ...c.blocked, c.action, c.windowText(9)]) {
      expect(html).toContain(text.replace(/’/g, "’"))
    }
    expect(html).not.toMatch(/<input/)
    expect(html).not.toMatch(/recalculat/i)
    expect(dialog).toMatch(/<button[^>]*data-autofocus[^>]*>Cancel<\/button>/)
    expect(dialog).toMatch(/<button[^>]*disabled=""[^>]*>/)
    const ready = renderToStaticMarkup(
      createElement(CountdownConfirmDialog, { open: true, copy: c, msLeft: 0, onConfirm: () => {}, onCancel: () => {} }),
    )
    expect(ready).not.toMatch(/disabled=""/)
  })
})

describe("exact copy", () => {
  it("words a release as the plan says", () => {
    const c = copyMod.confirmCopy(subjects[0][1])
    expect(c.title).toBe("Release R-0004 to production?")
    expect(c.lines.map((l) => l.text)).toEqual([
      "Grade boundaries +12 added, 3 changed, 1 removed.",
      "About 1,240 students take these subjects. They see the new data on their next page load.",
      "2 rows changed only in production are replaced.",
      "5 rows uploaded by teachers stay as they are.",
      "Papers already marked keep the grade they were given.",
      "You can roll this release back from Releases.",
    ])
    expect(c.action).toBe("Release to production")
    expect(c.windowText(9)).toBe("Releasing R-0004 to production in 9s")
  })

  it("words rollback, partial rollback and restore", () => {
    expect(copyMod.confirmCopy(subjects[1][1]).title).toBe("Roll back R-0004 in production?")
    const partial = copyMod.confirmCopy(subjects[2][1])
    expect(partial.action).toBe("Undo the other 38 rows")
    expect(partial.blocked).toEqual(["Mark schemes 0580/22/s24: uploaded by a teacher", "Grade boundaries 0580 s24: changed again by R-0005"])
    expect(partial.windowText(9)).toBe("Rolling back R-0004 in production in 9s")
    const restore = copyMod.confirmCopy(subjects[3][1])
    expect(restore.title).toBe("Restore R-0003 in production?")
    expect(copyMod.confirmCopy({ ...subjects[2][1], op: "restore" } as Subject).action).toBe("Restore the other 38 rows")
    expect(restore.windowText(3)).toBe("Restoring R-0003 in production in 3s")
  })

  it("words one row in the singular", () => {
    const lines = (subject: Subject) => copyMod.confirmCopy(subject).lines.map((l) => l.text)
    const one = [{ dataset: "mark_schemes" as const, key: "0580/22/s24", reason: "teacher" as const, byRelease: null }]
    expect(lines({ op: "release", releaseNo: "R-0004", counts: {}, students: 1240, drift: 1, kept: 1 })).toEqual(
      expect.arrayContaining(["1 row changed only in production is replaced.", "1 row uploaded by teachers stays as it is."]),
    )
    expect(lines({ op: "rollback", releaseNo: "R-0004", undoable: 1, blocked: one, partial: true })).toEqual(
      expect.arrayContaining(["1 row goes back to how it was before R-0004.", "1 row stays as it is:"]),
    )
    expect(lines({ op: "restore", releaseNo: "R-0003", undoable: 1, blocked: [], partial: false })).toContain("1 row goes back to how R-0003 left it.")
    expect(copyMod.confirmCopy({ op: "rollback", releaseNo: "R-0004", undoable: 1, blocked: one, partial: true }).action).toBe("Undo the other row")
    expect(lines({ op: "rollback", releaseNo: "R-0004", undoable: 2, blocked: [], partial: false })).toContain("2 rows go back to how they were before R-0004.")
  })

  it("words the environment refusals plainly", async () => {
    const { releaseRefusal } = await import("@/lib/adminRelease")
    const inProd = new api.ApiError(409, "x", { code: "release_in_production" })
    const inStaging = new api.ApiError(409, "x", { code: "edit_in_staging" })
    expect(releaseRefusal(inProd)).toBe("This only works while production is the environment in use. Switch to production, then try again.")
    expect(releaseRefusal(inStaging)).toBe("Releases are built from staging. Switch to staging, then try again.")
    expect(releaseRefusal(new api.ApiError(409, "x", { code: "something_else" }))).toBeNull()
    expect(copyMod.confirmCopy(subjects[0][1]).failedText(inProd)).toBe(
      "Not released: this only works while production is the environment in use. Switch to production, then try again.",
    )
  })

  it("says what follows a fresh sign-in that a resend waits on", () => {
    expect(copyMod.confirmCopy(subjects[0][1]).againText).toBe(
      "Production asked you to sign in again, so R-0004 was not released. Next: you’ll read and confirm Release R-0004 again.",
    )
    expect(copyMod.confirmCopy(subjects[1][1]).againText).toBe(
      "Production asked you to sign in again, so R-0004 was not rolled back. Next: you’ll read and confirm the rollback of R-0004 again.",
    )
    expect(copyMod.confirmCopy(subjects[3][1]).againText).toBe(
      "Production asked you to sign in again, so R-0003 was not restored. Next: you’ll read and confirm the restore of R-0003 again.",
    )
  })
})

describe("ReauthDialog", () => {
  it("has one password field and the plan's words", { timeout: RENDER_TIMEOUT }, async () => {
    const { ReauthDialog } = await import("@/portals/admin/confirm/ReauthDialog")
    const html = renderToStaticMarkup(createElement(ReauthDialog, { open: true, name: "Ada Admin", beginReauth: () => Symbol(), onElevated: () => {}, onCancel: () => {} }))
    expect(html).toContain("Confirm it’s you")
    expect(html).toContain("Production actions need a fresh sign-in. You stay elevated for 10 minutes, then Lemely asks again.")
    expect(html).toContain("Password for Ada Admin")
    const inputs = html.match(/<input[^>]*>/g) ?? []
    expect(inputs).toHaveLength(1)
    expect(inputs[0]).toMatch(/type="password"/)
    expect(inputs[0]).toMatch(/autoComplete="current-password"|autocomplete="current-password"/)
    expect(inputs[0]).not.toMatch(/value="[^"]/)
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>.*Continue/)
  })
})

describe("ConfirmFlow", () => {
  const stub = (state: ConfirmState) =>
    ({ env: "production", subscribe: () => () => {}, getSnapshot: () => ({ state, now: 0 }), check() {}, dismiss() {} }) as unknown as ConfirmController

  it("tells the admin a resend follows the fresh sign-in, and only then", { timeout: RENDER_TIMEOUT }, async () => {
    const { ConfirmFlow } = await import("@/portals/admin/confirm/ConfirmFlow")
    const copy = copyMod.confirmCopy(subjects[0][1])
    const again = renderToStaticMarkup(createElement(ConfirmFlow, { controller: stub({ phase: "reauth", resend: true }), copy, adminName: "Ada" }))
    expect(again).toContain("Confirm it’s you")
    expect(again).toContain("Next: you’ll read and confirm Release R-0004 again.")
    const first = renderToStaticMarkup(createElement(ConfirmFlow, { controller: stub({ phase: "reauth", resend: false }), copy, adminName: "Ada" }))
    expect(first).toContain("Confirm it’s you")
    expect(first).not.toContain("Next:")
  })

  it("lets an unanswered send be closed, pointing at the history, but not mid-check", { timeout: RENDER_TIMEOUT }, async () => {
    const { ConfirmFlow } = await import("@/portals/admin/confirm/ConfirmFlow")
    const copy = copyMod.confirmCopy(subjects[0][1])
    const open = renderToStaticMarkup(createElement(ConfirmFlow, { controller: stub({ phase: "unknown", checking: false }), copy, adminName: "Ada" }))
    expect(open).toContain("Check again")
    expect(open).toMatch(/>Close and check history later</)
    const checking = renderToStaticMarkup(createElement(ConfirmFlow, { controller: stub({ phase: "unknown", checking: true }), copy, adminName: "Ada" }))
    expect(checking).not.toContain("Close and check history later")
  })
})

describe("controller lifecycle", () => {
  it("opened while the page is hidden, the read lock waits for the page to show", async () => {
    const r = rig()
    page.visibilityState = "hidden"
    r.c.open()
    await vi.advanceTimersByTimeAsync(5000)
    expect(r.phase()).toBe("reading")
    setVisibility("visible")
    await vi.advanceTimersByTimeAsync(2999)
    expect(r.phase()).toBe("reading")
    await vi.advanceTimersByTimeAsync(1)
    expect(r.phase()).toBe("ready")
  })

  it("picks up a new sign-in when opened again after a cancel", async () => {
    const r = rig()
    r.c.open()
    storage.setSession({ accessToken: "a.b.c", refreshToken: "ada-again", userId: "ada", role: "platform_admin" }, "production")
    await vi.advanceTimersByTimeAsync(250)
    expect(r.state()).toEqual({ phase: "cancelled", reason: "session" })
    r.c.open()
    await vi.advanceTimersByTimeAsync(3000)
    expect(r.phase()).toBe("ready")
  })
})

describe("keys", () => {
  it("a held key never decides: repeats are swallowed, the first press is not", async () => {
    const { ignoreRepeat } = await import("@/portals/admin/confirm/CountdownConfirmDialog")
    const held = { repeat: true, preventDefault: vi.fn() }
    const first = { repeat: false, preventDefault: vi.fn() }
    ignoreRepeat(held)
    ignoreRepeat(first)
    expect(held.preventDefault).toHaveBeenCalledOnce()
    expect(first.preventDefault).not.toHaveBeenCalled()
  })

  it("Escape cancels the window once, however long it is held", async () => {
    const { cancelOnEscape } = await import("@/portals/admin/confirm/CancelWindowToast")
    const onCancel = vi.fn()
    const handle = cancelOnEscape(onCancel)
    handle({ key: "Enter", repeat: false })
    handle({ key: "Escape", repeat: true })
    expect(onCancel).not.toHaveBeenCalled()
    handle({ key: "Escape", repeat: false })
    expect(onCancel).toHaveBeenCalledOnce()
  })

  it("the toast's live region starts empty so its first words are announced", { timeout: RENDER_TIMEOUT }, async () => {
    const { CancelWindowToast } = await import("@/portals/admin/confirm/CancelWindowToast")
    const html = renderToStaticMarkup(createElement(CancelWindowToast, { text: "Releasing", announce: "Releasing R-0004 to production in 10s" }))
    expect(html).toMatch(/<p class="sr-only" aria-live="polite" aria-atomic="true"><\/p>/)
  })
})

describe("reauthForm", () => {
  it("forgets the password on a refusal, on success and on close", async () => {
    const { reauthForm } = await import("@/portals/admin/confirm/ReauthDialog")
    const typed = reauthForm(reauthForm(undefined, { type: "close" }), { type: "input", value: "hunter2" })
    expect(typed.password).toBe("hunter2")
    const sending = reauthForm(typed, { type: "submit" })
    expect(sending).toMatchObject({ pending: true, error: null })
    expect(reauthForm(sending, { type: "refused", error: "That password is not right." })).toEqual({
      password: "",
      pending: false,
      error: "That password is not right.",
    })
    expect(reauthForm(sending, { type: "elevated" })).toEqual({ password: "", pending: false, error: null })
    expect(reauthForm({ password: "x", pending: false, error: "no" }, { type: "close" })).toEqual({ password: "", pending: false, error: null })
  })
})

describe("countdown announcements", () => {
  it("announces the window at 10, 5 and 0 only", async () => {
    const { windowAnnouncement } = await import("@/portals/admin/confirm/CancelWindowToast")
    const c = copyMod.confirmCopy(subjects[0][1])
    const said = new Set<string | null>()
    for (let ms = 10_000; ms >= 0; ms -= 250) said.add(windowAnnouncement(c, ms))
    expect([...said]).toEqual([c.windowText(10), c.windowText(5), c.nowText])
  })
})

describe("leaving mid-confirmation", () => {
  it("says what leaving in the window or while sending does", async () => {
    const { confirmCopy } = await import("@/portals/admin/confirm/confirmCopy")
    const release = confirmCopy({ op: "release", releaseNo: "R-0004", counts: {}, students: 0, drift: 0, kept: 0 })
    expect(release.leave.window).toEqual({
      title: "Leave and cancel the release?",
      body: "R-0004 has not been sent yet. Leaving this page cancels it, and nothing changes in production.",
      leave: "Leave and cancel",
    })
    expect(release.leave.sending).toEqual({
      title: "Production is still answering",
      body: "R-0004 has been sent. If you leave now you may not see production’s answer. Check the history on Releases to see whether it landed.",
      leave: "Leave anyway",
    })
    const undo = (op: "rollback" | "restore") => confirmCopy({ op, releaseNo: "R-0003", undoable: 3, blocked: [], partial: false })
    expect(undo("rollback").leave.window.title).toBe("Leave and cancel the rollback?")
    expect(undo("restore").leave.window.title).toBe("Leave and cancel the restore?")
  })
})
