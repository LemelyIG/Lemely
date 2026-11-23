import { MutationObserver, QueryClient, QueryObserver, type Query } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MarkingProgress, RecentUpload, RecentUploadList } from "@/lib/markingTypes"

/*
 * Marking query hooks (redesign L6, Task 8).
 *
 * No DOM or React renderer here (vitest runs in the node environment), so the hooks are
 * CALLED as plain functions with `useQuery` and `useMutation` replaced by recorders that
 * hand back the options react-query would have received. The options are then run through a
 * REAL `QueryClient` / `QueryObserver` / `MutationObserver`, so the query function, the
 * refetch interval and the mutation functions are exercised for real. `useState` and
 * `useEffect` are replaced by a one-slot harness so the progress hook's effect can be run and
 * cleaned up by hand.
 */

const harness = vi.hoisted(() => ({
  client: undefined as unknown,
  queryOptions: undefined as unknown,
  queryResult: {} as Record<string, unknown>,
  effects: [] as Array<() => void | (() => void)>,
  setError: vi.fn(),
  setAttempt: vi.fn(),
  attempt: 0,
  error: null as unknown,
}))

vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react")>()
  return {
    ...actual,
    useEffect: (fn: () => void | (() => void)) => {
      harness.effects.push(fn)
    },
    useState: (initial: unknown) => {
      // The hook declares `error` first, then `attempt`.
      if (initial === null) return [harness.error, harness.setError]
      return [harness.attempt, harness.setAttempt]
    },
  }
})

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>()
  return {
    ...actual,
    useQuery: (options: unknown) => {
      harness.queryOptions = options
      return harness.queryResult
    },
    useMutation: (options: unknown) => options,
    useQueryClient: () => harness.client,
  }
})

const api = vi.hoisted(() => ({
  getMarkingProgress: vi.fn(),
  streamMarkingProgress: vi.fn(),
  detectPaper: vi.fn(),
  choosePaper: vi.fn(),
  getRecentUploads: vi.fn(),
}))
vi.mock("@/lib/markingApi", () => api)

const follow = vi.hoisted(() => ({
  followProgress: vi.fn(),
  abortableSleep: vi.fn(),
}))
vi.mock("@/lib/marking/progressStream", () => follow)

const hooks = await import("@/lib/hooks/useMarkingApi")

interface QueryOptions {
  queryKey: readonly unknown[]
  queryFn: () => Promise<unknown>
  enabled?: boolean
  staleTime?: number
  refetchInterval?: (query: Query<RecentUploadList, Error>) => number | false
}

interface MutationOptions<V> {
  mutationFn: (variables: V) => Promise<unknown>
}

const progress = (over: Partial<MarkingProgress> = {}): MarkingProgress => ({
  paperId: "p1",
  status: "processing",
  stage: "mark",
  lost: false,
  questions: [],
  done: 1,
  total: 3,
  etaSeconds: null,
  paper: null,
  error: null,
  missingPages: [],
  ...over,
})

const upload = (kind: RecentUpload["kind"]): RecentUpload => ({
  paperId: `p-${kind}`,
  title: "Paper",
  code: null,
  uploadedAt: "2026-11-23T00:00:00Z",
  papers: 1,
  kind,
  done: null,
  total: null,
  toReview: null,
  namesNeedYou: null,
})

let client: QueryClient

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  harness.client = client
  harness.queryOptions = undefined
  harness.queryResult = {}
  harness.effects = []
  harness.attempt = 0
  harness.error = null
  harness.setError.mockReset()
  harness.setAttempt.mockReset()
  for (const fn of [...Object.values(api), ...Object.values(follow)]) fn.mockReset()
  follow.followProgress.mockResolvedValue("terminal")
})

afterEach(() => {
  client.clear()
})

describe("markingKeys", () => {
  it("keys progress per paper and keeps the recent list under the teacher uploads prefix", () => {
    expect(hooks.markingKeys.progress("p1")).toEqual(["marking", "progress", "p1"])
    expect(hooks.markingKeys.progress("p2")).not.toEqual(hooks.markingKeys.progress("p1"))
    expect(hooks.markingKeys.recent).toEqual(["teacher", "uploads", "recent"])
  })
})

describe("useRecentUploads", () => {
  function options(): QueryOptions {
    hooks.useRecentUploads()
    return harness.queryOptions as QueryOptions
  }

  function intervalFor(data: RecentUploadList | undefined): number | false {
    const opts = options()
    if (data) client.setQueryData(hooks.markingKeys.recent, data)
    client.getQueryCache().build(client, { queryKey: [...hooks.markingKeys.recent] })
    const query = client.getQueryCache().find<RecentUploadList, Error>({ queryKey: hooks.markingKeys.recent })
    return opts.refetchInterval!(query as Query<RecentUploadList, Error>)
  }

  it("fetches the default page of recent uploads under the recent key", async () => {
    const list: RecentUploadList = { uploads: [upload("marked")] }
    api.getRecentUploads.mockResolvedValue(list)
    const opts = options()
    expect(opts.queryKey).toEqual(hooks.markingKeys.recent)
    const observer = new QueryObserver(client, { ...opts, refetchInterval: false } as never)
    const result = await observer.refetch()
    expect(result.data).toEqual(list)
    expect(api.getRecentUploads).toHaveBeenCalledWith()
  })

  it("polls every 4s while any upload is queued or marking", () => {
    expect(intervalFor({ uploads: [upload("marked"), upload("marking")] })).toBe(4000)
    client.clear()
    expect(intervalFor({ uploads: [upload("queued")] })).toBe(4000)
  })

  it("stops polling once every upload has settled", () => {
    expect(intervalFor({ uploads: [upload("marked"), upload("stopped"), upload("no_scheme")] })).toBe(false)
  })

  it("does not poll before the first response or for an empty list", () => {
    expect(intervalFor(undefined)).toBe(false)
    client.clear()
    expect(intervalFor({ uploads: [] })).toBe(false)
  })
})

