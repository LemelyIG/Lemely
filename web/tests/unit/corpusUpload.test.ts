import { createHash } from "node:crypto"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * An exam file goes from the admin's browser straight to Google Cloud Storage.
 * What matters: nothing of the admin's session goes with it, it goes nowhere
 * else, and nothing is finalized for an admin who has stopped, switched or left.
 */

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const MIB = 1024 * 1024
const GCS = "https://storage.googleapis.com/upload/storage/v1/b/bucket/o?uploadType=resumable&upload_id=abc"
const ROOT = "/api/staging/admin/reference/corpus_files/uploads"
const PAPER = { board: "caie", subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 2, paperVariant: 2 } as const
const META = { kind: "question_paper", paper: PAPER } as const

interface Sent {
  url: string
  init: RequestInit
  headers: Headers
  size: number
}
type Answer = (sent: Sent) => Response | Promise<Response>

let host: StubbedHost
let sent: Sent[]
let uploads: typeof import("@/lib/corpusUpload")
let storage: typeof import("@/lib/auth/storage")
let adminEnv: typeof import("@/lib/adminEnv")
let onCreate: Answer
let onPut: Answer
let onFinalize: Answer

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })
const incomplete = (last: number | null) =>
  new Response(null, { status: 308, headers: last === null ? {} : { Range: `bytes=0-${last}` } })
const created = (url = GCS) => json(201, { status: "upload", uploadId: "up-1", uploadUrl: url, expiresAt: "2026-12-02T00:00:00Z" })

const puts = () => sent.filter((s) => s.init.method === "PUT")
const ranges = () => puts().map((s) => s.headers.get("Content-Range"))
const finalizes = () => sent.filter((s) => s.url.endsWith("/finalize"))
const bodyOf = (s: Sent) => JSON.parse(String(s.init.body)) as Record<string, unknown>

const session = (id: string) => ({ accessToken: `${id}-token`, refreshToken: `${id}-refresh`, userId: id, role: "platform_admin" })
const file = (size = 10, name = "0580_s24_qp_22.pdf") => new File([new Uint8Array(size).fill(7)], name)

async function onHost(hostname: string): Promise<void> {
  host = stubHost(hostname)
  sent = []
  onCreate = () => created()
  onPut = () => new Response(null, { status: 200 })
  onFinalize = () => json(201, { id: "draft-1" })
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const body = init.body
    const call = { url, init, headers: new Headers(init.headers), size: body instanceof Blob ? body.size : 0 }
    sent.push(call)
    if (init.signal?.aborted) throw new DOMException("aborted", "AbortError")
    const answering = url.endsWith("/finalize") ? onFinalize : init.method === "PUT" ? onPut : onCreate
    return await answering(call)
  })
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
  uploads = await import("@/lib/corpusUpload")
  if (hostname === "admin.lemelyig.com") {
    storage.setSession(session("alice"), "staging")
    storage.setSession(session("alice"), "production")
  } else {
    storage.setSession(session("alice"))
  }
}

