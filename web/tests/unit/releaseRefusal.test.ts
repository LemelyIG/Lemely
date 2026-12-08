import { MutationObserver, QueryClient } from "@tanstack/query-core"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "../../src/lib/api.ts"
import { markingKeys, releaseBatchOptions } from "../../src/lib/hooks/useMarkingApi.ts"

/*
 * The server refuses the first release of a batch with nothing ready (409 `nothing_to_release`). The
 * screen reads `release.isError` for its "couldn't release" line, so the refusal has to reach the mutation
 * as an error through the real request path, and it has to refetch the counts the teacher decided on.
 */

const refusal = () =>
  new Response(JSON.stringify({ detail: { code: "nothing_to_release", message: "No paper in this batch is ready to release yet." } }), {
    status: 409,
    headers: { "Content-Type": "application/json" },
  })

beforeEach(() => {
  const store = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  })
})

afterEach(() => vi.unstubAllGlobals())

describe("releasing a batch the server says has nothing ready", () => {
  it("fails the mutation with the 409, so the sheet shows its error line", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => refusal()))
    const client = new QueryClient()
    const observer = new MutationObserver(client, releaseBatchOptions(client))

    await expect(observer.mutate("b1")).rejects.toBeInstanceOf(ApiError)

    expect(observer.getCurrentResult()).toMatchObject({ isError: true, isSuccess: false })
    const error = observer.getCurrentResult().error as ApiError
    expect(error.status).toBe(409)
    expect(error.detail).toMatchObject({ code: "nothing_to_release" })
  })

  it("refetches the recent row and the batch, so a stale ready count is replaced", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => refusal()))
    const client = new QueryClient()
    const invalidate = vi.spyOn(client, "invalidateQueries")

    await new MutationObserver(client, releaseBatchOptions(client)).mutate("b1").catch(() => undefined)

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(keys).toContainEqual(markingKeys.recent)
    expect(keys).toContainEqual(["marking", "batch"])
  })

  it("still writes the released batch to the cache on success", async () => {
    const released = { batchId: "b1", released: true, releasedAt: "2026-12-04T10:00:00Z", papers: [], namesNeedYou: 0, readyToRelease: 1, classResults: [] }
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(released), { status: 200, headers: { "Content-Type": "application/json" } })))
    const client = new QueryClient()

    await new MutationObserver(client, releaseBatchOptions(client)).mutate("b1")

    expect(client.getQueryData(markingKeys.batch("b1"))).toEqual(released)
  })
})
