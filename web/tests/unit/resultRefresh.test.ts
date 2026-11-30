import { MutationObserver, QueryClient, QueryObserver } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"

/* Real QueryClient, real observers: what a cache does with a save that outlives its sheet is a cache
   behaviour, and a mock of `invalidateQueries` would pass whether or not the cache ever refetched. */
const request = vi.fn()
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  request: (...args: unknown[]) => request(...args),
}))
vi.mock("@/lib/selfReview", () => ({ clearDraft: vi.fn() }))

const { fetchFreshResult, paperResultKey } = await import("@/lib/hooks/usePaperResultApi")
const { submitSelfReviewOptions } = await import("@/lib/hooks/useSelfReviewApi")

beforeEach(() => {
  request.mockReset()
})

describe("a self-review save that settles after the sheet has closed", () => {
  it("still refetches that attempt's result, so the new mark reaches the page", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const key = paperResultKey("a1")
    let loads = 0
    const page = new QueryObserver(client, { queryKey: key, queryFn: async () => ++loads })
    const unsubscribe = page.subscribe(() => {})
    await vi.waitFor(() => expect(page.getCurrentResult().data).toBe(1))

    let settle: (value: unknown) => void = () => {}
    request.mockReturnValueOnce(new Promise((resolve) => { settle = resolve }))
    const save = new MutationObserver(client, submitSelfReviewOptions(client))
    const saved = save.mutate({ attemptId: "a1", questionResultId: "qr-8", submission: { points: [] } })

    // The student closes the sheet while the POST is pending: the close refreshes, and reads the old mark.
    await client.invalidateQueries({ queryKey: key })
    expect(loads).toBe(2)
    // The sheet and its panel unmount; the save carries on without them.
    save.reset()

    settle({ status: "revealed" })
    await saved
    await vi.waitFor(() => expect(loads).toBe(3))
    unsubscribe()
  })

  it("refreshes only the attempt that was submitted", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const loads = { a1: 0, a2: 0 }
    const pages = (["a1", "a2"] as const).map(
      (id) => new QueryObserver(client, { queryKey: paperResultKey(id), queryFn: async () => ++loads[id] }),
    )
    const stops = pages.map((page) => page.subscribe(() => {}))
    await vi.waitFor(() => expect(pages.map((page) => page.getCurrentResult().data)).toEqual([1, 1]))

    request.mockResolvedValueOnce({ status: "revealed" })
    await new MutationObserver(client, submitSelfReviewOptions(client)).mutate({
      attemptId: "a1",
      questionResultId: "qr-8",
      submission: { points: [] },
    })
    await vi.waitFor(() => expect(loads.a1).toBe(2))
    expect(loads.a2).toBe(1)
    for (const stop of stops) stop()
  })
})

describe("fetchFreshResult: reconciling after a send whose outcome is unknown", () => {
  it("asks the server for that attempt's result even when the cache calls it fresh, and caches the answer", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Number.POSITIVE_INFINITY, retry: false } } })
    client.setQueryData(paperResultKey("a1"), { attemptId: "a1", stale: true })
    request.mockResolvedValueOnce({ attemptId: "a1", fresh: true })

    const fresh = await fetchFreshResult(client, "a1")

    expect(request).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledWith("/attempts/a1/result")
    expect(fresh).toEqual({ attemptId: "a1", fresh: true })
    expect(client.getQueryData(paperResultKey("a1"))).toEqual({ attemptId: "a1", fresh: true })
  })

  it("rejects when the refetch fails, and leaves the cached result where it was", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(paperResultKey("a1"), { attemptId: "a1", stale: true })
    request.mockRejectedValueOnce(new Error("offline"))

    await expect(fetchFreshResult(client, "a1")).rejects.toThrow("offline")
    expect(client.getQueryData(paperResultKey("a1"))).toEqual({ attemptId: "a1", stale: true })
  })
})
