import { ApiError } from "@/lib/api"
import {
  isBusy,
  rollbackInProduction,
  commitTransfer,
  createBundle,
  createBundleLink,
  createTransfer,
  getBundleChunk,
  getTransfer,
  putTransferChunk,
  stageTransferFile,
  type Accept,
  type MissingChunk,
  type ReleaseChangeset,
  type Transfer,
} from "@/lib/adminRelease"
import { DATASETS, referenceErrorCode, type DatasetId } from "@/lib/adminReference"

/*
 * Carries a staging bundle to production (plan Task 10): staging freezes it,
 * the browser fetches each chunk from staging, checks its SHA-256 against the
 * manifest and only then sends it to production, two at a time. Corpus files
 * follow one at a time, each with a fresh 15-minute link. 503s, busy_retry and network
 * errors are retried three times with backoff. Only the bundle and transfer
 * ids are kept (sessionStorage), so a reload resumes with what production
 * still lacks. Every request names its environment.
 */

export interface TransferProgress {
  phase: "bundle" | "chunks" | "files" | "done"
  chunksDone: number
  chunksTotal: number
  filesDone: number
  filesTotal: number
}

/** What a reload needs to pick a transfer up: its ids and the datasets it carries. */
export interface TransferIds {
  bundleId: string
  transferId: string
  datasets: DatasetId[]
}

export interface RunTransferInput {
  datasets: DatasetId[]
  signal: AbortSignal
  onProgress(p: TransferProgress): void
  resume?: TransferIds
}

/** A chunk whose bytes did not hash to the manifest's value: it was not sent. */
export class ChunkCorruptError extends Error {
  readonly dataset: DatasetId
  readonly seq: number
  constructor(dataset: DatasetId, seq: number) {
    super(`Chunk ${dataset}/${seq} did not match its hash`)
    this.name = "ChunkCorruptError"
    this.dataset = dataset
    this.seq = seq
  }
}

const STORAGE_KEY = "lemely.admin.release"
const PARALLEL_CHUNKS = 2
const RETRIES = 3
const BACKOFF_MS = 500
// Release files are needed | staged | promoted; `present` comes only in the POST /files answer.
const DONE_FILE = new Set(["staged", "present", "promoted"])
/** Commit calls while production promotes files (each holds up to 45 s server-side). */
export const PROMOTE_CALLS = 20
/** And at most this long in all, whatever the calls take. */
export const PROMOTE_LIMIT_MS = 5 * 60_000
const PROMOTE_PAUSE_MS = 1000

export function savedTransfer(): TransferIds | null {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? "null")
    if (value && typeof value === "object" && "bundleId" in value && "transferId" in value) {
      const { bundleId, transferId } = value
      const saved = "datasets" in value && Array.isArray(value.datasets) ? (value.datasets as unknown[]) : []
      const datasets = DATASETS.filter((id) => saved.includes(id))
      if (typeof bundleId === "string" && typeof transferId === "string") return { bundleId, transferId, datasets }
    }
  } catch {
    // Unreadable: nothing to resume.
  }
  return null
}

/** After commit or abandon: nothing left to resume. */
export function forgetTransfer(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // Storage unavailable: nothing was kept.
  }
}

function remember(ids: TransferIds): void {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ bundleId: ids.bundleId, transferId: ids.transferId, datasets: ids.datasets }))
  } catch {
    // The transfer still runs; it just cannot resume after a reload.
  }
}

// fetch rejects with a TypeError when the network fails; `request` reports that as status 0.
const networkFailure = (err: unknown) => (err instanceof ApiError ? err.status === 0 : err instanceof TypeError)

/** Lost, unavailable (503: copy_failed, too_slow_here, busy) or busy by code (staging's busy is 409). */
function retryable(err: unknown): boolean {
  return networkFailure(err) || (err instanceof ApiError && err.status === 503) || isBusy(err)
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", stop)
      resolve()
    }, ms)
    const stop = () => {
      clearTimeout(timer)
      reject(signal.reason)
    }
    signal.addEventListener("abort", stop, { once: true })
  })
}

