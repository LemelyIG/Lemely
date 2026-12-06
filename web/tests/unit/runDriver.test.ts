import { afterEach, describe, expect, it } from "vitest"
import { driveRun } from "@/lib/marking/runDriver"
import { followProgress } from "@/lib/marking/progressStream"
import type { MarkingProgress, MarkingStreamFrame } from "@/lib/markingTypes"
import type { StudentCorrectFrame } from "@/lib/studentTypes"

/*
 * The retry race (L6 I4): the server's newest snapshot for a paper is the PREVIOUS run's
 * "failed" until it admits the new run. MarkingPaper restarts its progress follower through
 * `driveRun`; restarting before admission makes the follower read that stale "failed" and stop,
 * and the board never shows the run. These tests run the real `driveRun` and the real
 * `followProgress` against a fake server that behaves that way.
 */

const snap = (status: MarkingProgress["status"], done = 0): MarkingProgress => ({
  paperId: "p", status, stage: "mark", lost: false, questions: [], done, total: 3,
  etaSeconds: null, paper: null, error: null, missingPages: [],
})

const servers: Array<{ stop: () => void }> = []
afterEach(() => { for (const s of servers.splice(0)) s.stop() })

function fakeServer() {
  const controller = new AbortController()
  let current = snap("failed") // the previous run's terminal snapshot
  let admit: () => void = () => undefined
  const admitted = new Promise<void>((resolve) => { admit = resolve })
  const delivered: MarkingProgress[] = []
  const outcomes: string[] = []
  let followerStarts = 0
  let following: Promise<void> = Promise.resolve()

  /** What the board's follower does on `live.retry()`. */
  const restartFollower = () => {
    followerStarts += 1
    const stream = async function* (): AsyncGenerator<MarkingStreamFrame> {
      yield { type: "progress", progress: current }
    }
    following = followProgress(
      {
        stream, poll: () => Promise.resolve(current), sleep: () => new Promise<void>((resolve) => setTimeout(resolve, 0)),
        onProgress: (x) => delivered.push(x), onError: () => undefined, visibility: null,
      },
      controller.signal,
    ).then((o) => { outcomes.push(o) })
  }

  /** POST /student/correct: nothing until the server claims the run, then frames. */
  async function* run(frames: StudentCorrectFrame[]): AsyncGenerator<StudentCorrectFrame> {
    await admitted
    current = snap("processing", 1)
    for (const f of frames) {
      // The result is persisted before its frame is sent; a follower still polling sees it and stops.
      if (f.phase === "complete") current = snap("complete", 3)
      if (f.type === "error") current = snap("failed", 1)
      yield f
    }
  }

  const server = {
    stop: () => controller.abort(),
    admit: () => admit(), restartFollower, run, delivered, outcomes,
    starts: () => followerStarts, settled: () => following,
  }
  servers.push(server)
  return server
}

const tick = () => new Promise<void>((resolve) => setTimeout(resolve, 0))

describe("driveRun and the progress follower", () => {
  it("does not restart the follower before the server admits the run, then follows the new run", async () => {
    const server = fakeServer()
    const seen: string[] = []
    const driven = driveRun({
      frames: server.run([{ type: "extraction_progress" }, { type: "marking_progress", phase: "complete" }]),
      restartFollower: server.restartFollower,
      onFrame: (f) => seen.push(f.type),
    })
    await tick()
    expect(server.starts()).toBe(0) // still waiting: the stale "failed" must not be read

    server.admit()
    const outcome = await driven
    await server.settled()

    expect(server.starts()).toBe(1)
    const statuses = server.delivered.map((x) => x.status)
    expect(statuses[0]).toBe("processing") // the new run, never the stale "failed"
    expect(statuses).not.toContain("failed")
    expect(outcome.kind).toBe("complete")
    expect(seen).toEqual(["extraction_progress", "marking_progress"])
  })

  it("never restarts the follower for a run the server refuses before any frame", async () => {
    const server = fakeServer()
    const refused = async function* (): AsyncGenerator<StudentCorrectFrame> {
      throw new Error("409")
      yield { type: "unreachable" }
    }
    await expect(driveRun({ frames: refused(), restartFollower: server.restartFollower, onFrame: () => undefined })).rejects.toThrow("409")
    expect(server.starts()).toBe(0)
  })

  it("reports a failure frame, with its message, and restarts the follower to pick up the failed board", async () => {
    const server = fakeServer()
    server.admit()
    const outcome = await driveRun({
      frames: server.run([{ type: "error", message: "No mark scheme" }]),
      restartFollower: server.restartFollower,
      onFrame: () => undefined,
    })
    await server.settled()
    expect(outcome).toEqual({ kind: "failed", message: "No mark scheme" })
    expect(server.starts()).toBe(2) // once on admission, once to read the failure
    expect(server.delivered.at(-1)?.status).toBe("failed") // the restarted follower hands the board the failure
  })

  it("gives a failure frame without a message the generic sentence", async () => {
    const server = fakeServer()
    server.admit()
    const outcome = await driveRun({
      frames: server.run([{ type: "warning" }]),
      restartFollower: server.restartFollower,
      onFrame: () => undefined,
    })
    expect(outcome).toEqual({ kind: "failed", message: "The marking pipeline stopped and didn't report a reason." })
  })

  it("ends quietly when the stream ends without a result", async () => {
    const server = fakeServer()
    server.admit()
    const outcome = await driveRun({ frames: server.run([{ type: "extraction_progress" }]), restartFollower: server.restartFollower, onFrame: () => undefined })
    expect(outcome.kind).toBe("ended")
  })
})
