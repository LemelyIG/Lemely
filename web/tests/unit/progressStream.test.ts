import { getEventListeners } from "node:events"
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  abortableSleep,
  documentVisibility,
  followProgress,
  isTerminal,
  type FollowDeps,
  type FollowOutcome,
  type VisibilitySource,
} from "@/lib/marking/progressStream"
import type { MarkingProgress, MarkingStreamFrame } from "@/lib/markingTypes"

/*
 * SSE-then-polling progress follower (redesign L6, Task 9).
 *
 * Everything the follower touches is injected, so nothing here opens a socket, starts a real
 * timer or needs a DOM (vitest runs in the node environment):
 *   - `stream` is a scripted `Pipe`, an async generator that honours its abort signal the way a
 *     `fetch` body does, and records whether it was closed;
 *   - `sleep` / `idleWait` are a `FakeClock` that only moves when the test fires it;
 *   - `visibility` is a `FakeVisibility` the test flips by hand.
 * The first block is the plan's spec verbatim; the blocks after it cover the edge cases.
 */

const p = (status: MarkingProgress["status"], done = 0, lost = false): MarkingProgress => ({
  paperId: "p", status, stage: "mark", lost, questions: [], done, total: 3,
  etaSeconds: null, paper: null, error: null, missingPages: [],
})

const progressFrame = (progress: MarkingProgress): MarkingStreamFrame => ({ type: "progress", progress })

async function* frames(list: MarkingStreamFrame[], thenThrow?: Error): AsyncGenerator<MarkingStreamFrame> {
  for (const f of list) yield f
  if (thenThrow) throw thenThrow
}

const noSleep = () => Promise.resolve()