describe("paper detection mutations", () => {
  it("useDetectPaper detects the paper id it is given", async () => {
    const result = { paper: null, schemeSource: "none" as const }
    api.detectPaper.mockResolvedValue(result)
    const opts = hooks.useDetectPaper() as unknown as MutationOptions<string>
    const mutation = new MutationObserver<unknown, Error, never>(client, opts as never)
    await expect(mutation.mutate("p1" as never)).resolves.toEqual(result)
    expect(api.detectPaper).toHaveBeenCalledWith("p1")
  })

  it("useChoosePaper sends the paper id and choice together", async () => {
    const result = { paper: null, schemeSource: "official" as const }
    api.choosePaper.mockResolvedValue(result)
    const choice = {
      subjectCode: "0580",
      paperNumber: 4,
      variant: 2,
      sessionMonth: "May/June" as const,
      sessionYear: 2025,
    }
    const opts = hooks.useChoosePaper() as unknown as MutationOptions<{ paperId: string; choice: typeof choice }>
    const mutation = new MutationObserver<unknown, Error, never>(client, opts as never)
    await expect(mutation.mutate({ paperId: "p1", choice } as never)).resolves.toEqual(result)
    expect(api.choosePaper).toHaveBeenCalledWith("p1", choice)
  })

  it("surfaces a refusal to the caller", async () => {
    api.detectPaper.mockRejectedValue(new Error("nope"))
    const opts = hooks.useDetectPaper() as unknown as MutationOptions<string>
    await expect(new MutationObserver<unknown, Error, never>(client, opts as never).mutate("p1" as never)).rejects.toThrow("nope")
  })
})

describe("useMarkingProgress", () => {
  it("reads the paper's progress once and never goes stale on its own", async () => {
    api.getMarkingProgress.mockResolvedValue(progress())
    hooks.useMarkingProgress("p1")
    const opts = harness.queryOptions as QueryOptions
    expect(opts.queryKey).toEqual(hooks.markingKeys.progress("p1"))
    expect(opts.enabled).toBe(true)
    expect(opts.staleTime).toBe(Number.POSITIVE_INFINITY)
    await expect(opts.queryFn()).resolves.toEqual(progress())
    expect(api.getMarkingProgress).toHaveBeenCalledWith("p1")
  })

  it("is disabled, not loading and has no effect work without a paper id", () => {
    harness.queryResult = { data: undefined, isPending: true, isError: false }
    const live = hooks.useMarkingProgress(undefined)
    expect((harness.queryOptions as QueryOptions).enabled).toBe(false)
    expect(live.loading).toBe(false)
    expect(harness.effects[0]()).toBeUndefined()
    expect(follow.followProgress).not.toHaveBeenCalled()
  })

  it("reports loading only while the first read is pending", () => {
    harness.queryResult = { data: undefined, isPending: true, isError: false }
    expect(hooks.useMarkingProgress("p1").loading).toBe(true)
    harness.queryResult = { data: progress(), isPending: false, isError: false }
    const live = hooks.useMarkingProgress("p1")
    expect(live.loading).toBe(false)
    expect(live.progress).toEqual(progress())
    expect(live.error).toBeNull()
  })

  it("surfaces a failed first read only when there is no cached progress", () => {
    const failure = new Error("read failed")
    harness.queryResult = { data: undefined, isPending: false, isError: true, error: failure }
    expect(hooks.useMarkingProgress("p1").error).toBe(failure)
    harness.queryResult = { data: progress(), isPending: false, isError: true, error: failure }
    expect(hooks.useMarkingProgress("p1").error).toBeNull()
  })

  it("prefers the follower's own error over the query error", () => {
    const streamFailure = new Error("stream and poll failed")
    harness.error = streamFailure
    harness.queryResult = { data: undefined, isPending: false, isError: true, error: new Error("read failed") }
    expect(hooks.useMarkingProgress("p1").error).toBe(streamFailure)
  })

  it("follows the stream, writes each frame into the cache and aborts on cleanup", async () => {
    hooks.useMarkingProgress("p1")
    expect(harness.effects).toHaveLength(1)
    const cleanup = harness.effects[0]() as () => void
    expect(harness.setError).toHaveBeenCalledWith(null)

    const [deps, signal] = follow.followProgress.mock.calls[0]
    expect(signal.aborted).toBe(false)
    expect(deps.sleep).toBe(follow.abortableSleep)
    expect(deps.onError).toBe(harness.setError)

    const next = progress({ done: 2 })
    deps.onProgress(next)
    expect(client.getQueryData(hooks.markingKeys.progress("p1"))).toEqual(next)

    const abort = new AbortController().signal
    deps.stream(abort)
    expect(api.streamMarkingProgress).toHaveBeenCalledWith("p1", abort)
    deps.poll()
    expect(api.getMarkingProgress).toHaveBeenCalledWith("p1")

    cleanup()
    expect(signal.aborted).toBe(true)
  })

  it("retry restarts the follower and refetches the first read", () => {
    const refetch = vi.fn().mockResolvedValue(undefined)
    harness.queryResult = { data: undefined, isPending: false, isError: true, error: new Error("x"), refetch }
    harness.attempt = 4
    const live = hooks.useMarkingProgress("p1")
    live.retry()
    expect(harness.setAttempt).toHaveBeenCalledTimes(1)
    const bump = harness.setAttempt.mock.calls[0][0] as (n: number) => number
    expect(bump(4)).toBe(5)
    expect(refetch).toHaveBeenCalledTimes(1)
  })
})