/** Runs the waits between retries at once, and records how long they would have been. */
let waits: number[]
/** A storage request's time limit runs for real unless a test hurries it. */
const PUT_TIMEOUT_MS = 60_000
let timeouts: number[]
let hurryTimeouts: boolean
beforeEach(async () => {
  await onHost("admin.lemelyig.com")
  waits = []
  timeouts = []
  hurryTimeouts = false
  const real = globalThis.setTimeout
  vi.stubGlobal("setTimeout", (fn: () => void, ms = 0) => {
    if (ms === PUT_TIMEOUT_MS) {
      timeouts.push(ms)
      return real(fn, hurryTimeouts ? 0 : ms)
    }
    waits.push(ms)
    return real(fn, 0)
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("uploadCorpusFile", () => {
  it("hashes, creates, sends the bytes and finalizes, in that order", async () => {
    const bytes = file(10)
    const progress: [number, number][] = []
    const draft = await uploads.uploadCorpusFile(bytes, { ...META, sourceUrl: "https://example.org/p.pdf", onProgress: (done, all) => progress.push([done, all]) })

    expect(sent.map((s) => [s.init.method, s.url])).toEqual([
      ["POST", ROOT],
      ["PUT", GCS],
      ["POST", `${ROOT}/up-1/finalize`],
    ])
    expect(bodyOf(sent[0])).toEqual({
      sha256: createHash("sha256").update(new Uint8Array(10).fill(7)).digest("hex"),
      bytes: 10,
      filename: "0580_s24_qp_22.pdf",
      contentType: "application/pdf",
    })
    expect(ranges()).toEqual(["bytes 0-9/10"])
    expect(bodyOf(sent[2])).toEqual({ kind: "question_paper", paper: PAPER, sourceUrl: "https://example.org/p.pdf" })
    expect(draft).toEqual({ id: "draft-1" })
    expect(progress.at(-1)).toEqual([10, 10])
  })

  it("sends nothing when the file is already stored", async () => {
    onCreate = () => json(201, { status: "exists", uploadId: "up-2" })
    await uploads.uploadCorpusFile(file(), META)
    expect(puts()).toEqual([])
    expect(finalizes()[0].url).toBe(`${ROOT}/up-2/finalize`)
  })

  it("says every byte is there when the file is already stored, so a stop during finalize may still save it", async () => {
    onCreate = () => json(201, { status: "exists", uploadId: "up-2" })
    const progress: [number, number][] = []
    await uploads.uploadCorpusFile(file(), { ...META, onProgress: (sent, total) => progress.push([sent, total]) })
    expect(progress).toEqual([[10, 10]])
  })

  it.each([
    ["a.pdf", "application/pdf"],
    ["A.PDF", "application/pdf"],
    ["a.png", "image/png"],
    ["a.jpg", "image/jpeg"],
    ["a.jpeg", "image/jpeg"],
    ["a.mp3", "audio/mpeg"],
    ["a.csv", "text/csv"],
  ])("derives the type of %s from its name, as files out of a ZIP have none", async (name, type) => {
    await uploads.uploadCorpusFile(file(4, name), META)
    expect(bodyOf(sent[0]).contentType).toBe(type)
  })

  it.each([
    ["an unknown type", file(4, "a.exe"), "unsupported_type"],
    // The server takes no ZIP: the panel opens it here and sends its files one by one.
    ["a ZIP", file(4, "0580_s24_sf_31.zip"), "unsupported_type"],
    ["a ZIP renamed to .pdf", new File([new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2])], "a.pdf"), "unsupported_type"],
    ["no extension", file(4, "pdf"), "unsupported_type"],
    ["an empty file", file(0), "empty"],
  ])("refuses %s before any request", async (_why, bad, code) => {
    await expect(uploads.uploadCorpusFile(bad, META)).rejects.toMatchObject({ code })
    expect(sent).toEqual([])
  })

  it("refuses a file over 100 MiB before reading it", async () => {
    const big = file()
    Object.defineProperty(big, "size", { value: 100 * MIB + 1 })
    const read = vi.spyOn(big, "arrayBuffer")
    await expect(uploads.uploadCorpusFile(big, META)).rejects.toMatchObject({ code: "too_large" })
    expect(read).not.toHaveBeenCalled()
    expect(sent).toEqual([])
  })
})

describe("what Google Cloud Storage is sent", () => {
  it("carries no token, cookie or referrer", async () => {
    onPut = vi.fn<Answer>()
      .mockReturnValueOnce(incomplete(8 * MIB - 1))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockReturnValueOnce(incomplete(8 * MIB - 1))
      .mockReturnValue(new Response(null, { status: 200 }))
    await uploads.uploadCorpusFile(file(9 * MIB), META)
    expect(puts()).toHaveLength(4)
    for (const put of puts()) {
      expect([...put.headers.keys()]).toEqual(["content-range"])
      expect(put.init.credentials).toBe("omit")
      expect(put.init.referrerPolicy).toBe("no-referrer")
      expect(JSON.stringify(put.init.headers)).not.toContain("alice")
    }
    // The console's own calls do carry it.
    expect(sent[0].headers.get("Authorization")).toBe("Bearer alice-token")
  })

  it.each([
    "http://storage.googleapis.com/upload/x",
    "https://storage.googleapis.com/bucket/object",
    "https://storage.googleapis.com/upload",
    "https://storage.googleapis.com/uploads/x",
    "https://storage.googleapis.com/upload/../bucket/object",
    "https://storage.googleapis.com/upload/%2e%2e/bucket/object",
    "https://storage.googleapis.com:8443/upload/x",
    "https://storage.googleapis.com.evil.test/upload/x",
    "https://storage.googleapis.com@evil.test/upload/x",
    "https://user:pw@storage.googleapis.com/upload/x",
    "https://user@storage.googleapis.com/upload/x",
    "https://:pw@storage.googleapis.com/upload/x",
    "https://evil.test/https://storage.googleapis.com/upload/x",
    "//storage.googleapis.com/upload/x",
    "/upload/x",
    "/api/staging/admin/reference/corpus_files/uploads/up-1/content",
    "/api/admin/reference/corpus_files/uploads/other/content",
    "data:text/plain,x",
    "",
  ])("is never sent to %s", async (url) => {
    onCreate = () => created(url)
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ code: "bad_upload_url" })
    expect(puts()).toEqual([])
    expect(finalizes()).toEqual([])
  })

  it("stops when the answer came from anywhere else", async () => {
    onPut = () => Object.defineProperty(new Response(null, { status: 200 }), "redirected", { value: true })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ code: "upload_failed" })
    expect(finalizes()).toEqual([])
  })

  it("uses the app's own route, with the token, only for the local store in development", async () => {
    onCreate = () => created("/api/admin/reference/corpus_files/uploads/up-1/content")
    onPut = () => new Response(null, { status: 204 })
    await uploads.uploadCorpusFile(file(), META)
    expect(puts()[0].url).toBe(`${ROOT}/up-1/content`)
    expect(puts()[0].headers.get("Authorization")).toBe("Bearer alice-token")
    expect(puts()[0].headers.get("Content-Type")).toBe("application/pdf")

    expect(finalizes()).toHaveLength(1)

    vi.stubEnv("DEV", false)
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ code: "bad_upload_url" })
    expect(puts()).toHaveLength(1)
    vi.unstubAllEnvs()
  })
})

