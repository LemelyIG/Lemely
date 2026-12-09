import { describe, expect, it, vi } from "vitest"
import { batchesBeingSent, isReleaseHeld, retryPlan } from "@/lib/marking/bulkUpload"
import { sendBatchFiles, type FailedRow, type SendApi, type SendItem, type SentFile } from "@/lib/marking/sendSession"

/*
 * The send flow MarkPapers wires: the batch id stamped on each entry the moment its batch opens (so Release
 * is held while files go up), and the failed-row record a Retry plans from. `useState` is replaced by two
 * plain variables, so the real flow runs end to end with no browser.
 */

const item = (name: string): SendItem => ({ key: `k-${name}`, file: new File(["%PDF"], `${name}.pdf`) })

function session(items: SendItem[]) {
  // What `onFiles` seeds before it sends: every entry is already "sending", with no batch yet.
  let received: SentFile[] = items.map((i) => ({ key: i.key, name: i.file.name, size: 4, skipped: null, state: "sending" }))
  let failed: FailedRow[] = []
  return {
    get received() { return received },
    get failed() { return failed },
    state: {
      setReceived: (update: (files: SentFile[]) => SentFile[]) => { received = update(received) },
      setFailedRows: (update: (rows: FailedRow[]) => FailedRow[]) => { failed = update(failed) },
    },
  }
}

/** An upload the test settles by hand, so the moment "files are going up" can be looked at. */
function pendingUploads() {
  const settle = new Map<string, { ok: (v: unknown) => void; no: (e: unknown) => void }>()
  const upload: SendApi["upload"] = (file) => new Promise((ok, no) => { settle.set(file.name, { ok, no }) })
  return { upload, settle }
}

const base = (items: SendItem[], over: Partial<Parameters<typeof sendBatchFiles>[0]> = {}) => {
  const s = session(items)
  const api = pendingUploads()
  const createBatch = vi.fn(async () => ({ batchId: "b1" }))
  const refreshRecent = vi.fn()
  const run = (extra: Partial<Parameters<typeof sendBatchFiles>[0]> = {}) =>
    sendBatchFiles({ items, joinBatch: null, markScheme: null, group: "g1", api: { createBatch, upload: api.upload }, state: s.state, refreshRecent, ...over, ...extra })
  return { s, api, createBatch, refreshRecent, run }
}

describe("sendBatchFiles: holding Release while files go up", () => {
  it("stamps the new batch on every entry as soon as it opens, and lets go when the last file lands", async () => {
    const items = [item("a"), item("b")]
    const t = base(items)
    const done = t.run()

    await vi.waitFor(() => expect(batchesBeingSent(t.s.received)).toEqual(new Set(["b1"])))
    expect(t.s.received.map((f) => f.batchId)).toEqual(["b1", "b1"])
    expect(t.createBatch).toHaveBeenCalledTimes(1)

    await vi.waitFor(() => expect(t.api.settle.size).toBe(2))
    t.api.settle.get("a.pdf")!.ok({ paperId: "p-a" })
    t.api.settle.get("b.pdf")!.ok({ paperId: "p-b" })
    await done

    expect(batchesBeingSent(t.s.received)).toEqual(new Set())
    expect(t.s.received.map((f) => [f.state, f.paperId])).toEqual([["sent", "p-a"], ["sent", "p-b"]])
  })

  it("holds a batch a retry joins at once, before anything is sent", async () => {
    const items = [item("a")]
    const t = base(items, { joinBatch: "b0" })
    const done = t.run()

    expect(batchesBeingSent(t.s.received)).toEqual(new Set(["b0"]))
    expect(t.createBatch).not.toHaveBeenCalled()

    await vi.waitFor(() => expect(t.api.settle.size).toBe(1))
    t.api.settle.get("a.pdf")!.ok({ paperId: "p-a" })
    await done
    expect(batchesBeingSent(t.s.received)).toEqual(new Set())
  })

  it("stamps only the files of this run", async () => {
    const mine = [item("a")]
    const other = item("z")
    const t = base(mine)
    t.s.state.setReceived((r) => [...r, { key: other.key, name: "z.pdf", size: 4, skipped: null, state: "sending" }])
    const done = t.run()

    await vi.waitFor(() => expect(t.s.received[0].batchId).toBe("b1"))
    expect(t.s.received[1].batchId).toBeUndefined()

    await vi.waitFor(() => expect(t.api.settle.size).toBe(1))
    t.api.settle.get("a.pdf")!.ok({ paperId: "p-a" })
    await done
  })

  it("sends each file into the batch it opened, with its own crops", async () => {
    const crops = [{ page: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]] as [number, number][], rotation: 0 as const }]
    const items = [{ ...item("a"), crops }, item("b")]
    const seen: unknown[] = []
    const t = base(items, { api: { createBatch: async () => ({ batchId: "b1" }), upload: async (file, opts) => { seen.push([file.name, opts.batchId, opts.crops]); return { paperId: file.name } } } })
    await t.run()
    expect(seen).toEqual([["a.pdf", "b1", crops], ["b.pdf", "b1", undefined]])
  })
})

