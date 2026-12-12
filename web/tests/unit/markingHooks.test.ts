import { MutationObserver, QueryClient, QueryObserver, type Query } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { Batch, MarkingProgress, PaperLink, RecentUpload, RecentUploadList, StudentOption } from "@/lib/markingTypes"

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
    useCallback: (fn: unknown) => fn,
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
  discardUpload: vi.fn(),
  getRecentUploads: vi.fn(),
  setPaperStudent: vi.fn(),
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
  refetchInterval?: (query: Query<never, Error>) => number | false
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
    return opts.refetchInterval!(query as never)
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

  it("useDiscardUpload removes the one upload it is given, and a refusal reaches the caller", async () => {
    api.discardUpload.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("This paper has already been marked"))
    const opts = hooks.useDiscardUpload() as unknown as MutationOptions<string>
    await new MutationObserver<unknown, Error, never>(client, opts as never).mutate("p1" as never)
    expect(api.discardUpload).toHaveBeenCalledWith("p1")
    await expect(new MutationObserver<unknown, Error, never>(client, opts as never).mutate("p2" as never)).rejects.toThrow("already been marked")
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

describe("useMarkingProgress: one ordered writer", () => {
  const key = () => hooks.markingKeys.progress("p1")

  /** Start the first read, held open, with the follower's `onProgress` ready to write. */
  async function readInFlight() {
    let answer!: (p: MarkingProgress) => void
    api.getMarkingProgress.mockReturnValue(
      new Promise<MarkingProgress>((resolve) => {
        answer = resolve
      }),
    )
    hooks.useMarkingProgress("p1")
    const opts = harness.queryOptions as QueryOptions
    harness.effects[0]()
    const [deps] = follow.followProgress.mock.calls[0]
    const read = client.fetchQuery({ ...opts, staleTime: 0 } as never)
    await vi.waitFor(() => expect(api.getMarkingProgress).toHaveBeenCalled())
    return { answer, read, onProgress: deps.onProgress as (p: MarkingProgress) => void }
  }

  it("keeps a frame the stream wrote while the first read was still in flight", async () => {
    const { answer, read, onProgress } = await readInFlight()
    onProgress(progress({ status: "complete", done: 3 }))
    answer(progress({ status: "processing", done: 1 }))
    await read
    expect(client.getQueryData(key())).toEqual(progress({ status: "complete", done: 3 }))
  })

  it("keeps the failure the stream reported while a refetch was in flight", async () => {
    const { answer, read, onProgress } = await readInFlight()
    onProgress(progress({ status: "failed", done: 1, error: "boom" }))
    answer(progress({ status: "processing", done: 1 }))
    await read
    expect(client.getQueryData<MarkingProgress>(key())?.status).toBe("failed")
  })

  it("takes the read when the stream wrote nothing meanwhile", async () => {
    const { answer, read } = await readInFlight()
    answer(progress({ status: "processing", done: 2 }))
    await read
    expect(client.getQueryData(key())).toEqual(progress({ status: "processing", done: 2 }))
  })

  it("takes a read that began after the stream's last frame", async () => {
    client.setQueryData(key(), progress({ status: "processing", done: 1 }))
    api.getMarkingProgress.mockResolvedValue(progress({ status: "processing", done: 2 }))
    hooks.useMarkingProgress("p1")
    await client.fetchQuery({ ...(harness.queryOptions as QueryOptions), staleTime: 0 } as never)
    expect(client.getQueryData(key())).toEqual(progress({ status: "processing", done: 2 }))
  })
})

describe("useChooseStudent", () => {
  const OPTION: StudentOption = { studentId: "s1", displayName: "Sam", className: "10A", suggested: false }
  const OPEN: PaperLink = { state: "no_match", student: null }
  const progressKey = () => hooks.markingKeys.progress("p1")
  const batchKey = () => hooks.markingKeys.batch("b1")
  const row = (over: Partial<RecentUpload> = {}): RecentUpload => ({
    ...upload("marked"),
    paperId: "p1",
    batchId: "b1",
    papers: 1,
    link: OPEN,
    ...over,
  })
  const paper = (id: string, over: Partial<Batch["papers"][number]> = {}): Batch["papers"][number] => ({
    paperId: id,
    status: "processing",
    link: OPEN,
    released: false,
    notShown: false,
    ...over,
  })
  const batch = (papers: Batch["papers"]): Batch => ({
    batchId: "b1",
    released: false,
    releasedAt: null,
    papers,
    namesNeedYou: papers.length,
    readyToRelease: 0,
    classResults: [],
  })

  /** A save that stays open until the test settles it. */
  function heldSave() {
    let fail!: (error: unknown) => void
    let succeed!: () => void
    api.setPaperStudent.mockReturnValue(
      new Promise((resolve, reject) => {
        fail = reject
        succeed = () => resolve({ link: OPEN, options: [] })
      }),
    )
    return { fail, succeed }
  }

  it("puts back only the link when the save fails, leaving progress that moved on", async () => {
    client.setQueryData(progressKey(), progress({ status: "processing", done: 1, link: OPEN }))
    const save = heldSave()
    const pending = hooks.useChooseStudent()("p1", OPTION, null)
    expect(client.getQueryData<MarkingProgress>(progressKey())?.link?.state).toBe("confirmed")
    // The stream reports completion while the save is out.
    client.setQueryData(progressKey(), progress({ status: "complete", done: 3, link: { state: "confirmed", student: { studentId: "s1", displayName: "Sam" } } }))
    save.fail(Object.assign(new Error("nope"), { status: 500 }))
    expect((await pending).ok).toBe(false)
    const after = client.getQueryData<MarkingProgress>(progressKey())
    expect(after?.status).toBe("complete")
    expect(after?.done).toBe(3)
    expect(after?.link).toEqual(OPEN)
  })

  it("puts back one paper's link in the batch and the recent list, keeping rows and papers that arrived meanwhile", async () => {
    client.setQueryData(markingKeysRecent(), { uploads: [row()] })
    client.setQueryData(batchKey(), batch([paper("p1")]))
    const save = heldSave()
    const pending = hooks.useChooseStudent()("p1", OPTION, "b1")
    // A poll lands while the save is out: p1 finished, p2 appeared, a new upload is listed.
    client.setQueryData(batchKey(), batch([paper("p1", { status: "complete", link: { state: "confirmed", student: { studentId: "s1", displayName: "Sam" } } }), paper("p2")]))
    client.setQueryData(markingKeysRecent(), { uploads: [row({ link: { state: "confirmed", student: { studentId: "s1", displayName: "Sam" } } }), row({ paperId: "p9", batchId: "b9", link: OPEN })] })
    save.fail(Object.assign(new Error("nope"), { status: 500 }))
    await pending
    const b = client.getQueryData<Batch>(batchKey())
    expect(b?.papers.map((p) => p.paperId)).toEqual(["p1", "p2"])
    expect(b?.papers[0].status).toBe("complete")
    expect(b?.papers[0].link).toEqual(OPEN)
    const list = client.getQueryData<RecentUploadList>(markingKeysRecent())
    expect(list?.uploads.map((u) => u.paperId)).toEqual(["p1", "p9"])
    expect(list?.uploads[0].link).toEqual(OPEN)
  })

  it("reconciles progress after a failed save as well as a good one", async () => {
    const invalidate = vi.spyOn(client, "invalidateQueries")
    const failing = heldSave()
    const failed = hooks.useChooseStudent()("p1", OPTION, null)
    failing.fail(Object.assign(new Error("nope"), { status: 500 }))
    await failed
    expect(invalidate).toHaveBeenCalledWith({ queryKey: progressKey() })
    invalidate.mockClear()
    const good = heldSave()
    const saved = hooks.useChooseStudent()("p1", OPTION, null)
    good.succeed()
    await saved
    expect(invalidate).toHaveBeenCalledWith({ queryKey: progressKey() })
  })
})

function markingKeysRecent() {
  return hooks.markingKeys.recent
}

describe("polling while a cover read is under way", () => {
  const READING: PaperLink = { state: "reading", student: null }
  const DONE: PaperLink = { state: "auto", student: { studentId: "s1", displayName: "Sam" } }

  function intervalOf(key: readonly unknown[], data: unknown): number | false {
    const opts = harness.queryOptions as QueryOptions
    client.setQueryData(key, data)
    return opts.refetchInterval!(client.getQueryCache().find({ queryKey: key }) as never)
  }

  it("keeps reading a finished paper's progress while its link is being read", () => {
    hooks.useMarkingProgress("p1")
    const key = hooks.markingKeys.progress("p1")
    expect(intervalOf(key, progress({ status: "complete", done: 3, link: READING }))).toBe(4000)
    expect(intervalOf(key, progress({ status: "complete", done: 3, link: DONE }))).toBe(false)
    expect(intervalOf(key, progress({ status: "complete", done: 3 }))).toBe(false)
  })

  it("keeps reading a batch whose finished paper's link is being read", () => {
    hooks.useBatch("b1")
    const paper = (link: PaperLink | null) => ({ paperId: "p1", status: "complete" as const, link, released: false, notShown: false })
    const batch = (link: PaperLink | null) => ({ batchId: "b1", released: false, releasedAt: null, papers: [paper(link)], namesNeedYou: 0, readyToRelease: 0, classResults: [] })
    const key = hooks.markingKeys.batch("b1")
    expect(intervalOf(key, batch(READING))).toBe(4000)
    expect(intervalOf(key, batch(DONE))).toBe(false)
  })

  it("keeps reading the recent list while a marked upload's link is being read", () => {
    hooks.useRecentUploads()
    const list = (link: PaperLink) => ({ uploads: [{ ...upload("marked"), link }] })
    expect(intervalOf(hooks.markingKeys.recent, list(READING))).toBe(4000)
    expect(intervalOf(hooks.markingKeys.recent, list(DONE))).toBe(false)
  })
})