describe("the local store", () => {
  const LOCAL = "/api/admin/reference/corpus_files/uploads/up-1/content"

  it("goes on to finalize when the bytes are already there", async () => {
    onCreate = () => created(LOCAL)
    onPut = () => json(409, { detail: { code: "upload_exists" } })
    await uploads.uploadCorpusFile(file(), META)
    expect(puts()).toHaveLength(1)
    expect(finalizes()).toHaveLength(1)
  })

  it.each([
    [413, "too_large"],
    [404, "not_found"],
    [409, "edit_in_staging"],
  ])("stops on a %i %s without finalizing", async (status, code) => {
    onCreate = () => created(LOCAL)
    onPut = () => json(status, { detail: { code } })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ status })
    expect(finalizes()).toEqual([])
  })
})

describe("chunks and resuming", () => {
  it("gives up on a request that hangs, and asks what was kept", async () => {
    hurryTimeouts = true
    onPut = vi.fn<Answer>()
      .mockImplementationOnce(({ init }) => new Promise((_resolve, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")))))
      .mockReturnValueOnce(incomplete(4))
      .mockReturnValue(new Response(null, { status: 200 }))
    await uploads.uploadCorpusFile(file(), META)
    expect(ranges()).toEqual(["bytes 0-9/10", "bytes */10", "bytes 5-9/10"])
    expect(timeouts[0]).toBe(PUT_TIMEOUT_MS)
    expect(finalizes()).toHaveLength(1)
  }, 3000)

  it("lets a cancel through while a request hangs", async () => {
    const cancel = new AbortController()
    onPut = ({ init }) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")))
        cancel.abort()
      })
    await expect(uploads.uploadCorpusFile(file(), { ...META, signal: cancel.signal })).rejects.toMatchObject({ name: "AbortError" })
    expect(puts()).toHaveLength(1)
    expect(finalizes()).toEqual([])
  })

  it("sends 8 MiB at a time, continuing from what the server kept", async () => {
    const last = [8 * MIB - 1, 16 * MIB - 1 - 256 * 1024]
    onPut = () => (last.length > 0 ? incomplete(last.shift() ?? null) : new Response(null, { status: 200 }))
    await uploads.uploadCorpusFile(file(17 * MIB), META)
    const size = 17 * MIB
    const second = 16 * MIB - 256 * 1024
    expect(ranges()).toEqual([`bytes 0-${8 * MIB - 1}/${size}`, `bytes ${8 * MIB}-${16 * MIB - 1}/${size}`, `bytes ${second}-${size - 1}/${size}`])
    expect(puts().map((s) => s.size)).toEqual([8 * MIB, 8 * MIB, size - second])
  })

  it("asks what was kept after a dropped connection, and resumes there", async () => {
    onPut = vi.fn<Answer>()
      .mockReturnValueOnce(incomplete(8 * MIB - 1))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockReturnValueOnce(incomplete(10 * MIB - 1))
      .mockReturnValue(new Response(null, { status: 201 }))
    const size = 12 * MIB
    await uploads.uploadCorpusFile(file(size), META)
    expect(ranges()).toEqual([
      `bytes 0-${8 * MIB - 1}/${size}`,
      `bytes ${8 * MIB}-${size - 1}/${size}`,
      `bytes */${size}`,
      `bytes ${10 * MIB}-${size - 1}/${size}`,
    ])
    expect(puts()[2].size).toBe(0)
    expect(waits.length).toBeGreaterThan(0)
  })

  it("takes a finished session as finished when the last answer was lost", async () => {
    onPut = vi.fn<Answer>().mockRejectedValueOnce(new TypeError("lost")).mockReturnValue(new Response(null, { status: 200 }))
    await uploads.uploadCorpusFile(file(), META)
    expect(ranges()).toEqual(["bytes 0-9/10", "bytes */10"])
    expect(finalizes()).toHaveLength(1)
  })

  it.each([
    ["no Range", null],
    ["a Range past the end", "bytes=0-999999999"],
    ["a Range that does not start at 0", "bytes=5-10"],
    ["nonsense", "pages=1"],
  ])("restarts from byte 0, in one piece, when the answer has %s", async (_what, range) => {
    onPut = vi.fn<Answer>()
      .mockReturnValueOnce(new Response(null, { status: 308, headers: range === null ? {} : { Range: range } }))
      .mockReturnValue(new Response(null, { status: 200 }))
    const size = 9 * MIB
    await uploads.uploadCorpusFile(file(size), META)
    // Chunks would ask the same unreadable question for ever.
    expect(ranges()).toEqual([`bytes 0-${8 * MIB - 1}/${size}`, `bytes 0-${size - 1}/${size}`])
  })

  it.each([400, 403, 404, 410, 412])("gives up on a %i without finalizing", async (status) => {
    onPut = () => new Response(null, { status })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ code: "upload_failed" })
    expect(puts()).toHaveLength(1)
    expect(finalizes()).toEqual([])
  })

  it.each([
    ["server errors", () => new Response(null, { status: 503 })],
    ["dropped connections", () => Promise.reject(new TypeError("down"))],
    ["answers that keep nothing", () => incomplete(null)],
    ["a server that never moves on", () => incomplete(3)],
  ] satisfies [string, Answer][])("stops after a few %s", async (_what, answer) => {
    onPut = answer
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ code: "upload_failed" })
    expect(puts().length).toBeLessThan(20)
    expect(finalizes()).toEqual([])
  })
})

