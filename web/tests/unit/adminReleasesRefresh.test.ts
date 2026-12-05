import { QueryClient, QueryObserver } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { ReleaseChangeset } from "@/lib/adminRelease"

/*
 * Review Focus 2 (#410): a landed rollback reaches done on production's answer,
 * not after the screen's refetches; a stale rows page recovers the preview.
 */

const listTransferRows = vi.fn()
vi.mock("@/lib/adminRelease", async (original) => ({
  ...(await original<typeof import("@/lib/adminRelease")>()),
  listTransferRows: (...args: unknown[]) => listTransferRows(...args),
}))

const model = await import("@/portals/admin/screens/releases/releaseModel")

const never = () => new Promise<never>(() => {})
const change = { id: "cs-9", requestId: "req-1" } as ReleaseChangeset
/** Resolves to "pending" if `promise` has not settled once the queue drains. */
const settled = async <T,>(promise: Promise<T>) => Promise.race([promise, new Promise<"pending">((r) => setTimeout(() => r("pending"), 20))])

afterEach(() => listTransferRows.mockReset())

describe("a rollback's requests", () => {
  it("answers the submit as soon as production does, without waiting on any refetch", async () => {
    const refresh = vi.fn(never)
    const calls = model.rollbackRequests({ send: () => Promise.resolve(change), history: never, requestId: () => "req-1", refresh })
    expect(await settled(calls.submit(new AbortController().signal))).toBe(change)
  })

  it("answers Check again from the history, starting the refresh without waiting on it", async () => {
    const refresh = vi.fn(never)
    const calls = model.rollbackRequests({ send: never, history: () => Promise.resolve([{ requestId: "req-1" }]), requestId: () => "req-1", refresh })
    expect(await settled(calls.check())).toEqual({ landed: true })
    expect(refresh).toHaveBeenCalledTimes(1)
    const missing = model.rollbackRequests({ send: never, history: () => Promise.resolve([{ requestId: "other" }]), requestId: () => "req-1", refresh })
    expect(await settled(missing.check())).toEqual({ landed: false })
  })

  it("refreshes history, the live release and release previews, joining a refetch already out", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const fetches: Record<string, AbortSignal[]> = {}
    const watch = (queryKey: readonly unknown[]) => {
      const name = String(queryKey[4])
      fetches[name] = []
      new QueryObserver(client, {
        queryKey,
        queryFn: ({ signal }) => {
          fetches[name].push(signal)
          return new Promise((resolve) => setTimeout(() => resolve(name), 50))
        },
      }).subscribe(() => {})
    }
    watch(model.releaseKeys.summary("production"))
    watch(model.releaseKeys.history("production", 1))
    watch(model.releaseKeys.preview("t-1", { driftSha256: null, removalsSha256: null }))
    watch(model.releaseKeys.rollbackPreview("cs-1"))
    await new Promise((r) => setTimeout(r, 60))
    void model.refreshAfterRollback(client)
    // Check again and the done effect both refresh: the second joins the first.
    void model.refreshAfterRollback(client)
    await new Promise((r) => setTimeout(r, 60))
    expect(Object.fromEntries(Object.entries(fetches).map(([name, signals]) => [name, signals.length]))).toEqual({
      summary: 2,
      history: 2,
      preview: 2,
      "rollback-preview": 1,
    })
    expect(Object.values(fetches).flat().some((signal) => signal.aborted)).toBe(false)
    client.clear()
  })
})

describe("the full drift and removals list", () => {
  const query = { dataset: "grade_boundaries" as const, category: "drift" as const, page: 2, pageSize: 50, listSha256: "d-1" }

  it("asks for a new release preview when production says the list moved", async () => {
    const client = new QueryClient()
    const invalidate = vi.spyOn(client, "invalidateQueries")
    const stale = new ApiError(409, "Conflict", { code: "preview_stale" })
    listTransferRows.mockRejectedValueOnce(stale)
    await expect(model.readTransferRows(client, "t-1", query, {})).rejects.toBe(stale)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: model.RELEASE_PREVIEWS }, { cancelRefetch: false })
  })

  it("leaves the preview alone on other answers", async () => {
    const client = new QueryClient()
    const invalidate = vi.spyOn(client, "invalidateQueries")
    listTransferRows.mockResolvedValueOnce({ rows: [], total: 0, page: 2 })
    await expect(model.readTransferRows(client, "t-1", query, {})).resolves.toEqual({ rows: [], total: 0, page: 2 })
    listTransferRows.mockRejectedValueOnce(new ApiError(503, "Unavailable", { code: "busy_retry" }))
    await expect(model.readTransferRows(client, "t-1", query, {})).rejects.toBeInstanceOf(ApiError)
    expect(invalidate).not.toHaveBeenCalled()
    expect(listTransferRows).toHaveBeenCalledWith("t-1", query, {})
  })
})
