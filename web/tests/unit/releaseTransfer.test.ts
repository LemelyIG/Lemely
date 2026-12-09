import { createHash } from "node:crypto"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Plan Task 10: the browser carries a staging bundle to production. Bytes are
 * checked before they are sent, a resume sends only what production lacks,
 * every request names its environment, and only the two ids are kept.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"

let host: StubbedHost
let storage: typeof import("@/lib/auth/storage")
let adminEnv: typeof import("@/lib/adminEnv")
let transferMod: typeof import("@/lib/releaseTransfer")

const RELEASE = "/admin/reference/release"
const sha = (text: string) => createHash("sha256").update(text).digest("hex")
const chunkBody = (dataset: string, seq: number) => JSON.stringify({ dataset, seq, rows: [{ n: seq }] })

const CHUNKS = [
  { dataset: "grade_boundaries", seq: 0 },
  { dataset: "grade_boundaries", seq: 1 },
  { dataset: "mark_schemes", seq: 0 },
  { dataset: "corpus_files", seq: 0 },
].map((c) => ({ ...c, sha256: sha(chunkBody(c.dataset, c.seq)) }))

const manifest = {
  format: 1,
  environment: "staging",
  bundleId: "b-1",
  createdAt: "2026-12-03T10:00:00Z",
  schemaRevision: "r9",
  referenceVersion: 41,
  datasets: {},
}

interface Call {
  env: Env
  method: string
  path: string
  headers: Record<string, string>
  body: string
  signal?: AbortSignal | null
}
let calls: Call[]
let inFlightPuts = 0
let maxInFlightPuts = 0
let corrupt: string | null
let missing = CHUNKS
let files: { sha256: string; bytes: number; status: string; error: null }[]
/** Overrides for a path; return undefined to fall through to the default. */
let override: (call: Call) => Response | Promise<Response> | undefined
const blobs = new Map<string, Blob>()

const transfer = (extra: object = {}) => ({
  id: "t-1",
  status: "receiving",
  missingChunks: missing,
  files,
  changesetId: null,
  releaseNo: null,
  expiresAt: "2026-12-04T10:00:00Z",
  ...extra,
})
const json = (status: number, body: unknown) => new Response(status === 204 ? null : JSON.stringify(body), { status })
const tick = () => new Promise<void>((resolve) => queueMicrotask(resolve))

function route(call: Call): Response | Promise<Response> {
  const own = override(call)
  if (own) return own
  const { env, method, path } = call
  if (env === "staging" && method === "POST" && path === `${RELEASE}/bundles`) return json(201, { manifest, manifestSha256: "m", expiresAt: "x" })
  const chunk = path.match(/\/bundles\/b-1\/chunks\/(\w+)\/(\d+)$/)
  if (env === "staging" && chunk) {
    // A chunk is in flight from its staging read until production answers its PUT.
    inFlightPuts++
    maxInFlightPuts = Math.max(maxInFlightPuts, inFlightPuts)
    const body = chunkBody(chunk[1], Number(chunk[2]))
    return new Response(`${chunk[1]}/${chunk[2]}` === corrupt ? `${body} ` : body)
  }
  if (env === "staging" && path.endsWith("/bundles/b-1/links")) return json(200, { url: `https://r2.example/${calls.length}`, expiresInSeconds: 900 })
  if (env === "production" && method === "POST" && path === `${RELEASE}/transfers`) return json(201, transfer())
  if (env === "production" && method === "GET" && path === `${RELEASE}/transfers/t-1`) return json(200, transfer())
  if (env === "production" && method === "PUT" && path.includes("/transfers/t-1/chunks/")) {
    const done = path.split("/chunks/")[1]
    missing = missing.filter((c) => `${c.dataset}/${c.seq}` !== done)
    return tick()
      .then(tick)
      .then(() => {
        inFlightPuts--
        return json(204, null)
      })
  }
  if (env === "production" && method === "POST" && path === `${RELEASE}/transfers/t-1/files`) {
    const { sha256 } = JSON.parse(call.body)
    if (!files.some((f) => f.sha256 === sha256)) return json(404, { detail: { code: "not_found" } })
    files = files.map((f) => (f.sha256 === sha256 ? { ...f, status: "staged" } : f))
    return json(200, { status: "staged" })
  }
  return json(404, { detail: { code: "not_found" } })
}