describe("finalize", () => {
  it.each([
    ["a lost answer", () => Promise.reject(new TypeError("Failed to fetch"))],
    ["a proxy timeout", () => new Response("<html>", { status: 524 })],
    ["an unavailable store", () => json(503, { detail: "try again" })],
    ["another finalize running", () => json(409, { code: "busy_retry" })],
    ["another finalize running, under detail", () => json(409, { detail: { code: "busy_retry" } })],
    ["a busy store", () => json(503, { detail: { code: "busy_retry" } })],
  ] satisfies [string, Answer][])("is retried on the same upload after %s", async (_what, answer) => {
    onFinalize = vi.fn<Answer>().mockImplementationOnce(answer).mockImplementation(() => json(201, { id: "draft-1" }))
    await uploads.uploadCorpusFile(file(), META)
    expect(finalizes().map((s) => s.url)).toEqual([`${ROOT}/up-1/finalize`, `${ROOT}/up-1/finalize`])
    expect(finalizes()[0].init.body).toBe(finalizes()[1].init.body)
    expect(puts()).toHaveLength(1)
  })

  it("sends a file with no paper and no source as null", async () => {
    await uploads.uploadCorpusFile(file(), { kind: "other", paper: null, sourceUrl: null })
    expect(bodyOf(finalizes()[0])).toEqual({ kind: "other", paper: null, sourceUrl: null })
  })

  it("keeps trying for longer than the server may take, then gives up", async () => {
    onFinalize = () => json(409, { code: "busy_retry" })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ status: 409 })
    expect(waits.reduce((a, b) => a + b, 0)).toBeGreaterThan(110_000)
  })

  it.each([
    [422, { detail: { code: "invalid", reason: "type_mismatch" } }],
    [409, { detail: { code: "upload_incomplete" } }],
    [409, { detail: { code: "object_conflict" } }],
    [409, { detail: { code: "draft_exists" } }],
    [409, { detail: { code: "edit_in_staging" } }],
    [404, { detail: { code: "not_found" } }],
    [422, { detail: { code: "invalid", reason: "zip_not_accepted" } }],
  ])("does not retry a %i %j", async (status, body) => {
    onFinalize = () => json(status, body)
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ status })
    expect(finalizes()).toHaveLength(1)
  })
})