describe("followProgress", () => {
  it("ends on a terminal frame from the stream", async () => {
    const seen: number[] = []
    const out = await followProgress(
      {
        stream: () => frames([{ type: "progress", progress: p("processing", 1) }, { type: "progress", progress: p("complete", 3) }]),
        poll: vi.fn(),
        sleep: noSleep,
        onProgress: (x) => seen.push(x.done),
        onError: vi.fn(),
      },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(seen).toEqual([1, 3])
  })

  it("reconnects on a reconnect frame without counting a failure", async () => {
    let opened = 0
    const out = await followProgress(
      {
        stream: () => {
          opened += 1
          return opened < 4
            ? frames([{ type: "progress", progress: p("processing", opened) }, { type: "reconnect" }])
            : frames([{ type: "progress", progress: p("failed") }])
        },
        poll: vi.fn(),
        sleep: noSleep,
        onProgress: vi.fn(),
        onError: vi.fn(),
      },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(opened).toBe(4)
  })

  it("backs off when the server keeps saying reconnect without news", async () => {
    let opened = 0
    const naps: number[] = []
    const out = await followProgress(
      {
        stream: () => {
          opened += 1
          return opened < 5 ? frames([{ type: "reconnect" }]) : frames([progressFrame(p("complete", 3))])
        },
        poll: vi.fn(),
        sleep: (ms) => { naps.push(ms); return Promise.resolve() },
        streamRetryMs: 100,
        onProgress: vi.fn(),
        onError: vi.fn(),
      },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(naps).toEqual([100, 200, 400, 800])
  })

  it("falls back to polling after two stream failures", async () => {
    const poll = vi.fn().mockResolvedValueOnce(p("processing", 2)).mockResolvedValueOnce(p("complete", 3))
    const out = await followProgress(
      { stream: () => frames([], new TypeError("network")), poll, sleep: noSleep, onProgress: vi.fn(), onError: vi.fn() },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(poll).toHaveBeenCalledTimes(2)
  })

  it("counts a stream that closes without a terminal or reconnect as a failure", async () => {
    let opened = 0
    const poll = vi.fn().mockResolvedValue(p("complete"))
    await followProgress(
      { stream: () => { opened += 1; return frames([]) }, poll, sleep: noSleep, onProgress: vi.fn(), onError: vi.fn() },
      new AbortController().signal,
    )
    expect(opened).toBe(2)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it("reports a polling error and stops", async () => {
    const onError = vi.fn()
    const out = await followProgress(
      { stream: () => frames([], new Error("x")), poll: () => Promise.reject(new Error("down")), sleep: noSleep, onProgress: vi.fn(), onError },
      new AbortController().signal,
    )
    expect(out).toBe("error")
    expect(onError).toHaveBeenCalledOnce()
  })

  it("stops quietly when aborted", async () => {
    const controller = new AbortController()
    controller.abort()
    const out = await followProgress(
      { stream: vi.fn(), poll: vi.fn(), sleep: noSleep, onProgress: vi.fn(), onError: vi.fn() },
      controller.signal,
    )
    expect(out).toBe("aborted")
  })

  it("treats lost as terminal", () => {
    expect(isTerminal(p("processing", 0, true))).toBe(true)
    expect(isTerminal(p("processing"))).toBe(false)
  })

  it("treats a refused paper as terminal, even before its status is written", () => {
    expect(isTerminal({ ...p("processing"), stage: "refused" })).toBe(true)
    expect(isTerminal({ ...p("failed"), stage: "refused" })).toBe(true)
  })

  it("stops on a refused frame without reconnecting, polling or reporting an error", async () => {
    let opened = 0
    const poll = vi.fn().mockRejectedValue(new Error("polled after a refusal"))
    const onError = vi.fn()
    const seen: (string | null)[] = []
    const refused: MarkingProgress = { ...p("processing"), stage: "refused", error: "Not marked here." }
    const out = await followProgress(
      {
        stream: () => {
          opened += 1
          // A follower that did not stop would come back here; fail it fast instead of looping.
          if (opened > 1) throw new Error("reconnected after a refusal")
          return frames([progressFrame(refused), { type: "reconnect" }])
        },
        poll,
        sleep: noSleep,
        onProgress: (x) => seen.push(x.stage),
        onError,
      },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(opened).toBe(1)
    expect(poll).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
    expect(seen).toEqual(["refused"])
  })
})

// ---------------------------------------------------------------------------------------
// Test doubles
// ---------------------------------------------------------------------------------------

const abortError = () => new DOMException("Aborted", "AbortError")

/** Let every pending promise callback run. Nothing here uses fake timers, so a macrotask hop is enough. */
const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0))

const END = Symbol("end")
type Item = MarkingStreamFrame | Error | typeof END

/** One scripted stream connection. Aborting its signal rejects a pending read like a `fetch` body does. */
class Pipe {
  closed = false
  private queue: Item[] = []
  private waiting: { resolve: (item: Item) => void; reject: (error: unknown) => void } | null = null

  readonly signal: AbortSignal

  constructor(signal: AbortSignal) {
    this.signal = signal
    signal.addEventListener(
      "abort",
      () => {
        this.waiting?.reject(abortError())
        this.waiting = null
      },
      { once: true },
    )
  }

  push(...items: Item[]): void {
    this.queue.push(...items)
    if (this.waiting && this.queue.length > 0) {
      const waiting = this.waiting
      this.waiting = null
      waiting.resolve(this.queue.shift() as Item)
    }
  }

  async *frames(): AsyncGenerator<MarkingStreamFrame> {
    try {
      for (;;) {
        if (this.signal.aborted) throw abortError()
        const item =
          this.queue.length > 0
            ? (this.queue.shift() as Item)
            : await new Promise<Item>((resolve, reject) => {
                this.waiting = { resolve, reject }
              })
        if (item === END) return
        if (item instanceof Error) throw item
        yield item
      }
    } finally {
      this.closed = true
    }
  }
}

/** A `stream` dependency; connection N starts with `script[N]` already queued. */
function streams(script: Item[][] = []) {
  const pipes: Pipe[] = []
  return {
    pipes,
    stream: (signal: AbortSignal): AsyncGenerator<MarkingStreamFrame> => {
      const pipe = new Pipe(signal)
      pipe.push(...(script[pipes.length] ?? []))
      pipes.push(pipe)
      return pipe.frames()
    },
  }
}

/** A timer the test fires by hand. `pending` counts timers still armed. */
class FakeClock {
  readonly history: number[] = []
  private readonly armed = new Set<() => void>()

  get pending(): number {
    return this.armed.size
  }

  wait = (ms: number, signal: AbortSignal): Promise<void> =>
    new Promise<void>((resolve, reject) => {
      if (signal.aborted) {
        reject(abortError())
        return
      }
      this.history.push(ms)
      const fire = () => {
        signal.removeEventListener("abort", cancel)
        this.armed.delete(fire)
        resolve()
      }
      const cancel = () => {
        this.armed.delete(fire)
        reject(abortError())
      }
      signal.addEventListener("abort", cancel, { once: true })
      this.armed.add(fire)
    })

  /** Fire the oldest armed timer. */
  fire(): void {
    const [oldest] = this.armed
    if (!oldest) throw new Error("no timer is armed")
    oldest()
  }
}

/** A sleep that returns at once and records what it was asked for. */
function recordSleep(into: number[]): FollowDeps["sleep"] {
  return (ms) => {
    into.push(ms)
    return Promise.resolve()
  }
}

class FakeVisibility implements VisibilitySource {
  readonly listeners = new Set<() => void>()

  private hidden: boolean

  constructor(hidden = false) {
    this.hidden = hidden
  }

  isHidden = (): boolean => this.hidden

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  set(hidden: boolean): void {
    this.hidden = hidden
    for (const listener of [...this.listeners]) listener()
  }
}

type Overrides = Partial<FollowDeps> & Pick<FollowDeps, "stream">

/** Start a follow with inert defaults: instant sleeps, a manual idle clock, no page visibility. */
function start(over: Overrides, controller = new AbortController()) {
  const seen: MarkingProgress[] = []
  const errors: unknown[] = []
  const idle = new FakeClock()
  const deps: FollowDeps = {
    poll: () => Promise.reject(new Error("poll was not expected")),
    sleep: noSleep,
    onProgress: (progress) => seen.push(progress),
    onError: (error) => errors.push(error),
    idleWait: idle.wait,
    visibility: null,
    ...over,
  }
  let outcome: FollowOutcome | undefined
  const finished = followProgress(deps, controller.signal).then((value) => {
    outcome = value
    return value
  })
  return {
    controller,
    seen,
    errors,
    idle,
    finished,
    get outcome() {
      return outcome
    },
    done: () => seen.map((x) => x.done),
  }
}

// ---------------------------------------------------------------------------------------
// SSE drop -> polling fallback with backoff
// ---------------------------------------------------------------------------------------

describe("stream failure and polling fallback", () => {
  it("waits before reopening a failed stream, doubling each time", async () => {
    const sleeps: number[] = []
    const s = streams([[new Error("a")], [new Error("b")], [new Error("c")]])
    const poll = vi.fn().mockResolvedValue(p("complete"))
    const run = start({ stream: s.stream, poll, sleep: recordSleep(sleeps), maxStreamFailures: 3, streamRetryMs: 1000 })
    expect(await run.finished).toBe("terminal")
    expect(sleeps).toEqual([1000, 2000])
    expect(s.pipes).toHaveLength(3)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it("does not wait before the first poll once the stream has given up", async () => {
    const sleeps: number[] = []
    const s = streams([[new Error("a")], [new Error("b")]])
    const poll = vi.fn().mockResolvedValue(p("complete"))
    await start({ stream: s.stream, poll, sleep: recordSleep(sleeps) }).finished
    expect(sleeps).toEqual([1000])
  })

  it("polls on a growing interval while nothing changes and resets it when something does", async () => {
    const sleeps: number[] = []
    const poll = vi
      .fn()
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 2))
      .mockResolvedValueOnce(p("processing", 2))
      .mockResolvedValueOnce(p("complete", 3))
    const s = streams([[new Error("a")]])
    const run = start({ stream: s.stream, poll, sleep: recordSleep(sleeps), maxStreamFailures: 1 })
    expect(await run.finished).toBe("terminal")
    expect(sleeps).toEqual([4000, 6000, 9000, 4000, 6000])
    expect(run.done()).toEqual([1, 2, 3])
  })

  it("caps the polling interval", async () => {
    const sleeps: number[] = []
    const poll = vi
      .fn()
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("processing", 1))
      .mockResolvedValueOnce(p("complete", 3))
    const s = streams([[new Error("a")]])
    await start({ stream: s.stream, poll, sleep: recordSleep(sleeps), maxStreamFailures: 1, pollMs: 1000, pollMaxMs: 2000 }).finished
    expect(sleeps).toEqual([1000, 1500, 2000, 2000, 2000])
  })

  it("clears the stream's failure count when a frame arrives", async () => {
    // fail (1), then a frame and a bare close (reset to 0, then 1), then fail (2) -> poll
    const s = streams([
      [new Error("a")],
      [progressFrame(p("processing", 1)), END],
      [new Error("c")],
    ])
    const poll = vi.fn().mockResolvedValue(p("complete", 3))
    const run = start({ stream: s.stream, poll, maxStreamFailures: 2 })
    await run.finished
    expect(s.pipes).toHaveLength(3)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it("reports a polling error once and stops without reopening the stream", async () => {
    const s = streams([[new Error("a")], [new Error("b")]])
    const poll = vi.fn().mockRejectedValue(new Error("down"))
    const run = start({ stream: s.stream, poll })
    expect(await run.finished).toBe("error")
    expect(run.errors).toHaveLength(1)
    expect(poll).toHaveBeenCalledTimes(1)
    expect(s.pipes).toHaveLength(2)
  })

  it("reports a throwing onProgress during polling as an error instead of crashing", async () => {
    const s = streams([[new Error("a")], [new Error("b")]])
    const boom = new Error("cache write failed")
    const errors: unknown[] = []
    const out = await followProgress(
      {
        stream: s.stream,
        poll: () => Promise.resolve(p("processing", 1)),
        sleep: noSleep,
        onProgress: () => {
          throw boom
        },
        onError: (e) => errors.push(e),
        visibility: null,
      },
      new AbortController().signal,
    )
    expect(out).toBe("error")
    expect(errors).toEqual([boom])
  })
})

// ---------------------------------------------------------------------------------------
// Reconnect without duplicate events
// ---------------------------------------------------------------------------------------

describe("reconnecting without duplicates", () => {
  it("does not deliver the snapshot a reconnect repeats", async () => {
    const s = streams([
      [progressFrame(p("processing", 1)), { type: "reconnect" }],
      [progressFrame(p("processing", 1)), progressFrame(p("processing", 2)), { type: "reconnect" }],
      [progressFrame(p("processing", 2)), progressFrame(p("complete", 3))],
    ])
    const run = start({ stream: s.stream })
    expect(await run.finished).toBe("terminal")
    expect(run.done()).toEqual([1, 2, 3])
  })

  it("still delivers a snapshot that differs only in its estimate", async () => {
    const withEta = (eta: number | null): MarkingProgress => ({ ...p("processing", 1), etaSeconds: eta })
    const s = streams([[progressFrame(withEta(40)), progressFrame(withEta(40)), progressFrame(withEta(25)), progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream })
    await run.finished
    expect(run.seen.map((x) => x.etaSeconds)).toEqual([40, 25, null])
  })

  it("delivers a terminal snapshot once and still stops when it repeats", async () => {
    const poll = vi.fn()
    const s = streams([[progressFrame(p("complete", 3)), progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream, poll })
    expect(await run.finished).toBe("terminal")
    expect(run.done()).toEqual([3])
    expect(poll).not.toHaveBeenCalled()
  })

  it("treats a repeated snapshot as a sign of life, not a failure", async () => {
    // Two quiet closes that each carried a (repeated) snapshot must not push the follow to polling.
    const same = progressFrame(p("processing", 1))
    const s = streams([[same, END], [same, END], [same, END], [same, progressFrame(p("complete", 3))]])
    const poll = vi.fn()
    const run = start({ stream: s.stream, poll })
    expect(await run.finished).toBe("terminal")
    expect(poll).not.toHaveBeenCalled()
    expect(s.pipes).toHaveLength(4)
  })
})

// ---------------------------------------------------------------------------------------
// Out-of-order and stale frames
// ---------------------------------------------------------------------------------------

describe("stale frames", () => {
  it("ignores a snapshot that goes backwards in questions done", async () => {
    const s = streams([[progressFrame(p("processing", 2)), progressFrame(p("processing", 1)), progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream })
    await run.finished
    expect(run.done()).toEqual([2, 3])
  })

  it("ignores a snapshot that goes backwards in status", async () => {
    const s = streams([[progressFrame(p("processing", 0)), progressFrame(p("pending", 0)), progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream })
    await run.finished
    expect(run.seen.map((x) => x.status)).toEqual(["processing", "complete"])
  })

  it("lets status move forward even when the count restarts at zero", async () => {
    const s = streams([[progressFrame(p("pending", 0)), progressFrame(p("processing", 0)), progressFrame(p("processing", 1)), progressFrame(p("failed", 0))]])
    const run = start({ stream: s.stream })
    expect(await run.finished).toBe("terminal")
    expect(run.seen.map((x) => x.status)).toEqual(["pending", "processing", "processing", "failed"])
  })

  it("ignores an older polled snapshot that arrives after a newer streamed one", async () => {
    const s = streams([[progressFrame(p("processing", 2)), END], [new Error("b")]])
    const poll = vi.fn().mockResolvedValueOnce(p("processing", 1)).mockResolvedValueOnce(p("complete", 3))
    const run = start({ stream: s.stream, poll })
    await run.finished
    expect(run.done()).toEqual([2, 3])
  })

  it("never delivers a late frame from a stream connection it has already replaced", async () => {
    let release: () => void = () => undefined
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    // A connection that ignores its abort signal and keeps talking after the follower moved on.
    async function* stubborn(): AsyncGenerator<MarkingStreamFrame> {
      yield progressFrame(p("processing", 1))
      await gate
      yield progressFrame(p("processing", 99))
    }
    let opened = 0
    const run = start({
      stream: () => {
        opened += 1
        return opened === 1 ? stubborn() : frames([progressFrame(p("processing", 2)), progressFrame(p("complete", 3))])
      },
    })
    await settle()
    expect(run.done()).toEqual([1])
    run.idle.fire() // the first connection goes silent, so it is replaced
    expect(await run.finished).toBe("terminal")
    release()
    await settle()
    expect(run.done()).toEqual([1, 2, 3])
  })

  it("delivers nothing after the follow is aborted", async () => {
    const s = streams()
    const run = start({ stream: s.stream })
    await settle()
    run.controller.abort()
    s.pipes[0].push(progressFrame(p("processing", 5)))
    expect(await run.finished).toBe("aborted")
    await settle()
    expect(run.seen).toEqual([])
  })

  it("drops a frame that is ready in the same instant the follow is aborted", async () => {
    const controller = new AbortController()
    const iterator = {
      next: () => {
        controller.abort()
        return Promise.resolve({ done: false, value: progressFrame(p("processing", 5)) })
      },
      return: () => Promise.resolve({ done: true, value: undefined }),
    } as unknown as AsyncGenerator<MarkingStreamFrame>
    const run = start({ stream: () => iterator }, controller)
    expect(await run.finished).toBe("aborted")
    expect(run.seen).toEqual([])
  })

  it("drops a frame that is ready in the same instant the tab hides", async () => {
    const vis = new FakeVisibility()
    const iterator = {
      next: () => {
        vis.set(true)
        return Promise.resolve({ done: false, value: progressFrame(p("processing", 5)) })
      },
      return: () => Promise.resolve({ done: true, value: undefined }),
    } as unknown as AsyncGenerator<MarkingStreamFrame>
    const run = start({ stream: () => iterator, visibility: vis })
    await settle()
    expect(run.seen).toEqual([])
    run.controller.abort()
    expect(await run.finished).toBe("aborted")
  })

  it("drops a poll that resolves after the follow is aborted", async () => {
    let resolvePoll: (value: MarkingProgress) => void = () => undefined
    const s = streams([[new Error("a")], [new Error("b")]])
    const run = start({
      stream: s.stream,
      poll: () =>
        new Promise<MarkingProgress>((resolve) => {
          resolvePoll = resolve
        }),
    })
    await settle()
    run.controller.abort()
    resolvePoll(p("processing", 2))
    expect(await run.finished).toBe("aborted")
    expect(run.seen).toEqual([])
  })
})

// ---------------------------------------------------------------------------------------
// Terminal states stop both transports
// ---------------------------------------------------------------------------------------

describe("terminal states", () => {
  it.each([
    ["complete", p("complete", 3)],
    ["failed", p("failed", 1)],
    ["lost", p("processing", 1, true)],
  ])("a %s frame from the stream stops it without polling or reopening", async (_name, terminal) => {
    const poll = vi.fn()
    const s = streams([[progressFrame(terminal)]])
    const run = start({ stream: s.stream, poll })
    expect(await run.finished).toBe("terminal")
    await settle()
    expect(s.pipes).toHaveLength(1)
    expect(s.pipes[0].closed).toBe(true)
    expect(poll).not.toHaveBeenCalled()
    expect(run.idle.pending).toBe(0)
  })

  it.each([
    ["complete", p("complete", 3)],
    ["failed", p("failed", 1)],
    ["lost", p("processing", 1, true)],
  ])("a %s poll result stops polling and never sleeps again", async (_name, terminal) => {
    const sleeps: number[] = []
    const s = streams([[new Error("a")], [new Error("b")]])
    const poll = vi.fn().mockResolvedValue(terminal)
    const run = start({ stream: s.stream, poll, sleep: recordSleep(sleeps) })
    expect(await run.finished).toBe("terminal")
    expect(poll).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([1000]) // only the wait between the two failed stream attempts
    expect(s.pipes).toHaveLength(2)
  })

  it("does not process frames the stream sends after its terminal frame", async () => {
    const s = streams([[progressFrame(p("complete", 3)), progressFrame(p("processing", 9))]])
    const run = start({ stream: s.stream })
    await run.finished
    expect(run.done()).toEqual([3])
  })
})

// ---------------------------------------------------------------------------------------
// Heartbeat (silence) timeout
// ---------------------------------------------------------------------------------------

describe("heartbeat timeout", () => {
  it("arms the watchdog with the configured silence limit", async () => {
    const s = streams()
    const run = start({ stream: s.stream, heartbeatTimeoutMs: 30_000 })
    await settle()
    expect(run.idle.history).toEqual([30_000])
    run.controller.abort()
    await run.finished
  })

  it("defaults the silence limit to three server pings", async () => {
    const s = streams()
    const run = start({ stream: s.stream })
    await settle()
    expect(run.idle.history).toEqual([45_000])
    run.controller.abort()
    await run.finished
  })

  it("counts a connection that never says anything as a failure, then polls", async () => {
    const s = streams()
    const poll = vi.fn().mockResolvedValue(p("complete", 3))
    const run = start({ stream: s.stream, poll })
    await settle()
    run.idle.fire()
    await settle()
    expect(s.pipes).toHaveLength(2)
    expect(poll).not.toHaveBeenCalled()
    run.idle.fire()
    expect(await run.finished).toBe("terminal")
    await settle()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(s.pipes[0].signal.aborted).toBe(true)
    expect(s.pipes[0].closed).toBe(true)
    expect(s.pipes[1].closed).toBe(true)
  })

  it("replaces a connection that goes quiet after talking, without ever counting it as a failure", async () => {
    const poll = vi.fn()
    const script: Item[][] = [
      [progressFrame(p("processing", 1))],
      [progressFrame(p("processing", 1))],
      [progressFrame(p("processing", 1))],
      [progressFrame(p("processing", 1))],
    ]
    const s = streams(script)
    const sleeps: number[] = []
    const run = start({ stream: s.stream, poll, sleep: recordSleep(sleeps) })
    for (let i = 0; i < 3; i += 1) {
      await settle()
      run.idle.fire()
    }
    await settle()
    expect(s.pipes).toHaveLength(4)
    expect(poll).not.toHaveBeenCalled()
    expect(sleeps).toEqual([]) // replaced at once: no retry wait, because nothing failed
    expect(s.pipes.slice(0, 3).every((pipe) => pipe.closed && pipe.signal.aborted)).toBe(true)
    s.pipes[3].push(progressFrame(p("complete", 3)))
    expect(await run.finished).toBe("terminal")
    expect(run.done()).toEqual([1, 3])
  })

  it("restarts the silence timer on every frame and leaves none running when it stops", async () => {
    const s = streams()
    const run = start({ stream: s.stream })
    await settle()
    expect(run.idle.pending).toBe(1)
    s.pipes[0].push(progressFrame(p("processing", 1)))
    await settle()
    expect(run.idle.pending).toBe(1)
    expect(run.idle.history).toHaveLength(2)
    s.pipes[0].push(progressFrame(p("complete", 3)))
    await run.finished
    expect(run.idle.pending).toBe(0)
  })
})

// ---------------------------------------------------------------------------------------
// Tab hidden / visible
// ---------------------------------------------------------------------------------------

describe("tab visibility", () => {
  it("opens nothing while the tab is hidden and starts when it is shown", async () => {
    const vis = new FakeVisibility(true)
    const s = streams([[progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream, visibility: vis })
    await settle()
    expect(s.pipes).toHaveLength(0)
    expect(vis.listeners.size).toBe(1)
    vis.set(false)
    expect(await run.finished).toBe("terminal")
    expect(s.pipes).toHaveLength(1)
    expect(vis.listeners.size).toBe(0)
  })

  it("closes the stream when the tab hides and reopens it when it shows, without counting a failure", async () => {
    const vis = new FakeVisibility()
    const poll = vi.fn()
    const s = streams([
      [progressFrame(p("processing", 1))],
      [progressFrame(p("processing", 2))],
      [progressFrame(p("processing", 2)), progressFrame(p("complete", 3))],
    ])
    const run = start({ stream: s.stream, poll, visibility: vis })
    await settle()
    expect(run.done()).toEqual([1])
    vis.set(true)
    await settle()
    expect(s.pipes[0].closed).toBe(true)
    expect(s.pipes[0].signal.aborted).toBe(true)
    expect(s.pipes).toHaveLength(1) // nothing runs while hidden
    expect(run.idle.pending).toBe(0)
    vis.set(false)
    await settle()
    expect(s.pipes).toHaveLength(2)
    vis.set(true)
    await settle()
    vis.set(false)
    expect(await run.finished).toBe("terminal")
    expect(run.done()).toEqual([1, 2, 3])
    expect(poll).not.toHaveBeenCalled()
  })

  it("stops polling while hidden and goes back to the stream when shown", async () => {
    const vis = new FakeVisibility()
    const nap = new FakeClock()
    const poll = vi.fn().mockResolvedValue(p("processing", 1))
    const s = streams([[new Error("a")], [progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream, poll, sleep: nap.wait, maxStreamFailures: 1, visibility: vis })
    await settle()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(nap.pending).toBe(1)
    vis.set(true)
    await settle()
    expect(nap.pending).toBe(0)
    await settle()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(run.outcome).toBeUndefined()
    vis.set(false)
    expect(await run.finished).toBe("terminal")
    expect(s.pipes).toHaveLength(2)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it("wakes a stream-retry wait when the tab hides", async () => {
    const vis = new FakeVisibility()
    const nap = new FakeClock()
    const s = streams([[new Error("a")], [progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream, sleep: nap.wait, visibility: vis })
    await settle()
    expect(nap.pending).toBe(1)
    vis.set(true)
    await settle()
    expect(nap.pending).toBe(0)
    expect(s.pipes).toHaveLength(1)
    vis.set(false)
    expect(await run.finished).toBe("terminal")
  })

  it("ignores visibility changes that do not hide the tab", async () => {
    const vis = new FakeVisibility()
    const s = streams()
    const run = start({ stream: s.stream, visibility: vis })
    await settle()
    vis.set(false)
    vis.set(false)
    await settle()
    expect(s.pipes).toHaveLength(1)
    expect(s.pipes[0].closed).toBe(false)
    run.controller.abort()
    await run.finished
  })

  it("stops listening to the page when the follow ends", async () => {
    const vis = new FakeVisibility()
    const s = streams([[progressFrame(p("complete", 3))]])
    await start({ stream: s.stream, visibility: vis }).finished
    expect(vis.listeners.size).toBe(0)
  })
})

describe("documentVisibility", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("is absent where there is no document", () => {
    expect(documentVisibility()).toBeNull()
  })

  it("reads the document and detaches its listener", () => {
    const listeners = new Set<() => void>()
    const doc = {
      visibilityState: "visible",
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }
    vi.stubGlobal("document", doc)
    const source = documentVisibility()
    expect(source).not.toBeNull()
    expect(source?.isHidden()).toBe(false)
    doc.visibilityState = "hidden"
    expect(source?.isHidden()).toBe(true)
    const off = source?.subscribe(() => undefined)
    expect(listeners.size).toBe(1)
    off?.()
    expect(listeners.size).toBe(0)
  })

  it("is what a follow uses when none is injected", async () => {
    const listeners = new Set<() => void>()
    const doc = {
      visibilityState: "hidden",
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }
    vi.stubGlobal("document", doc)
    const s = streams([[progressFrame(p("complete", 3))]])
    const finished = followProgress(
      { stream: s.stream, poll: vi.fn(), sleep: noSleep, onProgress: vi.fn(), onError: vi.fn() },
      new AbortController().signal,
    )
    await settle()
    expect(s.pipes).toHaveLength(0)
    expect(listeners.size).toBe(1)
    doc.visibilityState = "visible"
    for (const listener of [...listeners]) listener()
    expect(await finished).toBe("terminal")
    expect(listeners.size).toBe(0)
  })
})

// ---------------------------------------------------------------------------------------
// Cleanup on unmount
// ---------------------------------------------------------------------------------------

describe("cleanup on unmount", () => {
  it("closes the open stream, clears the watchdog and stops listening to the page", async () => {
    const vis = new FakeVisibility()
    const s = streams()
    const run = start({ stream: s.stream, visibility: vis })
    await settle()
    expect(run.idle.pending).toBe(1)
    run.controller.abort()
    expect(await run.finished).toBe("aborted")
    await settle()
    expect(s.pipes[0].signal.aborted).toBe(true)
    expect(s.pipes[0].closed).toBe(true)
    expect(run.idle.pending).toBe(0)
    expect(vis.listeners.size).toBe(0)
    expect(run.errors).toEqual([])
  })

  it("clears the poll wait", async () => {
    const nap = new FakeClock()
    const s = streams([[new Error("a")]])
    const poll = vi.fn().mockResolvedValue(p("processing", 1))
    const run = start({ stream: s.stream, poll, sleep: nap.wait, maxStreamFailures: 1 })
    await settle()
    expect(nap.pending).toBe(1)
    run.controller.abort()
    expect(await run.finished).toBe("aborted")
    expect(nap.pending).toBe(0)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it("clears the wait between stream retries", async () => {
    const nap = new FakeClock()
    const s = streams([[new Error("a")]])
    const run = start({ stream: s.stream, sleep: nap.wait })
    await settle()
    expect(nap.pending).toBe(1)
    run.controller.abort()
    expect(await run.finished).toBe("aborted")
    expect(nap.pending).toBe(0)
    expect(s.pipes).toHaveLength(1)
  })

  it("ends a follow that is waiting for the tab to show", async () => {
    const vis = new FakeVisibility(true)
    const s = streams()
    const run = start({ stream: s.stream, visibility: vis })
    await settle()
    run.controller.abort()
    expect(await run.finished).toBe("aborted")
    expect(vis.listeners.size).toBe(0)
    expect(s.pipes).toHaveLength(0)
  })

  it("closes the stream it finished with", async () => {
    const s = streams([[progressFrame(p("complete", 3))]])
    const run = start({ stream: s.stream })
    await run.finished
    await settle()
    expect(s.pipes.every((pipe) => pipe.closed)).toBe(true)
  })
})

describe("abortableSleep", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("resolves after the delay and leaves no timer or listener behind", async () => {
    vi.useFakeTimers()
    const controller = new AbortController()
    const sleeping = abortableSleep(500, controller.signal)
    expect(vi.getTimerCount()).toBe(1)
    expect(getEventListeners(controller.signal, "abort")).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(500)
    await expect(sleeping).resolves.toBeUndefined()
    expect(vi.getTimerCount()).toBe(0)
    expect(getEventListeners(controller.signal, "abort")).toHaveLength(0)
  })

  it("rejects with an AbortError and clears its timer when aborted", async () => {
    vi.useFakeTimers()
    const controller = new AbortController()
    const sleeping = abortableSleep(500, controller.signal)
    controller.abort()
    await expect(sleeping).rejects.toMatchObject({ name: "AbortError" })
    expect(vi.getTimerCount()).toBe(0)
  })

  it("rejects at once when the signal is already aborted, without arming a timer", async () => {
    vi.useFakeTimers()
    const controller = new AbortController()
    controller.abort()
    await expect(abortableSleep(500, controller.signal)).rejects.toMatchObject({ name: "AbortError" })
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("real timers", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("leaves no timer armed once the follow ends, with the default watchdog and sleep", async () => {
    vi.useFakeTimers()
    const out = await followProgress(
      {
        stream: () => frames([progressFrame(p("processing", 1)), progressFrame(p("complete", 3))]),
        poll: vi.fn(),
        sleep: abortableSleep,
        onProgress: vi.fn(),
        onError: vi.fn(),
        visibility: null,
      },
      new AbortController().signal,
    )
    expect(out).toBe("terminal")
    expect(vi.getTimerCount()).toBe(0)
  })

  it("leaves no timer armed after an abort during polling", async () => {
    vi.useFakeTimers()
    const controller = new AbortController()
    const finished = followProgress(
      {
        stream: () => frames([], new Error("x")),
        poll: () => Promise.resolve(p("processing", 1)),
        sleep: abortableSleep,
        onProgress: vi.fn(),
        onError: vi.fn(),
        visibility: null,
        maxStreamFailures: 1,
      },
      controller.signal,
    )
    await vi.advanceTimersByTimeAsync(0)
    expect(vi.getTimerCount()).toBe(1)
    controller.abort()
    expect(await finished).toBe("aborted")
    expect(vi.getTimerCount()).toBe(0)
  })
})
