import { describe, expect, it } from "vitest"
import {
  CANCEL_WINDOW_MS,
  LATE_TICK_MS,
  MIN_WINDOW_ELEVATION_S,
  READ_LOCK_MS,
  confirmReducer,
  type ConfirmEvent,
  type ConfirmState,
} from "@/portals/admin/confirm/confirmMachine"

const idle: ConfirmState = { phase: "idle" }
const run = (state: ConfirmState, ...events: ConfirmEvent[]): ConfirmState => events.reduce(confirmReducer, state)
const tick = (now: number, extra: Partial<Extract<ConfirmEvent, { type: "tick" }>> = {}): ConfirmEvent => ({
  type: "tick",
  now,
  wall: now,
  blocked: null,
  elevation: 600,
  ...extra,
})
const open = (now = 0, elevation = 600): ConfirmEvent => ({ type: "open", now, elevation })
const confirm = (now: number, elevation = 600): ConfirmEvent => ({ type: "confirm", now, wall: now, elevation })
/** Ticks every 250 ms from `from` to `to` inclusive, as the controller does. */
const walk = (from: number, to: number): ConfirmEvent[] => {
  const events: ConfirmEvent[] = []
  for (let t = from; t < to; t += 250) events.push(tick(t))
  events.push(tick(to))
  return events
}
const sendingAt13000 = () => run(idle, open(0), tick(3000), confirm(3000), ...walk(3250, 13000))