describe("stopping before finalize", () => {
  const stops: [string, (cancel: AbortController) => void][] = [
    ["the admin cancels", (cancel) => cancel.abort()],
    ["the admin switches environment", () => adminEnv.setAdminEnv("production")],
    [
      "the admin switches and comes back",
      () => {
        adminEnv.setAdminEnv("production")
        adminEnv.setAdminEnv("staging")
      },
    ],
    ["the admin signs out", () => void storage.endSession(undefined, "staging")],
    [
      "the same admin signs out and in",
      () => {
        void storage.endSession(undefined, "staging")
        storage.setSession(session("alice"), "staging")
      },
    ],
    ["another admin signs in over the top", () => storage.setSession(session("bob"), "staging")],
    [
      "another tab replaces the sign-in",
      () => {
        host.local.set("lemely.session.staging.ended", "marker")
        host.local.set("lemely.session.staging", JSON.stringify(session("bob")))
      },
    ],
  ]

  describe.each(stops)("when %s", (_why, stop) => {
    it("while hashing: nothing is sent", async () => {
      const cancel = new AbortController()
      const bytes = file()
      const read = bytes.arrayBuffer.bind(bytes)
      bytes.arrayBuffer = async () => {
        const data = await read()
        stop(cancel)
        return data
      }
      await expect(uploads.uploadCorpusFile(bytes, { ...META, signal: cancel.signal })).rejects.toMatchObject({ name: "AbortError" })
      expect(sent).toEqual([])
    })

    it("while creating: no bytes and no finalize", async () => {
      const cancel = new AbortController()
      onCreate = () => {
        stop(cancel)
        return created()
      }
      await expect(uploads.uploadCorpusFile(file(), { ...META, signal: cancel.signal })).rejects.toMatchObject({ name: "AbortError" })
      expect(puts()).toEqual([])
      expect(finalizes()).toEqual([])
    })

    it("while the last bytes go out: no finalize", async () => {
      const cancel = new AbortController()
      onPut = () => {
        stop(cancel)
        return new Response(null, { status: 200 })
      }
      await expect(uploads.uploadCorpusFile(file(), { ...META, signal: cancel.signal })).rejects.toMatchObject({ name: "AbortError" })
      expect(finalizes()).toEqual([])
    })

    it("after the last byte arrived, before finalize: no finalize", async () => {
      const cancel = new AbortController()
      const onProgress = (sentBytes: number, total: number) => {
        if (sentBytes === total) stop(cancel)
      }
      await expect(uploads.uploadCorpusFile(file(), { ...META, signal: cancel.signal, onProgress })).rejects.toMatchObject({ name: "AbortError" })
      expect(puts()).toHaveLength(1)
      expect(finalizes()).toEqual([])
    })

    it("between finalize tries: no second try", async () => {
      const cancel = new AbortController()
      onFinalize = () => {
        stop(cancel)
        return json(409, { code: "busy_retry" })
      }
      await expect(uploads.uploadCorpusFile(file(), { ...META, signal: cancel.signal })).rejects.toMatchObject({ name: "AbortError" })
      expect(finalizes()).toHaveLength(1)
    })

    it("while it waits its turn: nothing is sent", async () => {
      const cancel = new AbortController()
      let release = () => {}
      const held = new Promise<void>((resolve) => (release = resolve))
      onPut = () => held.then(() => new Response(null, { status: 200 }))
      const running = [uploads.uploadCorpusFile(file(), META), uploads.uploadCorpusFile(file(), META)]
      const waiting = uploads.uploadCorpusFile(file(3, "waiting.pdf"), { ...META, signal: cancel.signal })
      const settled = Promise.allSettled([...running, waiting])
      await vi.waitFor(() => expect(puts()).toHaveLength(2))
      stop(cancel)
      release()
      expect((await settled)[2]).toMatchObject({ status: "rejected", reason: { name: "AbortError" } })
      expect(sent.filter((s) => String(s.init.body).includes("waiting.pdf"))).toEqual([])
    })
  })

  it("aborts the request that is out, instead of letting it finish", async () => {
    let signal: AbortSignal | null | undefined
    onPut = ({ init }) =>
      new Promise((_resolve, reject) => {
        signal = init.signal
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")))
        adminEnv.setAdminEnv("production")
      })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ name: "AbortError" })
    expect(signal?.aborted).toBe(true)
    expect(puts()).toHaveLength(1)
  })

  it("carries on through a token refresh, which is the same sign-in", async () => {
    onPut = () => {
      storage.setSession({ ...session("alice"), accessToken: "alice-token-2" }, "staging")
      return new Response(null, { status: 200 })
    }
    await uploads.uploadCorpusFile(file(), META)
    expect(finalizes()[0].headers.get("Authorization")).toBe("Bearer alice-token-2")
  })

  it("stops on a sign-out off the admin host too", async () => {
    await onHost("localhost")
    onPut = () => {
      void storage.endSession()
      storage.setSession(session("alice"))
      return new Response(null, { status: 200 })
    }
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ name: "AbortError" })
    expect(sent[0].url).toBe("/api/admin/reference/corpus_files/uploads")
    expect(finalizes()).toEqual([])
  })
})