/** One request, retried on 503 and network errors with 0.5, 1 and 2 s of backoff. Checks the abort before every attempt. */
async function attempt<T>(signal: AbortSignal, send: () => Promise<T>): Promise<T> {
  for (let tries = 0; ; tries++) {
    signal.throwIfAborted()
    try {
      return await send()
    } catch (err) {
      if (signal.aborted) throw signal.reason
      if (tries >= RETRIES || !retryable(err)) throw err
      await wait(BACKOFF_MS * 2 ** tries, signal)
    }
  }
}

async function sha256Hex(bytes: ArrayBuffer): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))
  return Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("")
}

export async function runTransfer({ datasets, signal, onProgress, resume }: RunTransferInput): Promise<Transfer> {
  const progress: TransferProgress = { phase: "bundle", chunksDone: 0, chunksTotal: 0, filesDone: 0, filesTotal: 0 }
  const report = (change: Partial<TransferProgress>) => {
    Object.assign(progress, change)
    onProgress({ ...progress })
  }
  report({})

  let bundleId: string
  let transfer: Transfer
  if (resume) {
    bundleId = resume.bundleId
    transfer = await attempt(signal, () => getTransfer(resume.transferId, { signal }))
  } else {
    const bundle = await attempt(signal, () => createBundle(datasets, { signal }))
    bundleId = bundle.manifest.bundleId
    // No retry loop. Production answers the same manifest from the same admin with
    // the transfer already open, so one resend recovers an answer the network lost.
    signal.throwIfAborted()
    transfer = await createTransfer(bundle, { signal }).catch((err: unknown) => {
      if (signal.aborted) throw signal.reason
      if (!networkFailure(err)) throw err
      return createTransfer(bundle, { signal })
    })
  }
  const transferId = transfer.id
  remember({ bundleId, transferId, datasets: resume ? resume.datasets : datasets })

  await sendChunks(transfer.missingChunks)

  // Production learns which files a release needs from the chunks it now holds.
  transfer = await attempt(signal, () => getTransfer(transferId, { signal }))
  if (transfer.missingChunks.length > 0) {
    throw new ApiError(409, "Transfer incomplete", { code: "transfer_incomplete", missing: transfer.missingChunks.length })
  }
  const files = transfer.files.filter((file) => !DONE_FILE.has(file.status))
  report({ phase: "files", filesTotal: files.length })
  for (const file of files) {
    await copyFile(file.sha256)
    report({ filesDone: progress.filesDone + 1 })
  }

  if (files.length > 0) transfer = await attempt(signal, () => getTransfer(transferId, { signal }))
  report({ phase: "done" })
  return transfer

  async function sendChunks(chunks: MissingChunk[]): Promise<void> {
    report({ phase: "chunks", chunksTotal: chunks.length })
    const queue = [...chunks]
    // One failure stops the other worker at its next request: each checks the abort first.
    const failure = new AbortController()
    const halt = AbortSignal.any([signal, failure.signal])
    const worker = async () => {
      for (let chunk = queue.shift(); chunk; chunk = queue.shift()) {
        await sendChunk(chunk, halt)
        report({ chunksDone: progress.chunksDone + 1 })
      }
    }
    const results = await Promise.allSettled(
      Array.from({ length: Math.min(PARALLEL_CHUNKS, queue.length) }, () =>
        worker().catch((err: unknown) => {
          failure.abort(err)
          throw err
        }),
      ),
    )
    const failed = results.find((result) => result.status === "rejected")
    if (failed) throw signal.aborted ? signal.reason : halt.reason
  }

  async function sendChunk({ dataset, seq, sha256 }: MissingChunk, halt: AbortSignal): Promise<void> {
    const body = await attempt(halt, () => getBundleChunk(bundleId, dataset, seq, { signal: halt }))
    if ((await sha256Hex(body)) !== sha256) throw new ChunkCorruptError(dataset, seq)
    halt.throwIfAborted()
    await attempt(halt, () => putTransferChunk(transferId, { dataset, seq, sha256, body }, { signal: halt }))
  }

  /** A link that expired before production fetched it is replaced once. */
  async function copyFile(sha256: string): Promise<void> {
    for (let links = 0; ; links++) {
      const { url } = await attempt(signal, () => createBundleLink(bundleId, sha256, { signal }))
      try {
        await attempt(signal, () => stageTransferFile(transferId, { sha256, url }, { signal }))
        return
      } catch (err) {
        if (links >= 1 || referenceErrorCode(err) !== "link_refused") throw err
      }
    }
  }
}