describe("sendBatchFiles: what identifies an upload to the server", () => {
  it("sends each file's own key as its Idempotency-Key, so a retry of the same file is the same upload", async () => {
    const seen: unknown[] = []
    const t = base([item("a"), item("b")], {
      api: { createBatch: async () => ({ batchId: "b1" }), upload: async (file, opts) => { seen.push([file.name, opts.idempotencyKey]); return { paperId: file.name } } },
    })
    await t.run()
    expect(seen).toEqual([["a.pdf", "k-a"], ["b.pdf", "k-b"]])
  })

  it("sends the account that began the upload, and keeps it on the failed row for a retry", async () => {
    const owned = { ...item("a"), ownerId: "teacher-1" }
    const seen: unknown[] = []
    const t = base([owned], {
      api: { createBatch: async () => ({ batchId: "b1" }), upload: async (_file, opts) => { seen.push(opts.ownerId); throw { status: 0 } } },
    })
    await t.run()
    expect(seen).toEqual(["teacher-1"])
    expect(t.s.failed[0]).toMatchObject({ key: "k-a", ownerId: "teacher-1" })
  })

  it("sends no owner for a file that has none", async () => {
    const seen: unknown[] = []
    const t = base([item("a")], {
      api: { createBatch: async () => ({ batchId: "b1" }), upload: async (file, opts) => { seen.push(opts.ownerId); return { paperId: file.name } } },
    })
    await t.run()
    expect(seen).toEqual([undefined])
  })
})

describe("sendBatchFiles: the failed rows a Retry plans from", () => {
  it("records a file refused by a released batch as closed, with its group and batch, and stops holding", async () => {
    const items = [item("a"), item("b")]
    const t = base(items)
    const done = t.run()
    await vi.waitFor(() => expect(t.api.settle.size).toBe(2))
    t.api.settle.get("a.pdf")!.no({ status: 409 })
    t.api.settle.get("b.pdf")!.ok({ paperId: "p-b" })
    await done

    expect(t.s.failed).toHaveLength(1)
    expect(t.s.failed[0]).toMatchObject({ key: "k-a", group: "g1", batchId: "b1", closed: true })
    expect(t.s.failed[0].row).toMatchObject({ title: "a.pdf", paperId: null, action: { kind: "retry" }, status: { tone: "bad" } })
    expect(t.s.received.map((f) => f.state)).toEqual(["failed", "sent"])
    expect(batchesBeingSent(t.s.received)).toEqual(new Set())
  })

  it("keeps a file that failed for the network open: it is not a closed batch", async () => {
    const t = base([item("a")])
    const done = t.run()
    await vi.waitFor(() => expect(t.api.settle.size).toBe(1))
    t.api.settle.get("a.pdf")!.no({ status: 0 })
    await done

    expect(t.s.failed[0]).toMatchObject({ batchId: "b1", closed: false })
    expect(t.s.failed[0].row.status.text).toBe("Couldn’t send · no connection")
  })

  it("fails every file of a batch that could not be opened under one group and no batch, so one Retry sends them all", async () => {
    const items = [item("a"), item("b"), item("c")]
    const t = base(items)
    const done = t.run({ api: { createBatch: async () => { throw { status: 500 } }, upload: t.api.upload } })
    await done

    expect(t.s.failed.map((f) => [f.key, f.group, f.batchId, f.closed])).toEqual([
      ["k-a", "g1", null, false],
      ["k-b", "g1", null, false],
      ["k-c", "g1", null, false],
    ])
    expect(t.api.settle.size).toBe(0)
    expect(retryPlan(t.s.failed, "k-b")).toEqual({ keys: ["k-a", "k-b", "k-c"], batchId: null })
    expect(batchesBeingSent(t.s.received)).toEqual(new Set())
  })

  it("replaces the failed row of a file that fails again instead of listing it twice", async () => {
    const t = base([item("a")])
    for (const group of ["g1", "g2"]) {
      const done = t.run({ group })
      await vi.waitFor(() => expect(t.api.settle.size).toBe(1))
      t.api.settle.get("a.pdf")!.no({ status: 500 })
      t.api.settle.clear()
      await done
    }
    expect(t.s.failed.map((f) => [f.key, f.group])).toEqual([["k-a", "g2"]])
  })
})

describe("sendBatchFiles: refreshing the recent list", () => {
  it("refreshes after each finished paper and once at the end", async () => {
    const t = base([item("a"), item("b")])
    const done = t.run()
    await vi.waitFor(() => expect(t.api.settle.size).toBe(2))
    t.api.settle.get("a.pdf")!.ok({ paperId: "p-a" })
    t.api.settle.get("b.pdf")!.no({ status: 500 })
    await done
    expect(t.refreshRecent).toHaveBeenCalledTimes(2) // paper a, then the end of the run
  })
})

describe("isReleaseHeld", () => {
  const sending = new Set(["b1"])
  it("holds a batch this tab is still sending to", () => expect(isReleaseHeld("b1", sending)).toBe(true))
  it("lets any other batch go", () => expect(isReleaseHeld("b2", sending)).toBe(false))
  it("holds nothing when no batch is open", () => expect(isReleaseHeld(null, sending)).toBe(false))
})
