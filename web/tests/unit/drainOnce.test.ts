import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("@/lib/hooks/useStudentApi", () => ({ runCorrection: vi.fn(), uploadScan: vi.fn() }))
vi.mock("@/lib/offline/uploadQueue", () => ({ drainUploadQueue: vi.fn(), listQueuedUploads: vi.fn() }))

import { drainUploadQueue } from "@/lib/offline/uploadQueue"
import { drainOnce } from "@/lib/offline/useUploadQueue"

const drainMock = vi.mocked(drainUploadQueue)
const done = { drained: [], failed: [] }

describe("drainOnce guard", () => {
  beforeEach(() => drainMock.mockReset())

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
