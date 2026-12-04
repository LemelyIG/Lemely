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