describe("confirmReducer", () => {
  it("keeps the documented timings", () => {
    expect([READ_LOCK_MS, CANCEL_WINDOW_MS, LATE_TICK_MS, MIN_WINDOW_ELEVATION_S]).toEqual([3000, 10000, 2000, 30])
  })

  it("asks for a fresh sign-in when production is not elevated, then reads", () => {
    const s = run(idle, open(0, 0))
    expect(s).toEqual({ phase: "reauth", resend: false })
    expect(run(s, { type: "elevated", now: 100 })).toEqual({ phase: "reading", unlockAt: 100 + READ_LOCK_MS, hiddenAt: null })
  })

  it("unlocks after 3,000 ms of visible time and not before", () => {
    const s = run(idle, open(0), tick(1000), tick(2000), tick(2999))
    expect(s.phase).toBe("reading")
    expect(run(s, tick(3000)).phase).toBe("ready")
  })

  it("ignores confirm while reading", () => {
    const s = run(idle, open(0), tick(1000), confirm(1001))
    expect(s.phase).toBe("reading")
  })

  it("does not count time the page was hidden", () => {
    const s = run(idle, open(0), tick(500), { type: "hidden", now: 1000 }, tick(4000), { type: "visible", now: 5000 }, tick(5000))
    expect(s.phase).toBe("reading")
    expect(run(s, tick(6999)).phase).toBe("reading")
    expect(run(s, tick(7000)).phase).toBe("ready")
  })

  it("keeps the read lock paused when the password lands, or the preview changes, in a hidden tab", () => {
    const asked = run(idle, open(0, 0))
    const signedIn = run(asked, { type: "elevated", now: 100, hidden: true }, tick(9000))
    expect(signedIn).toEqual({ phase: "reading", unlockAt: 100 + READ_LOCK_MS, hiddenAt: 100 })
    const back = run(signedIn, { type: "visible", now: 10000 })
    expect(run(back, tick(12999)).phase).toBe("reading")
    expect(run(back, tick(13000)).phase).toBe("ready")
    const ready = run(idle, open(0), tick(3000))
    expect(run(ready, { type: "changed", now: 4000, hidden: true }, tick(9000))).toEqual({ phase: "reading", unlockAt: 7000, hiddenAt: 4000 })
  })

  it("starts a 10,000 ms window on confirm and sends once at the end", () => {
    const ready = run(idle, open(0), tick(3000))
    const w = run(ready, confirm(3500))
    expect(w).toEqual({ phase: "window", sendAt: 3500 + CANCEL_WINDOW_MS, lastTick: 3500, lastWall: 3500 })
    let s = w
    for (let t = 3750; t < 13500; t += 250) s = run(s, tick(t))
    expect(run(s, tick(13499)).phase).toBe("window")
    const sending = run(s, tick(13500))
    expect(sending).toEqual({ phase: "sending", attempt: 1 })
    expect(run(sending, tick(13750), confirm(13800))).toBe(sending)
  })

  it("ignores a second confirm in the window (double click, held Enter)", () => {
    const w = run(idle, open(0), tick(3000), confirm(3500))
    expect(run(w, confirm(3600), confirm(3601))).toBe(w)
  })

  it("needs 30 s of elevation to start the window", () => {
    const ready = run(idle, open(0), tick(3000))
    expect(run(ready, confirm(3500, 29))).toEqual({ phase: "reauth", resend: false })
    expect(run(ready, confirm(3500, 30)).phase).toBe("window")
  })

  it("cancels before the send on cancel, block or hidden page", () => {
    const w = run(idle, open(0), tick(3000), confirm(3500))
    expect(run(w, ...walk(3750, 13499), { type: "cancel", reason: "user" })).toEqual({ phase: "cancelled", reason: "user" })
    expect(run(w, tick(4000, { blocked: "env" }))).toEqual({ phase: "cancelled", reason: "env" })
    expect(run(w, tick(4000, { blocked: "session" }))).toEqual({ phase: "cancelled", reason: "session" })
    expect(run(w, { type: "hidden", now: 4000 })).toEqual({ phase: "cancelled", reason: "background" })
    expect(run(w, tick(4000, { elevation: 0 }))).toEqual({ phase: "cancelled", reason: "elevation" })
  })

  it("cancels on a tick more than 2,000 ms late", () => {
    const w = run(idle, open(0), tick(3000), confirm(3500))
    expect(run(w, tick(13500 + LATE_TICK_MS + 1))).toEqual({ phase: "cancelled", reason: "background" })
    expect(run(w, tick(4000), tick(4000 + LATE_TICK_MS + 1))).toEqual({ phase: "cancelled", reason: "background" })
    expect(run(w, tick(4000), tick(6000)).phase).toBe("window")
  })

  it("cancels reading and ready on a block too", () => {
    expect(run(idle, open(0), tick(1000, { blocked: "env" }))).toEqual({ phase: "cancelled", reason: "env" })
    expect(run(idle, open(0), tick(3000), tick(3100, { blocked: "session" }))).toEqual({ phase: "cancelled", reason: "session" })
    expect(run(idle, open(0, 0), tick(10, { blocked: "env" }))).toEqual({ phase: "cancelled", reason: "env" })
  })

  it("cannot be cancelled once sending", () => {
    const sending = sendingAt13000()
    expect(run(sending, { type: "cancel", reason: "user" }, { type: "hidden", now: 13001 }, tick(20000, { blocked: "env" }))).toBe(sending)
  })

  it("resets the read lock when the preview or choice changes", () => {
    const ready = run(idle, open(0), tick(3000))
    expect(run(ready, { type: "changed", now: 4000 })).toEqual({ phase: "reading", unlockAt: 7000, hiddenAt: null })
    const w = run(ready, confirm(3500))
    expect(run(w, { type: "changed", now: 4000 })).toEqual({ phase: "cancelled", reason: "changed" })
  })

  it("re-asks for elevation once on elevation_required, then reads and waits again before the resend", () => {
    const sending = sendingAt13000()
    const again = run(sending, { type: "answered", outcome: "elevation_required" })
    expect(again).toEqual({ phase: "reauth", resend: true })
    const rereading = run(again, { type: "elevated", now: 20000 })
    expect(rereading).toEqual({ phase: "reading", unlockAt: 23000, hiddenAt: null, resend: true })
    expect(run(rereading, confirm(22000)).phase).toBe("reading")
    expect(run(rereading, tick(22999)).phase).toBe("reading")
    const ready = run(rereading, tick(23000))
    expect(ready).toEqual({ phase: "ready", resend: true })
    const w = run(ready, confirm(23000))
    expect(w).toEqual({ phase: "window", sendAt: 33000, lastTick: 23000, lastWall: 23000, resend: true })
    const late = run(w, ...walk(23250, 32999))
    expect(late.phase).toBe("window")
    const resend = run(late, tick(33000))
    expect(resend).toEqual({ phase: "sending", attempt: 2 })
    expect(run(resend, { type: "answered", outcome: "elevation_required" })).toEqual({ phase: "failed", error: "elevation_required" })
    expect(run(again, { type: "cancel", reason: "user" })).toEqual({ phase: "cancelled", reason: "user" })
  })

  it("never resends a changed preview", () => {
    const again = run(sendingAt13000(), { type: "answered", outcome: "elevation_required" })
    const changed = { type: "changed", now: 21000 } as const
    expect(run(again, changed)).toEqual({ phase: "cancelled", reason: "changed" })
    const rereading = run(again, { type: "elevated", now: 20000 })
    expect(run(rereading, changed)).toEqual({ phase: "cancelled", reason: "changed" })
    expect(run(rereading, tick(23000), changed)).toEqual({ phase: "cancelled", reason: "changed" })
  })

  it("keeps the pending resend through another re-auth", () => {
    const ready = run(sendingAt13000(), { type: "answered", outcome: "elevation_required" }, { type: "elevated", now: 20000 }, tick(23000))
    expect(run(ready, confirm(23000, 29))).toEqual({ phase: "reauth", resend: true })
  })

  it("cancels the window when the wall clock jumps (the machine slept)", () => {
    const w = run(idle, open(0), tick(3000), confirm(3500))
    expect(run(w, tick(3750, { wall: 3750 + LATE_TICK_MS + 1 }))).toEqual({ phase: "cancelled", reason: "background" })
    expect(run(w, tick(3750, { wall: 3400 }))).toEqual({ phase: "cancelled", reason: "background" })
    expect(run(w, tick(3750, { wall: 3500 + LATE_TICK_MS })).phase).toBe("window")
  })

  it("a preview change while the request is out cancels the resend production may ask for", () => {
    const sending = sendingAt13000()
    const changed = run(sending, { type: "changed", now: 13100 })
    expect(changed.phase).toBe("sending")
    expect(run(changed, { type: "answered", outcome: "elevation_required" })).toEqual({ phase: "cancelled", reason: "changed" })
    expect(run(changed, { type: "answered", outcome: "done", result: 1 })).toEqual({ phase: "done", result: 1 })
    expect(run(changed, { type: "answered", outcome: "lost" })).toEqual({ phase: "unknown", checking: false })
  })

  it("routes answers from sending only", () => {
    const sending = sendingAt13000()
    expect(run(sending, { type: "answered", outcome: "done", result: 7 })).toEqual({ phase: "done", result: 7 })
    expect(run(sending, { type: "answered", outcome: "lost" })).toEqual({ phase: "unknown", checking: false })
    expect(run(sending, { type: "answered", outcome: "failed", error: "x" })).toEqual({ phase: "failed", error: "x" })
    const ready = run(idle, open(0), tick(3000))
    expect(run(ready, { type: "answered", outcome: "done", result: 1 })).toBe(ready)
  })

  it("only checks again from unknown and never reopens from there", () => {
    const unknown: ConfirmState = { phase: "unknown", checking: false }
    const checking = run(unknown, { type: "check" })
    expect(checking).toEqual({ phase: "unknown", checking: true })
    expect(run(checking, { type: "checked", landed: true, result: 1 })).toEqual({ phase: "done", result: 1 })
    expect(run(checking, { type: "checked", landed: null })).toEqual({ phase: "unknown", checking: false })
    expect(run(checking, { type: "checked", landed: false }).phase).toBe("failed")
    expect(run(unknown, open(0))).toBe(unknown)
    // Closing the question leaves it unanswered: the screen stops waiting, history tells later.
    expect(run(unknown, { type: "dismiss" })).toEqual({ phase: "idle" })
    expect(run(checking, { type: "dismiss" })).toBe(checking)
  })

  it("reopens after cancel or failure and dismisses outcomes", () => {
    expect(run({ phase: "cancelled", reason: "user" }, open(0)).phase).toBe("reading")
    expect(run({ phase: "failed", error: 1 }, open(0)).phase).toBe("reading")
    expect(run({ phase: "done", result: 1 }, open(0)).phase).toBe("done")
    expect(run({ phase: "done", result: 1 }, { type: "dismiss" })).toEqual(idle)
  })
})

