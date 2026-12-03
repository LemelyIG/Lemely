import { ApiError, request } from "@/lib/api"
import { isArchive } from "@/lib/zipEntries"
import { activeEnv, subscribeAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { getSession, sessionGeneration, subscribeToSession } from "@/lib/auth/storage"
import {
  createCorpusUpload,
  finalizeCorpusUpload,
  referenceErrorCode,
  type CorpusDraft,
  type FinalizeUploadBody,
} from "@/lib/adminReference"

/*
 * Uploads one exam file: hash it, ask the server for an upload, send the bytes
 * from this browser straight to Google Cloud Storage, then ask the server to
 * verify and draft it.
 *
 * - The storage requests carry no token, cookie or referrer, and go only to
 *   Google's upload path. The URL itself is the credential: never log it.
 * - The environment and sign-in are fixed when the call is made. A switch, a
 *   sign-out or a cancel stops it; finalize is never sent after any of them.
 */

const MIB = 1024 * 1024
const CHUNK_BYTES = 8 * MIB
/** Same figure as `lemely/reference_admin/limits.py`. */
export const CORPUS_FILE_MAX_BYTES = 100 * MIB
const MAX_RUNNING = 2

/** A storage request that has not answered by then is given up on, and the next try asks what was kept. */
const PUT_TIMEOUT_MS = 60_000
/** A try that moves the upload forward starts the count again. */
const PUT_WAITS_MS = [1000, 2000, 4000, 8000]
/** Past the server's 110 s for one finalize, so a slow one is found finished. */
const FINALIZE_WAITS_MS = [2000, 4000, 8000, 16_000, 30_000, 30_000, 30_000]

// The server checks the content against the type declared here. It takes no ZIP:
// the upload panel opens one in the browser and sends its files one by one.
const CONTENT_TYPES: Record<string, string> = {
  pdf: "application/pdf",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  mp3: "audio/mpeg",
  csv: "text/csv",
}

export type CorpusUploadFailure = "empty" | "too_large" | "unsupported_type" | "bad_upload_url" | "upload_failed"

export class CorpusUploadError extends Error {
  readonly code: CorpusUploadFailure

  constructor(code: CorpusUploadFailure) {
    super(`Upload failed: ${code}`)
    this.name = "CorpusUploadError"
    this.code = code
  }
}

export interface CorpusUploadOptions extends FinalizeUploadBody {
  signal?: AbortSignal
  onProgress?: (sent: number, total: number) => void
}

function stopped(): DOMException {
  return new DOMException("Upload stopped", "AbortError")
}

/** What one upload is bound to, and the signal that ends it. */
interface Binding {
  env: AdminEnv | null
  signal: AbortSignal
  /** Throws once this upload must not go on. */
  check: () => void
  release: () => void
}

function bind(signal: AbortSignal | undefined): Binding {
  const env = activeEnv()
  // Off the admin host the generation is constant, so the account is compared too.
  const mark = () => JSON.stringify([sessionGeneration(env), getSession(env)?.userId ?? null])
  const started = mark()
  const controller = new AbortController()
  const stop = () => controller.abort(stopped())
  const stopIfMoved = () => {
    if (activeEnv() !== env || mark() !== started) stop()
  }
  if (signal?.aborted) stop()
  signal?.addEventListener("abort", stop)
  // Coming back does not undo a switch: the page that owned this upload is gone.
  const offEnv = subscribeAdminEnv(stop)
  const offSession = subscribeToSession(stopIfMoved)
  return {
    env,
    signal: controller.signal,
    check: () => {
      // Another tab writes the session without telling this one first.
      stopIfMoved()
      if (controller.signal.aborted) throw stopped()
    },
    release: () => {
      signal?.removeEventListener("abort", stop)
      offEnv()
      offSession()
    },
  }
}

let running = 0
const queue: (() => void)[] = []

/** Waits for one of the two places, or for the upload to be stopped. */
function takePlace(signal: AbortSignal): Promise<void> {
  if (running < MAX_RUNNING) {
    running += 1
    return Promise.resolve()
  }
  return new Promise((resolve, reject) => {
    const enter = () => {
      signal.removeEventListener("abort", leave)
      resolve()
    }
    const leave = () => {
      queue.splice(queue.indexOf(enter), 1)
      reject(stopped())
    }
    queue.push(enter)
    signal.addEventListener("abort", leave, { once: true })
  })
}

function leavePlace(): void {
  // A waiting upload inherits the place, so the count does not change.
  const next = queue.shift()
  if (next) next()
  else running -= 1
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer)
      reject(stopped())
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort)
      resolve()
    }, ms)
    signal.addEventListener("abort", onAbort, { once: true })
  })
}

