import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"

const auth = vi.hoisted(() => ({ owner: "a" }))
vi.mock("@/lib/auth/storage", () => ({ getSession: () => ({ userId: auth.owner, role: "student" }) }))
vi.mock("@/lib/hooks/useStudentApi", () => ({ runCorrection: vi.fn(), uploadScan: vi.fn() }))
vi.mock("@/lib/offline/uploadQueue", () => ({
  drainUploadQueue: vi.fn(),
  listQueuedUploads: vi.fn(),
  rearmFailedUploads: vi.fn(),
  removeFailedUploads: vi.fn(),
}))

import { QueuedUploadsBannerView } from "@/components/scan/QueuedUploadsBanner"
import { drainUploadQueue, listQueuedUploads, type QueuedUpload } from "@/lib/offline/uploadQueue"
import { drainOnce, getUploadQueueSnapshot, refreshUploadQueue } from "@/lib/offline/useUploadQueue"

const drainMock = vi.mocked(drainUploadQueue)
const listMock = vi.mocked(listQueuedUploads)
const done = { drained: [], failed: [] }

const queued = (overrides: Partial<QueuedUpload> = {}): QueuedUpload => ({
  ownerId: "a",
  id: "q1",
  idempotencyKey: "k1",
  scan: new Blob(["x"]),
  scanName: "scan.pdf",
  markScheme: null,
  createdAt: Date.now(),
  attempts: 0,
  status: "queued",
  ...overrides,
})

beforeEach(() => {
  drainMock.mockReset()
  listMock.mockReset()
  listMock.mockResolvedValue([])
})

describe("drainOnce guard", () => {
  it("shares one drain between overlapping callers", async () => {
    let finish!: () => void
    drainMock.mockReturnValue(new Promise((res) => { finish = () => res(done) }))
    const a = drainOnce()
    const b = drainOnce()
    expect(drainMock).toHaveBeenCalledTimes(1)
    finish()
    await Promise.all([a, b])
  })

  it("releases after success", async () => {
    drainMock.mockResolvedValue(done)
    await drainOnce()
    await drainOnce()
    expect(drainMock).toHaveBeenCalledTimes(2)
  })

  it("releases after a rejected drain and does not reject itself", async () => {
    drainMock.mockRejectedValueOnce(new Error("idb down"))
    await expect(drainOnce()).resolves.toBeUndefined()
    drainMock.mockResolvedValue(done)
    await drainOnce()
    expect(drainMock).toHaveBeenCalledTimes(2)
  })
})

describe("the queue list every hook instance shares", () => {
  it("never shows or counts another student's papers, including from a list read before the switch", async () => {
    listMock.mockResolvedValue([queued(), queued({ id: "theirs", ownerId: "b", attempts: 5 })])
    await refreshUploadQueue()
    expect(getUploadQueueSnapshot().map((e) => e.id)).toEqual(["q1"])
    auth.owner = "b"
    try { expect(getUploadQueueSnapshot()).toEqual([]) } finally { auth.owner = "a" }
  })

  it("never shows or counts a paper with no recorded owner, to any student", async () => {
    listMock.mockResolvedValue([queued({ id: "legacy", ownerId: undefined, attempts: 5 })])
    await refreshUploadQueue()
    expect(getUploadQueueSnapshot()).toEqual([])
    auth.owner = "b"
    try {
      await refreshUploadQueue()
      expect(getUploadQueueSnapshot()).toEqual([])
    } finally { auth.owner = "a" }
  })

  it("splits what is still waiting from what has failed", async () => {
    listMock.mockResolvedValue([
      queued({ id: "late", createdAt: Date.now() - 1000 }),
      queued({ id: "capped", attempts: 5, createdAt: Date.now() - 2000, title: "Maths", pages: 3 }),
    ])
    await refreshUploadQueue()
    expect(getUploadQueueSnapshot()).toEqual([
      { id: "capped", title: "Maths", pages: 3, createdAt: expect.any(Number), failed: true },
      { id: "late", title: "scan.pdf", pages: null, createdAt: expect.any(Number), failed: false },
    ])
  })

  it("keeps the last list, as a new array, when the store cannot be read", async () => {
    listMock.mockResolvedValue([queued()])
    await refreshUploadQueue()
    const before = getUploadQueueSnapshot()
    listMock.mockRejectedValue(new Error("idb down"))
    await expect(refreshUploadQueue()).resolves.toBeUndefined()
    expect(getUploadQueueSnapshot()).toEqual(before)
    expect(getUploadQueueSnapshot()).not.toBe(before)
  })
})

/*
 * The banner's "Sending…" is `tappedAt === entries`: the list the student tapped on is still the
 * current one. No renderer here can click a button (node environment, no DOM), so these drive the
 * same expression against the real shared list and the real drain guard.
 */
describe("Sending… on the banner button", () => {
  const button = (tappedAt: unknown) =>
    renderToStaticMarkup(
      createElement(QueuedUploadsBannerView, {
        count: 1,
        onRetry: () => {},
        sending: tappedAt === getUploadQueueSnapshot(),
      }),
    ).match(/<button[^>]*>([^<]*)<\/button>/)?.[1]

  beforeEach(async () => {
    listMock.mockResolvedValue([queued()])
    await refreshUploadQueue()
  })

  it("shows from the tap until the drain settles, then returns to Try now", async () => {
    let finish!: () => void
    drainMock.mockReturnValue(new Promise((res) => { finish = () => res({ drained: [], failed: ["q1"] }) }))
    const tappedAt = getUploadQueueSnapshot()
    const settled = drainOnce()
    expect(button(tappedAt)).toBe("Sending…")
    finish()
    await settled
    expect(button(tappedAt)).toBe("Try now")
  })

  it("returns to Try now when the drain rejects", async () => {
    let fail!: (error: Error) => void
    drainMock.mockReturnValue(new Promise((_, rej) => { fail = rej }))
    const tappedAt = getUploadQueueSnapshot()
    const settled = drainOnce()
    expect(button(tappedAt)).toBe("Sending…")
    fail(new Error("idb down"))
    await settled
    expect(button(tappedAt)).toBe("Try now")
  })

  it("returns to Try now for a tap that joined a drain already running", async () => {
    let finish!: () => void
    drainMock.mockReturnValue(new Promise((res) => { finish = () => res(done) }))
    const running = drainOnce()
    const tappedAt = getUploadQueueSnapshot()
    const joined = drainOnce()
    expect(drainMock).toHaveBeenCalledTimes(1)
    expect(button(tappedAt)).toBe("Sending…")
    finish()
    await Promise.all([running, joined])
    expect(button(tappedAt)).toBe("Try now")
  })
})
