import { useCallback, useEffect, useSyncExternalStore } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { getSession } from "@/lib/auth/storage"
import { runCorrection, uploadScan } from "@/lib/hooks/useStudentApi"
import { isFailedUpload } from "@/lib/offline/queueDecision"
import {
  drainUploadQueue,
  listQueuedUploads,
  rearmFailedUploads,
  removeFailedUploads,
  type QueuedUpload,
} from "@/lib/offline/uploadQueue"

/*
 * Task 10 (B6b) — the page half of draining the offline upload queue.
 *
 * Three triggers, all funnelling into the same `drain()`: mount (a queue
 * left over from before this tab existed, or a page reload while still
 * offline followed by a fresh mount once connectivity returns), the
 * browser's own `online` event, and a message from the service worker's own
 * Background Sync attempt (`sw.ts`'s `Queue("lemely-uploads", { onSync })`).
 * That last one matters even though the worker cannot authenticate its own
 * upload/correct calls (it has no access to the `localStorage`-held bearer
 * token — see `queueDecision.ts`'s comment on why this whole module tree
 * stays reachable from `sw.ts` at all) — a Background Sync event can still
 * fire while this tab is open but backgrounded/throttled on mobile, and the
 * worker's message is what wakes this hook to do the real, authenticated
 * work rather than waiting for the reader to refocus the tab.
 *
 * `drainUploadQueue` is intentionally re-run on every trigger rather than
 * gated on "do we know the queue is non-empty": it is idempotent (an empty
 * queue drains to nothing in one cheap `listQueuedUploads` call), and a
 * `count` this hook itself computed a render ago can already be stale by
 * the time an event fires.
 *
 * The drain guard is module-level since L6: the shell banner and the
 * Offline · saved screen both mount this hook, and a per-instance guard
 * would let both drain at once. The queued list is module-level for the same
 * reason: every instance reads one list, re-read whenever a drain finishes.
 *
 * A drain costs a paper nothing while offline (`drainUploadQueue` does not
 * try, and a dropped connection is never counted as an attempt), so an extra
 * mount is harmless. The shell still keeps its banner mounted for the whole
 * session, so it drains once and not on every return from the scan screen.
 */

const SW_DRAIN_MESSAGE = "UPLOAD_QUEUE_DRAINED"

/** Turn one queued entry's `Blob`s back into the `File`s `uploadScan`
 * expects. `File`'s own `name`/`type` do not survive a trip through
 * IndexedDB (only the `QueuedUpload` record's own fields do), so they are
 * rebuilt from what was saved alongside the bytes. */
async function uploadQueuedEntry(entry: QueuedUpload): Promise<{ paperId: string }> {
  const scan = new File([entry.scan], entry.scanName, {
    type: entry.scan.type || "application/octet-stream",
  })
  const markScheme = entry.markScheme
    ? new File([entry.markScheme], "mark_scheme.pdf", {
        type: entry.markScheme.type || "application/pdf",
      })
    : undefined
  return uploadScan(scan, markScheme, { ownerId: entry.ownerId, idempotencyKey: entry.idempotencyKey })
}

/**
 * Kick off marking for a paper the queue just uploaded, without driving any
 * stage UI for it — there is none to drive; this is a background drain, not
 * a screen the reader is watching. `POST /student/correct` marks on a
 * background thread that outlives the request (`useStudentApi.ts`'s own
 * comment on `useActiveUpload`/`useUploadRun`), so reading exactly one frame
 * is enough to guarantee the request reached the server and the run began —
 * recovery (the existing "a run that was already going when this screen
 * loaded" panel in `CorrectPaper.tsx`) takes it from there. Breaking out of
 * `for await` calls the async generator's own `return()`, which is what
 * releases the underlying stream reader.
 */
async function correctQueuedPaper(paperId: string, ownerId: string): Promise<void> {
  for await (const _frame of runCorrection(paperId, ownerId)) {
    break
  }
}

export interface QueuedSummary {
  id: string
  title: string
  pages: number | null
  createdAt: number
  /** True once the paper has stopped retrying on its own: it waits for the
   * student to send it again or remove it. */
  failed: boolean
}

const currentOwner = () => getSession()?.userId
const emptySnapshot: QueuedSummary[] = []
let snapshotOwner: string | undefined
let drainInFlight: Promise<void> | null = null
let snapshot: QueuedSummary[] = []
const subscribers = new Set<() => void>()
const drainedListeners = new Set<() => void>()

/** The queued uploads as last read, oldest first. A new array on every read,
 * which is what the banner's "Sending…" watches for. Exported for tests. */