let serial = 0
function token(): string {
  const payload = { exp: Math.floor(Date.now() / 1000) + 3600, n: serial++ }
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`
}
const signIn = (env: Env) =>
  storage.setSession({ accessToken: token(), refreshToken: `r-${serial++}`, userId: "ada", role: "platform_admin" }, env)

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date", "performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] })
  host = stubHost("admin.lemelyig.com")
  calls = []
  inFlightPuts = 0
  maxInFlightPuts = 0
  corrupt = null
  missing = CHUNKS
  files = [
    { sha256: "f1", bytes: 10, status: "needed", error: null },
    { sha256: "f2", bytes: 20, status: "promoted", error: null },
    { sha256: "f3", bytes: 30, status: "needed", error: null },
    { sha256: "f4", bytes: 40, status: "staged", error: null },
  ]
  override = () => undefined
  blobs.clear()
  vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
    const url = `blob:test/${blobs.size}`
    blobs.set(url, blob as Blob)
    return url
  })
  vi.spyOn(URL, "revokeObjectURL").mockImplementation((url) => void blobs.delete(url))
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    // Like the deployed CSP (connect-src lists no blob:): fetching a blob URL back is refused.
    if (url.startsWith("blob:")) throw new TypeError("Failed to fetch: refused by connect-src")
    const [, env, path] = url.match(/^\/api\/(staging|production)(.*)$/) ?? []
    const call = { env: env as Env, method: init.method ?? "GET", path, headers: { ...(init.headers as Record<string, string>) }, body: typeof init.body === "string" ? init.body : "", signal: init.signal }
    calls.push(call)
    return route(call)
  })
  storage = await import("@/lib/auth/storage")
  adminEnv = await import("@/lib/adminEnv")
  transferMod = await import("@/lib/releaseTransfer")
  signIn("staging")
  signIn("production")
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const run = (extra: Partial<Parameters<typeof transferMod.runTransfer>[0]> = {}) =>
  transferMod.runTransfer({ datasets: ["grade_boundaries", "mark_schemes", "corpus_files"], signal: new AbortController().signal, onProgress: () => {}, ...extra })
/** Settles `promise` while letting backoff timers fire and Web Crypto (off the timer queue) finish. */
async function drive<T>(signal: AbortSignal, promise: Promise<T>): Promise<T> {
  let settled = false
  const watched = promise.finally(() => (settled = true))
  watched.catch(() => {})
  while (!settled) {
    signal.throwIfAborted()
    await vi.advanceTimersByTimeAsync(250)
    await new Promise((resolve) => setImmediate(resolve))
  }
  return watched
}
const puts = () => calls.filter((c) => c.method === "PUT")

describe("runTransfer", () => {
  it("freezes a bundle, sends every chunk with its hash, copies missing files one link each, and keeps only the two ids", async () => {
    const localBefore = new Map(host.local)
    const seen: string[] = []
    const result = await run({ onProgress: (p) => seen.push(p.phase) })

    expect(result.id).toBe("t-1")
    expect(calls[0]).toMatchObject({ env: "staging", method: "POST", path: `${RELEASE}/bundles` })
    expect(calls[1]).toMatchObject({ env: "production", method: "POST", path: `${RELEASE}/transfers` })
    expect(puts().map((c) => [c.path.split("/chunks/")[1], c.headers["X-Chunk-Sha256"]]).sort()).toEqual(
      CHUNKS.map((c) => [`${c.dataset}/${c.seq}`, c.sha256]).sort(),
    )
    expect(maxInFlightPuts).toBe(2)
    const links = calls.filter((c) => c.path.endsWith("/links"))
    const staged = calls.filter((c) => c.path.endsWith("/files"))
    expect(links).toHaveLength(2)
    expect(staged.map((c) => JSON.parse(c.body).sha256).sort()).toEqual(["f1", "f3"])
    expect(seen.at(-1)).toBe("done")
    // Storage: the two ids in sessionStorage; localStorage holds only the sign-ins it held.
    expect([...host.session.keys()]).toEqual(["lemely.admin.release"])
    expect(JSON.parse(host.session.get("lemely.admin.release")!)).toEqual({ bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries", "mark_schemes", "corpus_files"] })
    expect(host.local).toEqual(localBefore)
  })

  it("reads back the datasets saved with the ids, and only known ones", async () => {
    host.session.set("lemely.admin.release", JSON.stringify({ bundleId: "b-1", transferId: "t-1", datasets: ["mark_schemes", "nope", 3] }))
    expect(transferMod.savedTransfer()).toEqual({ bundleId: "b-1", transferId: "t-1", datasets: ["mark_schemes"] })
    // Saved before datasets were kept: still resumable, nothing ticked.
    host.session.set("lemely.admin.release", JSON.stringify({ bundleId: "b-1", transferId: "t-1" }))
    expect(transferMod.savedTransfer()).toEqual({ bundleId: "b-1", transferId: "t-1", datasets: [] })
  })

  it("keeps the datasets of a resumed transfer", async () => {
    missing = CHUNKS.slice(2)
    await run({ resume: { bundleId: "b-1", transferId: "t-1", datasets: ["mark_schemes"] } })
    expect(JSON.parse(host.session.get("lemely.admin.release") ?? "{}")).toEqual({ bundleId: "b-1", transferId: "t-1", datasets: ["mark_schemes"] })
  })

  it("never sends more than two chunks at a time", async () => {
    missing = [...CHUNKS, ...CHUNKS.map((c) => ({ ...c, dataset: "exam_dates", sha256: sha(chunkBody("exam_dates", c.seq)) }))]
    await run()
    expect(maxInFlightPuts).toBe(2)
  })

  it("does not send a chunk whose bytes do not match the manifest", async () => {
    corrupt = "mark_schemes/0"
    await expect(run()).rejects.toBeInstanceOf(transferMod.ChunkCorruptError)
    expect(puts().map((c) => c.path)).not.toContain(`${RELEASE}/transfers/t-1/chunks/mark_schemes/0`)
  })

  it("resumes from what production still lacks", async () => {
    missing = CHUNKS.slice(2)
    await run({ resume: { bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries"] } })
    expect(calls.some((c) => c.method === "POST" && (c.path.endsWith("/bundles") || c.path.endsWith("/transfers")))).toBe(false)
    expect(puts().map((c) => c.path.split("/chunks/")[1]).sort()).toEqual(["corpus_files/0", "mark_schemes/0"])
  })

  it("stops before the next request once aborted", async () => {
    const abort = new AbortController()
    let release: () => void = () => {}
    override = (call) => {
      if (call.method !== "PUT") return undefined
      abort.abort(new DOMException("Aborted", "AbortError"))
      return new Promise((resolve) => (release = () => resolve(json(204, null))))
    }
    const running = run({ signal: abort.signal })
    await vi.waitFor(() => expect(puts().length).toBeGreaterThan(0))
    const sent = calls.length
    release()
    await expect(running).rejects.toMatchObject({ name: "AbortError" })
    await vi.advanceTimersByTimeAsync(10_000)
    expect(calls.length).toBe(sent)
  })

  it("keeps each request's environment when the tab switches mid-transfer", async () => {
    let flips = 0
    override = (call) => {
      adminEnv.setAdminEnv(flips++ % 2 === 0 ? "staging" : "production")
      void call
      return undefined
    }
    await run()
    for (const call of calls) {
      const staging = call.path.includes("/bundles")
      expect(call.env).toBe(staging ? "staging" : "production")
    }
  })

  it("replaces a link production found expired, once", async () => {
    let refusals = 0
    override = (call) => (call.path.endsWith("/files") && refusals++ === 0 ? json(422, { detail: { code: "link_refused" } }) : undefined)
    await run()
    expect(calls.filter((c) => c.path.endsWith("/links"))).toHaveLength(3)

    calls = []
    files = [{ sha256: "f9", bytes: 1, status: "missing", error: null }]
    missing = []
    override = (call) => (call.path.endsWith("/files") ? json(422, { detail: { code: "link_refused" } }) : undefined)
    await expect(run({ resume: { bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries"] } })).rejects.toMatchObject({ status: 422 })
    expect(calls.filter((c) => c.path.endsWith("/links"))).toHaveLength(2)
  })

  it("retries 503 and network errors three times with backoff, then gives up", async ({ signal }) => {
    let failures = 0
    override = (call) => {
      if (call.method !== "PUT" || !call.path.endsWith("grade_boundaries/0")) return undefined
      if (failures++ < 2) return failures === 1 ? json(503, { detail: { code: "copy_failed" } }) : Promise.reject(new TypeError("network"))
      return undefined
    }
    await drive(signal, run())
    expect(puts().filter((c) => c.path.endsWith("grade_boundaries/0"))).toHaveLength(3)

    calls = []
    missing = CHUNKS.slice(0, 1)
    override = (call) => (call.method === "PUT" ? json(503, { detail: { code: "copy_failed" } }) : undefined)
    const started = performance.now()
    await expect(drive(signal, run({ resume: { bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries"] } }))).rejects.toMatchObject({ status: 503 })
    // 0.5 + 1 + 2 s of backoff between the four attempts.
    expect(performance.now() - started).toBeGreaterThanOrEqual(3_500)
    expect(puts()).toHaveLength(4)
  })

  it("does not retry creating a transfer production answered", async ({ signal }) => {
    override = (call) => (call.method === "POST" && call.path.endsWith("/transfers") ? json(503, { detail: { code: "copy_failed" } }) : undefined)
    await expect(drive(signal, run())).rejects.toMatchObject({ status: 503 })
    expect(calls.filter((c) => c.method === "POST" && c.path.endsWith("/transfers"))).toHaveLength(1)
    expect(host.session.has("lemely.admin.release")).toBe(false)
  })

  it("recovers a lost transfer answer by sending the same manifest once more", async ({ signal }) => {
    const posts = () => calls.filter((c) => c.method === "POST" && c.path === `${RELEASE}/transfers`)
    const bodies: string[] = []
    let lost = 1
    override = (call) => {
      if (call.method !== "POST" || call.path !== `${RELEASE}/transfers`) return undefined
      bodies.push(call.body)
      return lost-- > 0 ? Promise.reject(new TypeError("Failed to fetch")) : undefined
    }
    const done = await drive(signal, run())
    expect(done.id).toBe("t-1")
    expect(posts()).toHaveLength(2)
    expect(bodies[0]).toBe(bodies[1])
    expect(JSON.parse(host.session.get("lemely.admin.release") ?? "{}")).toEqual({ bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries", "mark_schemes", "corpus_files"] })

    calls = []
    lost = 2
    await expect(drive(signal, run())).rejects.toMatchObject({ status: 0 })
    expect(posts()).toHaveLength(2)
  })

  it("copies only files production still needs: staged, present and promoted are done", async ({ signal }) => {
    await drive(signal, run())
    expect(calls.filter((c) => c.path.endsWith("/links")).map((c) => c.body)).toEqual([
      JSON.stringify({ sha256: "f1" }),
      JSON.stringify({ sha256: "f3" }),
    ])
  })

  it("stops when production still lacks chunks after they were all sent", async ({ signal }) => {
    let reads = 0
    override = (call) =>
      call.method === "GET" && call.path === `${RELEASE}/transfers/t-1` && reads++ > 0 ? json(200, transfer({ missingChunks: [CHUNKS[0]] })) : undefined
    await expect(drive(signal, run({ resume: { bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries"] } }))).rejects.toMatchObject({
      status: 409,
      detail: { code: "transfer_incomplete" },
    })
    expect(calls.filter((c) => c.path.endsWith("/files") || c.path.endsWith("/links"))).toEqual([])
  })

  it("resends when the database was busy, by code, whichever status each side uses", async ({ signal }) => {
    let busy = 2
    override = (call) => {
      // Staging answers busy with 409, production with 503: both mean try again.
      if (call.method === "POST" && call.path === `${RELEASE}/bundles` && busy > 0) return json(busy-- === 2 ? 409 : 503, { detail: { code: "busy_retry" } })
      return undefined
    }
    await drive(signal, run())
    expect(calls.filter((c) => c.path === `${RELEASE}/bundles`)).toHaveLength(3)
  })

  it("does not retry a refusal", async () => {
    override = (call) => (call.method === "PUT" ? json(409, { detail: { code: "transfer_closed" } }) : undefined)
    await expect(run()).rejects.toMatchObject({ status: 409 })
    expect(puts().length).toBeLessThanOrEqual(2)
  })
})

describe("commitRelease", () => {
  const body = { previewSha256: "p-1", accept: { driftSha256: null, removalsSha256: null } }
  const changeset = { id: "cs-9", releaseNo: "R-0004", status: "live" }
  const commits = () => calls.filter((c) => c.path === `${RELEASE}/transfers/t-1/commit`)
  let answers: Response[]

  beforeEach(async () => {
    answers = []
    override = (call) => {
      if (call.path === "/auth/reauth") return json(200, { elevatedToken: "elev-1", expiresInSeconds: 600 })
      if (call.path === `${RELEASE}/transfers/t-1/commit`) return answers.shift() ?? json(202, { status: "promoting", remaining: 3 })
      return undefined
    }
    const elevation = await import("@/lib/elevation")
    await elevation.reauth("production", "pw")
    calls = []
  })

  it("calls commit again while production is promoting, and is done only with a changeset", async ({ signal }) => {
    answers = [json(202, { status: "promoting", remaining: 4 }), json(202, { status: "promoting", remaining: 1 }), json(201, changeset)]
    adminEnv.setAdminEnv("staging")
    const result = await drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))
    expect(result).toEqual(changeset)
    expect(commits()).toHaveLength(3)
    for (const call of commits()) {
      expect(call.env).toBe("production")
      expect(call.headers["X-Lemely-Elevated"]).toBe("elev-1")
      expect(JSON.parse(call.body)).toEqual(body)
    }
  })

  it("gives up after a bounded number of calls with an answer that counts as lost, never as done", async ({ signal }) => {
    const machine = await import("@/portals/admin/confirm/confirmMachine")
    const err = await drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal })).catch((e: unknown) => e)
    expect(commits()).toHaveLength(transferMod.PROMOTE_CALLS)
    expect(machine.classifyFailure(err)).toBe("lost")
  })

  it("stops calling once aborted", async ({ signal }) => {
    const controller = new AbortController()
    const pending = transferMod.commitRelease("t-1", body, { signal: controller.signal })
    pending.catch(() => {})
    await vi.advanceTimersByTimeAsync(0)
    controller.abort(new Error("left"))
    await expect(drive(signal, pending)).rejects.toThrow("left")
    expect(commits()).toHaveLength(1)
  })

  it("treats an answer that is neither a changeset nor promoting as lost", async ({ signal }) => {
    const machine = await import("@/portals/admin/confirm/confirmMachine")
    answers = [json(200, { ok: true }), json(200, { id: 7 })]
    const first = drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))
    await expect(first).rejects.toThrow()
    expect(machine.classifyFailure(await first.catch((e: unknown) => e))).toBe("lost")
    const second = drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))
    await expect(second).rejects.toThrow()
    expect(commits()).toHaveLength(2)
  })

  it("resends the same body when production was busy, and lands once", async ({ signal }) => {
    answers = [json(503, { detail: { code: "busy_retry" } }), json(202, { status: "promoting", remaining: 1 }), json(201, changeset)]
    expect(await drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))).toEqual(changeset)
    expect(commits().map((c) => JSON.parse(c.body))).toEqual([body, body, body])
  })

  it("does not resend a refusal that is not busy", async ({ signal }) => {
    answers = [json(409, { detail: { code: "preview_stale" } })]
    await expect(drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))).rejects.toMatchObject({ status: 409 })
    expect(commits()).toHaveLength(1)
  })

  it("gives up within its time bound even when production answers slowly, without counting it done", async ({ signal }) => {
    const machine = await import("@/portals/admin/confirm/confirmMachine")
    override = (call) => {
      if (call.path === "/auth/reauth") return json(200, { elevatedToken: "elev-1", expiresInSeconds: 600 })
      if (call.path !== `${RELEASE}/transfers/t-1/commit`) return undefined
      // Each answer takes 45 s, as production's own hold does; an abort ends the wait.
      return new Promise<Response>((resolve, reject) => {
        const timer = setTimeout(() => resolve(json(202, { status: "promoting", remaining: 3 })), 45_000)
        call.signal?.addEventListener("abort", () => {
          clearTimeout(timer)
          reject(call.signal?.reason)
        })
      })
    }
    const started = performance.now()
    const pending = drive(signal, transferMod.commitRelease("t-1", body, { signal: new AbortController().signal }))
    await expect(pending).rejects.toBeInstanceOf(transferMod.PromotionUnfinishedError)
    expect(performance.now() - started).toBeLessThanOrEqual(transferMod.PROMOTE_LIMIT_MS + 250)
    expect(commits().length).toBeLessThan(transferMod.PROMOTE_CALLS)
    expect(machine.classifyFailure(await pending.catch((e: unknown) => e))).toBe("lost")
  })
})

describe("undoRelease", () => {
  const body = { requestId: "r-1", previewSha256: "rp-1", keepBlocked: true }
  const rollbacks = () => calls.filter((c) => c.path === "/admin/reference/changesets/cs-4/rollback")
  let answers: Response[]

  beforeEach(async () => {
    answers = []
    override = (call) => {
      if (call.path === "/auth/reauth") return json(200, { elevatedToken: "elev-1", expiresInSeconds: 600 })
      if (call.path === "/admin/reference/changesets/cs-4/rollback") return answers.shift() ?? json(503, { detail: { code: "busy_retry" } })
      return undefined
    }
    const elevation = await import("@/lib/elevation")
    await elevation.reauth("production", "pw")
    calls = []
  })

  it("resends the same body while production is busy, then lands once", async ({ signal }) => {
    answers = [json(503, { detail: { code: "busy_retry" } }), json(201, { id: "cs-5", kind: "rollback" })]
    expect(await drive(signal, transferMod.undoRelease("cs-4", body, { signal: new AbortController().signal }))).toEqual({ id: "cs-5", kind: "rollback" })
    expect(rollbacks().map((c) => [c.env, c.headers["X-Lemely-Elevated"], JSON.parse(c.body)])).toEqual([
      ["production", "elev-1", body],
      ["production", "elev-1", body],
    ])
  })

  it("gives up on busy after its retries, and does not resend other refusals", async ({ signal }) => {
    await expect(drive(signal, transferMod.undoRelease("cs-4", body, { signal: new AbortController().signal }))).rejects.toMatchObject({ status: 503 })
    expect(rollbacks()).toHaveLength(4)
    calls = []
    answers = [json(409, { detail: { code: "rollback_blocked", rows: [] } })]
    await expect(drive(signal, transferMod.undoRelease("cs-4", body, { signal: new AbortController().signal }))).rejects.toMatchObject({ status: 409 })
    expect(rollbacks()).toHaveLength(1)
  })

  it("sends nothing once the screen has stopped", async ({ signal }) => {
    const stopped = new AbortController()
    stopped.abort(new DOMException("The screen closed", "AbortError"))
    await expect(drive(signal, transferMod.undoRelease("cs-4", body, { signal: stopped.signal }))).rejects.toMatchObject({ name: "AbortError" })
    expect(rollbacks()).toHaveLength(0)
  })
})