describe("two at a time", () => {
  it("starts a third only when one ends, and one that fails frees its place", async () => {
    // By file size: the two running uploads hash in no fixed order.
    const open = new Map<number, (response: Response) => void>()
    onPut = ({ size }) => new Promise((resolve) => open.set(size, resolve))
    const all = [1, 2, 3, 4].map((size) => uploads.uploadCorpusFile(file(size, `f${size}.pdf`), META))
    const settled = Promise.allSettled(all)
    await vi.waitFor(() => expect([...open.keys()].sort()).toEqual([1, 2]))
    expect(sent.filter((s) => s.url === ROOT)).toHaveLength(2)

    open.get(1)?.(new Response(null, { status: 403 }))
    await vi.waitFor(() => expect(open.has(3)).toBe(true))
    expect(open.has(4)).toBe(false)
    open.get(2)?.(new Response(null, { status: 200 }))
    await vi.waitFor(() => expect(open.has(4)).toBe(true))
    open.get(3)?.(new Response(null, { status: 200 }))
    open.get(4)?.(new Response(null, { status: 200 }))
    expect((await settled).map((r) => r.status)).toEqual(["rejected", "fulfilled", "fulfilled", "fulfilled"])
  })

  it("reads one file into memory at a time to fingerprint it", async () => {
    let releaseFirst = () => {}
    const read: string[] = []
    const first = file(1, "f1.pdf")
    const second = file(2, "f2.pdf")
    const readFirst = first.arrayBuffer.bind(first)
    first.arrayBuffer = () => {
      read.push("f1")
      return new Promise((resolve) => (releaseFirst = () => void readFirst().then(resolve)))
    }
    const readSecond = second.arrayBuffer.bind(second)
    second.arrayBuffer = () => {
      read.push("f2")
      return readSecond()
    }
    const both = Promise.all([uploads.uploadCorpusFile(first, META), uploads.uploadCorpusFile(second, META)])
    await vi.waitFor(() => expect(read).toEqual(["f1"]))
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(read).toEqual(["f1"])
    releaseFirst()
    await both
    expect(read).toEqual(["f1", "f2"])
  })

  it("gives a cancelled waiting upload's place to the next one", async () => {
    const open: ((response: Response) => void)[] = []
    onPut = () => new Promise((resolve) => open.push(resolve))
    const cancel = new AbortController()
    const all = [
      uploads.uploadCorpusFile(file(1, "f1.pdf"), META),
      uploads.uploadCorpusFile(file(2, "f2.pdf"), META),
      uploads.uploadCorpusFile(file(3, "f3.pdf"), { ...META, signal: cancel.signal }),
      uploads.uploadCorpusFile(file(4, "f4.pdf"), META),
    ]
    const settled = Promise.allSettled(all)
    await vi.waitFor(() => expect(open).toHaveLength(2))
    cancel.abort()
    open[0](new Response(null, { status: 200 }))
    // The fourth starts while the second is still out.
    await vi.waitFor(() => expect(open).toHaveLength(3))
    expect(puts()[2].size).toBe(4)
    open[1](new Response(null, { status: 200 }))
    open[2](new Response(null, { status: 200 }))
    expect((await settled).map((r) => r.status)).toEqual(["fulfilled", "fulfilled", "rejected", "fulfilled"])
  })

  it("runs for the environment it was asked in, not the one in force later", async () => {
    const gate: ((response: Response) => void)[] = []
    onPut = () => new Promise((resolve) => gate.push(resolve))
    const running = Promise.allSettled([1, 2, 3].map((n) => uploads.uploadCorpusFile(file(n), META)))
    await vi.waitFor(() => expect(gate).toHaveLength(2))
    adminEnv.setAdminEnv("production")
    for (const open of gate) open(new Response(null, { status: 200 }))
    await running
    expect(sent.every((s) => s.url.startsWith("/api/staging/") || s.url === GCS)).toBe(true)
  })
})