/** The type the server is told, from the name alone (a file out of a ZIP has none), or null when it takes no such file. */
export function corpusContentType(name: string): string | null {
  const dot = name.lastIndexOf(".")
  const extension = dot === -1 ? "" : name.slice(dot + 1).toLowerCase()
  return Object.hasOwn(CONTENT_TYPES, extension) ? CONTENT_TYPES[extension] : null
}

/** The fingerprint before this one; each waits its turn, so one file at a time is held whole in memory. */
let hashing: Promise<unknown> = Promise.resolve()

function sha256Of(file: Blob): Promise<string> {
  const run = hashing.then(async () => {
    const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer())
    return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("")
  })
  hashing = run.catch(() => undefined)
  return run
}

/** The URL to send bytes to, or `null`. Parsed first, so it is checked as the browser will read it. */
function gcsUploadUrl(raw: string): string | null {
  if (!URL.canParse(raw)) return null
  const url = new URL(raw)
  const allowed =
    url.origin === "https://storage.googleapis.com" &&
    url.username === "" &&
    url.password === "" &&
    url.pathname.startsWith("/upload/")
  return allowed ? url.href : null
}

/** How many bytes the server has kept, or `null` when its answer does not say. */
function keptBytes(res: Response, total: number): number | null {
  const match = /^bytes=0-(\d+)$/.exec(res.headers.get("Range") ?? "")
  const kept = match ? Number(match[1]) + 1 : null
  return kept !== null && kept <= total ? kept : null
}

async function sendToGcs(url: string, file: File, binding: Binding, onProgress: CorpusUploadOptions["onProgress"]): Promise<void> {
  const total = file.size
  const put = async (range: string, body: Blob | null): Promise<Response> => {
    const request = new AbortController()
    const stop = () => request.abort()
    if (binding.signal.aborted) stop()
    binding.signal.addEventListener("abort", stop, { once: true })
    const timer = setTimeout(stop, PUT_TIMEOUT_MS)
    try {
      const res = await fetch(url, {
        method: "PUT",
        headers: { "Content-Range": range },
        body,
        credentials: "omit",
        referrerPolicy: "no-referrer",
        cache: "no-store",
        signal: request.signal,
      })
      // A 308 with no Location is an answer here, so redirects cannot be turned off.
      if (res.redirected) throw new CorpusUploadError("upload_failed")
      return res
    } finally {
      clearTimeout(timer)
      binding.signal.removeEventListener("abort", stop)
    }
  }

  let offset = 0
  let asking = false
  let whole = false
  let failures = 0
  for (;;) {
    binding.check()
    const end = whole ? total : Math.min(offset + CHUNK_BYTES, total)
    let res: Response | null
    try {
      res = asking
        ? await put(`bytes */${total}`, null)
        : await put(`bytes ${offset}-${end - 1}/${total}`, file.slice(offset, end))
    } catch (err) {
      binding.check()
      if (err instanceof CorpusUploadError) throw err
      res = null
    }
    binding.check()

    if (res !== null && (res.status === 200 || res.status === 201)) {
      onProgress?.(total, total)
      return
    }
    let moved = false
    if (res !== null && res.status === 308) {
      const kept = keptBytes(res, total)
      moved = kept !== null && kept > offset
      // Without a readable answer every chunk would end here again, so the next
      // try sends the whole file. Bytes the server already has are ignored.
      whole = kept === null
      offset = kept ?? 0
      asking = offset === total
      onProgress?.(offset, total)
    } else if (res === null || res.status === 408 || res.status === 429 || res.status >= 500) {
      asking = true
    } else {
      throw new CorpusUploadError("upload_failed")
    }
    if (moved) {
      failures = 0
      continue
    }
    if (failures === PUT_WAITS_MS.length) throw new CorpusUploadError("upload_failed")
    await wait(PUT_WAITS_MS[failures], binding.signal)
    failures += 1
  }
}