/** Production kept promoting past PROMOTE_CALLS: whether the release landed is for "Check again" to find out. */
export class PromotionUnfinishedError extends Error {
  constructor() {
    super("Production is still promoting the release's files")
    this.name = "PromotionUnfinishedError"
  }
}

const isChangeset = (answer: unknown): answer is ReleaseChangeset =>
  typeof answer === "object" && answer !== null && "id" in answer && typeof answer.id === "string"
const isPromoting = (answer: unknown) =>
  typeof answer === "object" && answer !== null && "status" in answer && answer.status === "promoting"

/**
 * The release commit. Production answers 202 `promoting` while it moves files,
 * and the same body is sent again until it answers with the changeset. Only that
 * counts as released. Running out of calls (PROMOTE_CALLS) or time
 * (PROMOTE_LIMIT_MS, which also ends a call still out), or an answer that is
 * neither, is a lost answer (the confirmation's "unknown"), never done.
 *
 * For the Releases screen (Task 12): tie `signal` to the confirmation's `stop`
 * (route change, unmount), and include previewSha256 and accept in its resetKey
 * so a new preview never reuses a confirmation made for the old body.
 */
export async function commitRelease(
  transferId: string,
  body: { previewSha256: string; accept: Accept; reason?: string },
  { signal }: { signal: AbortSignal },
): Promise<ReleaseChangeset> {
  const expired = new AbortController()
  const timer = setTimeout(() => expired.abort(new PromotionUnfinishedError()), PROMOTE_LIMIT_MS)
  const halt = AbortSignal.any([signal, expired.signal])
  try {
    for (let call = 1; ; call++) {
      halt.throwIfAborted()
      let answer: unknown
      try {
        answer = await commitTransfer(transferId, body, { signal: halt })
      } catch (err) {
        // Busy is answered before production does anything: the same body again is safe.
        if (!isBusy(err) || call >= PROMOTE_CALLS) throw err
        await wait(PROMOTE_PAUSE_MS, halt)
        continue
      }
      if (isChangeset(answer)) return answer
      if (!isPromoting(answer)) throw new Error("Production answered the commit with neither a release nor progress")
      if (call >= PROMOTE_CALLS) throw new PromotionUnfinishedError()
      await wait(PROMOTE_PAUSE_MS, halt)
    }
  } catch (err) {
    // `request` reports an aborted fetch as a network error: name the real cause.
    if (expired.signal.aborted && !signal.aborted) throw expired.signal.reason
    throw err
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Production's rollback (or restore), elevated. A busy database is answered
 * before anything changes, so the same body (same requestId) is sent again a few
 * times; any other refusal or a lost answer goes back to the confirmation.
 */
export async function undoRelease(
  changesetId: string,
  body: { requestId: string; previewSha256: string; reason?: string; keepBlocked?: boolean },
  { signal }: { signal: AbortSignal },
): Promise<ReleaseChangeset> {
  for (let tries = 0; ; tries++) {
    signal.throwIfAborted()
    try {
      return await rollbackInProduction(changesetId, body, { signal })
    } catch (err) {
      if (signal.aborted) throw signal.reason
      if (tries >= RETRIES || !isBusy(err)) throw err
      await wait(BACKOFF_MS * 2 ** tries, signal)
    }
  }
}