export const getUploadQueueSnapshot = (): QueuedSummary[] => currentOwner() === snapshotOwner ? snapshot : emptySnapshot

function subscribe(notify: () => void): () => void {
  subscribers.add(notify)
  return () => {
    subscribers.delete(notify)
    // Nobody is looking (signed out, or between portals): do not keep one student's list for the next mount.
    if (subscribers.size === 0) snapshot = []
  }
}

/** Re-read the queue for every hook instance. Exported for tests. */
export async function refreshUploadQueue(): Promise<void> {
  const owner = currentOwner()
  const now = Date.now()
  const queued = await listQueuedUploads().catch(() => null)
  // A read that failed keeps the last list but still hands out a new array, so nothing waits on it forever.
  if (currentOwner() !== owner) return
  const previous = getUploadQueueSnapshot()
  snapshotOwner = owner
  snapshot = queued
    ? queued
        .filter((e) => owner !== undefined && (e.ownerId === owner || e.ownerId === undefined))
        .sort((a, b) => a.createdAt - b.createdAt)
        .map((e) => ({
          id: e.id,
          title: e.title ?? e.scanName,
          pages: e.pages ?? null,
          createdAt: e.createdAt,
          failed: e.ownerId === undefined || isFailedUpload(e, now),
        }))
    : [...previous]
  subscribers.forEach((notify) => notify())
}

/** One drain per tab, shared by every hook instance. Resolves once the list
 * has been re-read. Exported for tests. */
export function drainOnce(): Promise<void> {
  if (drainInFlight) return drainInFlight
  // A failed attempt leaves its entries queued (`drainUploadQueue` counts the
  // attempt itself when it should); nothing here needs its own error surface.
  drainInFlight = drainUploadQueue({ currentOwner, upload: uploadQueuedEntry, correct: correctQueuedPaper })
    .then(() => undefined)
    .catch(() => undefined)
    .then(() => {
      drainInFlight = null
      drainedListeners.forEach((notify) => notify())
      return refreshUploadQueue()
    })
  return drainInFlight
}

export interface UseUploadQueueResult {
  /** How many uploads are waiting to send. Failed ones are not in this number. */
  count: number
  /** How many uploads have stopped retrying and need the student. */
  failedCount: number
  /** Every queued upload, oldest first, for the Offline · saved cards. */
  entries: QueuedSummary[]
  /** Manually nudge a drain, for a reader who does not want to wait for the
   * next automatic trigger. */
  retry: () => void
  /** Put every failed upload back in line and try now. */
  retryFailed: () => void
  /** Delete the failed uploads with these ids, the ones the screen showed. The caller confirms first. */
  removeFailed: (ids: readonly string[]) => void
}

export function useUploadQueue(): UseUploadQueueResult {
  const ownerId = currentOwner()
  const entries = useSyncExternalStore(subscribe, getUploadQueueSnapshot, getUploadQueueSnapshot)
  const queryClient = useQueryClient()

  const drain = useCallback(() => {
    void drainOnce()
  }, [])
  const retryFailed = useCallback(() => {
    if (!ownerId || currentOwner() !== ownerId) return
    void rearmFailedUploads(ownerId, Date.now()).then(drainOnce, drainOnce)
  }, [ownerId])
  const removeFailed = useCallback((ids: readonly string[]) => {
    if (!ownerId || currentOwner() !== ownerId) return
    void removeFailedUploads(ownerId, ids, Date.now()).then(refreshUploadQueue, refreshUploadQueue)
  }, [ownerId])

  useEffect(() => {
    const onDrained = () => {
      // A drained entry may have just started a marking run this tab was
      // not already watching — the same "recovered run" path a reload
      // triggers (`useActiveUpload`/`useUploadRun` in `useStudentApi.ts`).
      void queryClient.invalidateQueries({ queryKey: ["student", "upload", "active"] })
    }
    drainedListeners.add(onDrained)
    void refreshUploadQueue()
    drain()

    window.addEventListener("online", drain)
    const onMessage = (event: MessageEvent): void => {
      const data = event.data as { type?: unknown } | undefined
      if (data?.type === SW_DRAIN_MESSAGE) drain()
    }
    navigator.serviceWorker?.addEventListener("message", onMessage)

    return () => {
      drainedListeners.delete(onDrained)
      window.removeEventListener("online", drain)
      navigator.serviceWorker?.removeEventListener("message", onMessage)
    }
  }, [drain, queryClient])

  const failedCount = entries.filter((entry) => entry.failed).length
  return { count: entries.length - failedCount, failedCount, entries, retry: drain, retryFailed, removeFailed }
}