async function sendBytes(uploadId: string, uploadUrl: string, contentType: string, file: File, binding: Binding, options: CorpusUploadOptions) {
  const url = gcsUploadUrl(uploadUrl)
  if (url !== null) return sendToGcs(url, file, binding, options.onProgress)
  // The local store has no Google to send to: this route stands in for it, in development only.
  const local = `/admin/reference/corpus_files/uploads/${uploadId}/content`
  if (!import.meta.env.DEV || uploadUrl !== `/api${local}`) throw new CorpusUploadError("bad_upload_url")
  try {
    await request<void>(local, {
      method: "PUT",
      headers: { "Content-Type": contentType },
      body: file,
      env: binding.env ?? undefined,
      signal: binding.signal,
    })
  } catch (err) {
    // The bytes are already stored, from an earlier try; finalize checks them.
    if (referenceErrorCode(err) !== "upload_exists") throw err
  }
  options.onProgress?.(file.size, file.size)
}

/** Whether the same finalize may be sent again: its answer was lost, or it is still running. */
function mayFinishLater(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false
  return err.status === 0 || err.status === 429 || err.status >= 500 || referenceErrorCode(err) === "busy_retry"
}

async function finalize(uploadId: string, body: FinalizeUploadBody, binding: Binding): Promise<CorpusDraft> {
  for (let tries = 0; ; tries++) {
    binding.check()
    try {
      return await finalizeCorpusUpload(uploadId, body, { env: binding.env ?? undefined, signal: binding.signal })
    } catch (err) {
      binding.check()
      if (tries === FINALIZE_WAITS_MS.length || !mayFinishLater(err)) throw err
      await wait(FINALIZE_WAITS_MS[tries], binding.signal)
    }
  }
}

async function run(file: File, contentType: string, binding: Binding, options: CorpusUploadOptions): Promise<CorpusDraft> {
  binding.check()
  const sha256 = await sha256Of(file)
  binding.check()
  const call = { env: binding.env ?? undefined, signal: binding.signal }
  const upload = await createCorpusUpload({ sha256, bytes: file.size, filename: file.name, contentType }, call)
  binding.check()
  if (upload.status === "upload") {
    await sendBytes(upload.uploadId, upload.uploadUrl, contentType, file, binding, options)
  } else {
    // Every byte is already stored: from here a stop may still leave a draft behind.
    options.onProgress?.(file.size, file.size)
  }
  const { kind, paper, sourceUrl } = options
  return finalize(upload.uploadId, { kind, paper, sourceUrl }, binding)
}

/**
 * Uploads `file` and drafts it. Two run at a time; the rest wait.
 *
 * @throws {DOMException} `AbortError` when cancelled, or the admin switched or signed out
 * @throws {CorpusUploadError} when the file, or sending it, is refused
 * @throws {ApiError} when the server refuses it
 */
export async function uploadCorpusFile(file: File, options: CorpusUploadOptions): Promise<CorpusDraft> {
  if (file.size === 0) throw new CorpusUploadError("empty")
  if (file.size > CORPUS_FILE_MAX_BYTES) throw new CorpusUploadError("too_large")
  const contentType = corpusContentType(file.name)
  if (contentType === null) throw new CorpusUploadError("unsupported_type")
  // Bound before the first await, so the environment is the one the call began in.
  const binding = bind(options.signal)
  try {
    // An archive under another name is refused too: nothing here ever sends one.
    if (await isArchive(file)) throw new CorpusUploadError("unsupported_type")
    binding.check()
    await takePlace(binding.signal)
    try {
      return await run(file, contentType, binding, options)
    } catch (err) {
      // A stopped request surfaces as whatever the transport made of it.
      if (binding.signal.aborted) throw stopped()
      throw err
    } finally {
      leavePlace()
    }
  } finally {
    binding.release()
  }
}
