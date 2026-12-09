import type { ReceivedFile } from "@/components/scan/ReceivedFiles"
import type { UploadProgress } from "@/lib/api"
import { isBatchClosed, runBulkUpload, type BulkApi, type FailedUpload } from "@/lib/marking/bulkUpload"
import type { RecentRow } from "@/lib/marking/viewModel"
import type { pageCrops } from "@/lib/scan/captureModel"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import type { UploadResponse } from "@/lib/teacherTypes"

/** A file the teacher handed over, with the paper it became and the batch it is going up into once that is open. */
export type SentFile = ReceivedFile & { paperId?: string; batchId?: string }
type Crops = ReturnType<typeof pageCrops>
/** `ownerId` is the account that began the upload: a retry after another account signs in is refused, not sent under it. */
export interface SendItem { key: string; file: File; crops?: Crops; ownerId?: string }
/** A file that failed to go up, with the row that offers its Retry. */
export interface FailedRow extends FailedUpload { row: RecentRow; file: File; crops?: Crops; ownerId?: string }

/** The two lists of the screen, as updaters, so the flow runs against React state or plain variables alike. */
export interface SendState {
  setReceived: (update: (files: SentFile[]) => SentFile[]) => void
  setFailedRows: (update: (rows: FailedRow[]) => FailedRow[]) => void
}

export interface SendApi {
  createBatch: BulkApi["createBatch"]
  upload: (file: File, opts: { batchId: string; crops?: Crops; idempotencyKey?: string; ownerId?: string; onProgress?: (progress: UploadProgress) => void }) => Promise<unknown>
}

export interface SendInput {
  items: SendItem[]
  /** Go up into this batch (a retry) instead of opening one. */
  joinBatch: string | null
  markScheme: File | null
  /** The files of this run fail, and are retried, together. */
  group: string
  api: SendApi
  state: SendState
  /** Ask for the recent uploads again: after each paper that went up, and when the run ends. */
  refreshRecent: () => void
}

/**
 * Send files as one upload: one batch is opened (or `joinBatch` is joined, for a retry), then each file goes up
 * into it, a few at a time, each with its own progress.
 *
 * Every entry carries the batch id from the moment it is known: at once for a retry, as soon as `createBatch`
 * answers otherwise. That id is what holds Release for the batch while files are still going up
 * (`batchesBeingSent`), so a release can never close a batch a file is on its way into.
 */
export async function sendBatchFiles({ items, joinBatch, markScheme, group, api, state, refreshRecent }: SendInput): Promise<void> {
  const keys = new Set(items.map((i) => i.key))
  const byFile = new Map(items.map((i) => [i.file, i]))
  const stamp = (batchId: string | undefined) => (files: SentFile[]) =>
    files.map((f) => (keys.has(f.key) ? { ...f, batchId } : f))
  state.setReceived((files) =>
    files.map((f): SentFile => (keys.has(f.key) ? { ...f, state: "sending", progress: undefined, batchId: joinBatch ?? undefined } : f)),
  )
  let batchId = joinBatch
  await runBulkUpload({
    files: items.map(({ key, file }) => ({ key, file })),
    batchId: joinBatch ?? undefined,
    markScheme,
    api: {
      createBatch: async (scheme) => {
        const created = await api.createBatch(scheme)
        batchId = created.batchId
        state.setReceived(stamp(created.batchId))
        return created
      },
      // The file's own key is its Idempotency-Key, so a retry of the same file is the same upload to the server.
      upload: (file, opts) => {
        const item = byFile.get(file)
        return api.upload(file, { batchId: opts.batchId, crops: item?.crops, idempotencyKey: item?.key, ownerId: item?.ownerId, onProgress: opts.onProgress })
      },
    },
    onProgress: (key, p) =>
      state.setReceived((files) => files.map((f) => (f.key === key ? { ...f, progress: p.total ? Math.min(1, p.loaded / p.total) : undefined } : f))),
    onDone: (key, result) => {
      const paperId = (result as UploadResponse).paperId
      state.setReceived((files) => files.map((f) => (f.key === key ? { ...f, state: "sent", progress: undefined, paperId } : f)))
      refreshRecent()
    },
    onFail: (key, err) => {
      const item = items.find((i) => i.key === key)
      state.setReceived((files) => files.map((f) => (f.key === key ? { ...f, state: "failed", progress: undefined } : f)))
      if (!item) return
      state.setFailedRows((rows) => [
        ...rows.filter((f) => f.key !== key),
        {
          key,
          file: item.file,
          crops: item.crops,
          ownerId: item.ownerId,
          group,
          batchId,
          closed: isBatchClosed(err),
          row: {
            key: `failed-${key}`, title: item.file.name, sub: "1 paper · just now", paperId: null,
            status: { text: (err as { status?: number }).status === 0 ? "Couldn’t send · no connection" : teacherMutationFailureMessage(err), tone: "bad" },
            action: { kind: "retry", label: "Retry", tone: "tonal" },
          },
        },
      ])
    },
  })
  refreshRecent()
}