describe("the content types the client declares", () => {
  it("names only what the server takes, and never a ZIP", () => {
    expect(uploads.corpusContentType("9001_s24_qp_12.PDF")).toBe("application/pdf")
    expect(uploads.corpusContentType("scan.jpg")).toBe("image/jpeg")
    expect(uploads.corpusContentType("listening.mp3")).toBe("audio/mpeg")
    expect(uploads.corpusContentType("thresholds.csv")).toBe("text/csv")
    expect(uploads.corpusContentType("figure.png")).toBe("image/png")
    expect(uploads.corpusContentType("papers.zip")).toBeNull()
    expect(uploads.corpusContentType("notes.txt")).toBeNull()
  })
})

describe("a server that takes no ZIP", () => {
  it("stops at create when it says so, sending no bytes and no finalize", async () => {
    onCreate = () => json(422, { detail: { code: "invalid", reason: "zip_not_accepted" } })
    await expect(uploads.uploadCorpusFile(file(), META)).rejects.toMatchObject({ status: 422 })
    expect(sent.filter((s) => s.url.endsWith("/uploads"))).toHaveLength(1)
    expect(puts()).toEqual([])
    expect(finalizes()).toEqual([])
  })

  it("never declares a ZIP to create", async () => {
    for (const name of ["9001_s24_qp_12.pdf", "a.png", "a.jpg", "a.mp3", "a.csv"]) await uploads.uploadCorpusFile(file(4, name), META)
    const declared = sent.filter((s) => s.url.endsWith("/uploads")).map((s) => bodyOf(s).contentType)
    expect(declared).toHaveLength(5)
    expect(declared).not.toContain("application/zip")
  })
})