describe("the leave question holds the window", () => {
  const hold = (now: number): ConfirmEvent => ({ type: "hold", now })
  const resume = (now: number, elevation = 600): ConfirmEvent => ({ type: "resume", now, wall: now, elevation })
  const windowAt = (now: number) => run(idle, open(0), tick(3000), confirm(3000), ...walk(3250, now))

  it("stops the countdown while the question is open: nothing is sent, however long it stays", () => {
    const held = run(windowAt(8000), hold(8000))
    expect(held).toEqual({ phase: "held" })
    expect(run(held, ...walk(8250, 60_000)).phase).toBe("held")
  })

  it("Stay starts a fresh 10 s window: not at 9,999 ms, sent at 10,000", () => {
    const back = run(windowAt(8000), hold(8000), resume(30_000))
    expect(back).toMatchObject({ phase: "window", sendAt: 30_000 + CANCEL_WINDOW_MS })
    expect(run(back, ...walk(30_250, 39_999)).phase).toBe("window")
    expect(run(back, ...walk(30_250, 40_000))).toEqual({ phase: "sending", attempt: 1 })
  })

  it("leaving cancels from the hold, and nothing is sent", () => {
    expect(run(windowAt(8000), hold(8000), { type: "cancel", reason: "left" })).toEqual({ phase: "cancelled", reason: "left" })
  })

  it("holds only a running window", () => {
    const sending = sendingAt13000()
    expect(run(sending, hold(13_100))).toBe(sending)
    const ready = run(idle, open(0), tick(3000))
    expect(run(ready, hold(3100))).toBe(ready)
    expect(run(ready, resume(3100)).phase).toBe("ready")
  })

  it("an env switch, a new session, a changed preview or a hidden page still end the hold", () => {
    const held = run(windowAt(8000), hold(8000))
    expect(run(held, tick(8250, { blocked: "env" }))).toEqual({ phase: "cancelled", reason: "env" })
    expect(run(held, { type: "changed", now: 8300 })).toEqual({ phase: "cancelled", reason: "changed" })
    expect(run(held, { type: "hidden", now: 8300 })).toEqual({ phase: "cancelled", reason: "background" })
  })

  it("Stay with too little elevation asks for a sign-in first, keeping a pending resend", () => {
    expect(run(windowAt(8000), hold(8000), resume(9000, 10))).toEqual({ phase: "reauth", resend: false })
    const resend: ConfirmState = { phase: "window", sendAt: 20_000, lastTick: 10_000, lastWall: 10_000, resend: true }
    const held = run(resend, hold(11_000))
    expect(held).toEqual({ phase: "held", resend: true })
    expect(run(held, resume(12_000, 10))).toEqual({ phase: "reauth", resend: true })
    expect(run(held, resume(12_000))).toMatchObject({ phase: "window", resend: true })
  })
})

describe("classifyFailure", () => {
  it("counts only a clear refusal as failed; no answer, a 5xx or a thrown non-HTTP error is unknown", async () => {
    const { classifyFailure } = await import("@/portals/admin/confirm/confirmMachine")
    const { ApiError } = await import("@/lib/api")
    expect(classifyFailure(new TypeError("Failed to fetch"))).toBe("lost")
    expect(classifyFailure(new Error("odd answer"))).toBe("lost")
    expect(classifyFailure(new ApiError(0, "network"))).toBe("lost")
    expect(classifyFailure(new ApiError(502, "bad gateway"))).toBe("lost")
    expect(classifyFailure(new ApiError(503, "x", { code: "copy_failed" }))).toBe("lost")
    expect(classifyFailure(new ApiError(403, "x", { code: "elevation_required" }))).toBe("elevation_required")
    expect(classifyFailure(new ApiError(403, "x", { code: "wrong_password" }))).toBe("failed")
    expect(classifyFailure(new ApiError(409, "x", { code: "preview_stale" }))).toBe("failed")
  })
})
