import type { UploadProgress } from "@/lib/api"

/** How many files go up at once. The server marks one at a time, so more would only crowd the connection. */
export const BULK_CONCURRENCY = 3

export interface BulkFile {
  key: string
  file: File
}

export interface BulkApi {
  createBatch: (markScheme?: File | null) => Promise<{ batchId: string }>
  upload: (file: File, opts: { batchId: string; onProgress?: (progress: UploadProgress) => void }) => Promise<unknown>
}

export interface BulkUploadInput {
  files: BulkFile[]
  api: BulkApi
  /** The mark scheme the batch's papers share. */
  markScheme?: File | null
  /** Upload into this batch instead of opening one, so a retry joins the batch it belongs to. */
  batchId?: string
  concurrency?: number
  onStart?: (key: string) => void
  onProgress?: (key: string, progress: UploadProgress) => void
  /** `result` is what the server answered for that file. */
  onDone?: (key: string, result: unknown) => void
  onFail?: (key: string, error: unknown) => void
}

export interface BulkUploadResult {
  /** Null when the batch could not be opened. */
  batchId: string | null
  failed: { key: string; error: unknown }[]
}

/**
 * Open one batch, then upload each file into it, a few at a time. A file that fails does not stop the
 * others; a batch that cannot be opened fails every file at once and uploads nothing.
 */
export async function runBulkUpload(input: BulkUploadInput): Promise<BulkUploadResult> {
  const { files, api } = input
  const failed: BulkUploadResult["failed"] = []
  const fail = (key: string, error: unknown): void => {
    failed.push({ key, error })
    input.onFail?.(key, error)
  }

  let batchId = input.batchId ?? null
  if (batchId === null) {
    try {
      batchId = (await api.createBatch(input.markScheme)).batchId
    } catch (error) {
      for (const f of files) fail(f.key, error)
      return { batchId: null, failed }
    }
  }
  const joined = batchId

  let next = 0
  async function worker(): Promise<void> {
    while (next < files.length) {
      const { key, file } = files[next++]
      input.onStart?.(key)
      try {
        const result = await api.upload(file, { batchId: joined, onProgress: (p) => input.onProgress?.(key, p) })
        input.onDone?.(key, result)
      } catch (error) {
        fail(key, error)
      }
    }
  }
  const width = Math.max(1, Math.min(input.concurrency ?? BULK_CONCURRENCY, files.length))
  await Promise.all(Array.from({ length: width }, worker))
  return { batchId: joined, failed }
}

/** A file that failed to go up, and where it was headed, so a retry goes to the right batch. */
export interface FailedUpload {
  key: string
  /** The files that went up together in one run. They fail, and are retried, together. */
  group: string
  /** The batch the run opened or joined; null when it could not be opened. */
  batchId: string | null
  /** The batch was released (or is gone) since, so nothing more can join it. */
  closed: boolean
}

/** Whether the server refused an upload because its batch is released (409) or gone (404). */
export function isBatchClosed(error: unknown): boolean {
  const status = (error as { status?: number } | null)?.status
  return status === 409 || status === 404
}

/**
 * What one press of Retry sends: the failed file, with every file that failed alongside it and is headed the
 * same way, into the batch it belonged to. A batch that could not be opened, or that was released since, is
 * replaced by one new batch for the whole lot, never one per file. Null when `key` has not failed.
 */
export function retryPlan(failed: readonly FailedUpload[], key: string): { keys: string[]; batchId: string | null } | null {
  const picked = failed.find((f) => f.key === key)
  if (!picked) return null
  const target = (f: FailedUpload): string | null => (f.closed ? null : f.batchId)
  const batchId = target(picked)
  return { keys: failed.filter((f) => f.group === picked.group && target(f) === batchId).map((f) => f.key), batchId }
}

/** The batches this tab is still sending files to, files waiting their turn included. */
export function batchesBeingSent(files: readonly { state: string; batchId?: string }[]): Set<string> {
  const sending = new Set<string>()
  for (const f of files) if (f.state === "sending" && f.batchId) sending.add(f.batchId)
  return sending
}

/**
 * Whether leaving the page now would lose something the teacher has not sent: captured pages, a file still going up,
 * or a file that failed and is held for a retry. The last one stays until the retry succeeds.
 */
export function hasUnsentWork(args: {
  pages: number
  received: readonly { skipped: unknown; state: string }[]
  failedRows: readonly unknown[]
}): boolean {
  const uploading = args.received.some((f) => !f.skipped && f.state === "sending")
  return args.pages > 0 || uploading || args.failedRows.length > 0
}

/** Whether Release must wait for `batchId`: this tab is still sending files into it. No batch is never held. */
export function isReleaseHeld(batchId: string | null, sending: ReadonlySet<string>): boolean {
  return batchId !== null && sending.has(batchId)
}
