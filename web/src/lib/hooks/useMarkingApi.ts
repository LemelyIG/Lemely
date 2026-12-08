import { useCallback, useEffect, useState } from "react"
import { useMutation, useQuery, useQueryClient, type QueryClient, type UseMutationOptions, type UseQueryResult } from "@tanstack/react-query"
import {
  attachMarkScheme,
  choosePaper,
  detectPaper,
  discardUpload,
  getBatch,
  getMarkingProgress,
  getRecentUploads,
  getStudentOptions,
  releaseBatch,
  retryCoverRead,
  setPaperStudent,
  showPaperToStudent,
  streamMarkingProgress,
} from "@/lib/markingApi"
import { batchLinkOf, chooseStudent, patchBatchLink, patchRecentLink, recentLinkOf, type ChoiceResult } from "@/lib/marking/linkChoice"
import { abortableSleep, followProgress } from "@/lib/marking/progressStream"
import type {
  Batch,
  BatchPaper,
  DetectResult,
  MarkingProgress,
  PaperChoice,
  PaperLink,
  RecentUploadList,
  StudentOption,
  StudentOptions,
} from "@/lib/markingTypes"

const RECENT_POLL_MS = 4000

// L6 query keys
export const markingKeys = {
  progress: (paperId: string) => ["marking", "progress", paperId] as const,
  recent: ["teacher", "uploads", "recent"] as const,
  batch: (batchId: string) => ["marking", "batch", batchId] as const,
  options: (paperId: string) => ["marking", "student-options", paperId] as const,
}

export interface LiveMarkingProgress {
  progress: MarkingProgress | undefined
  loading: boolean
  /** Set when the stream and the polling fallback both failed. */
  error: unknown
  retry: () => void
}

/** Live progress for one paper: SSE first, polling after two stream failures. */
export function useMarkingProgress(paperId: string | undefined): LiveMarkingProgress {
  const queryClient = useQueryClient()
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const query = useQuery({
    queryKey: markingKeys.progress(paperId ?? ""),
    queryFn: async () => {
      // The stream writes this same entry. A read that was out while it wrote is the older answer, so the
      // stream's frame stands: a late "processing" must not step the board back past "complete".
      const key = markingKeys.progress(paperId as string)
      const writes = queryClient.getQueryState(key)?.dataUpdateCount ?? 0
      const read = await getMarkingProgress(paperId as string)
      const now = queryClient.getQueryState<MarkingProgress>(key)
      return now?.data && now.dataUpdateCount !== writes ? now.data : read
    },
    enabled: Boolean(paperId),
    staleTime: Number.POSITIVE_INFINITY,
    // The stream stops at a terminal state, but a cover read can still be going (or retried) after that.
    refetchInterval: (q) => (q.state.data?.link?.state === "reading" ? RECENT_POLL_MS : false),
  })

  useEffect(() => {
    if (!paperId) return
    const controller = new AbortController()
    setError(null)
    void followProgress(
      {
        stream: (signal) => streamMarkingProgress(paperId, signal),
        poll: () => getMarkingProgress(paperId),
        sleep: abortableSleep,
        onProgress: (p) => queryClient.setQueryData(markingKeys.progress(paperId), p),
        onError: setError,
      },
      controller.signal,
    )
    return () => controller.abort()
  }, [paperId, attempt, queryClient])

  return {
    progress: query.data,
    loading: Boolean(paperId) && query.isPending,
    error: error ?? (query.isError && !query.data ? query.error : null),
    retry: () => {
      setAttempt((n) => n + 1)
      void query.refetch()
    },
  }
}

export function useDetectPaper() {
  return useMutation<DetectResult, Error, string>({ mutationFn: (paperId) => detectPaper(paperId) })
}

export function useAttachMarkScheme() {
  return useMutation<DetectResult, Error, { paperId: string; file: File }>({
    mutationFn: ({ paperId, file }) => attachMarkScheme(paperId, file),
  })
}

export function useChoosePaper() {
  return useMutation<DetectResult, Error, { paperId: string; choice: PaperChoice }>({
    mutationFn: ({ paperId, choice }) => choosePaper(paperId, choice),
  })
}

/** Removes the scan a re-send replaced. A failure is not shown: the old copy is left, as it was before this existed. */
export function useDiscardUpload() {
  return useMutation<void, Error, string>({ mutationFn: (paperId) => discardUpload(paperId) })
}

export function useRecentUploads(): UseQueryResult<RecentUploadList, Error> {
  return useQuery({
    queryKey: markingKeys.recent,
    queryFn: () => getRecentUploads(),
    refetchInterval: (q) =>
      q.state.data?.uploads.some((u) => u.kind === "marking" || u.kind === "queued" || u.link?.state === "reading")
        ? RECENT_POLL_MS
        : false,
  })
}

/** One batch with its papers, followed while any paper is still being marked or its cover still being read. */
export function useBatch(batchId: string | null): UseQueryResult<Batch, Error> {
  return useQuery({
    queryKey: markingKeys.batch(batchId ?? ""),
    queryFn: () => getBatch(batchId as string),
    enabled: Boolean(batchId),
    refetchInterval: (q) =>
      q.state.data?.papers.some((p) => p.status === "pending" || p.status === "processing" || p.link?.state === "reading")
        ? RECENT_POLL_MS
        : false,
  })
}

/** The roster to choose a paper's student from, fetched when the picker opens. */
export function useStudentOptions(paperId: string, enabled: boolean): UseQueryResult<StudentOptions, Error> {
  return useQuery({
    queryKey: markingKeys.options(paperId),
    queryFn: () => getStudentOptions(paperId),
    enabled,
    staleTime: 0,
  })
}

/**
 * The release mutation. A refusal is an error the screen shows. The server refuses (409) the first release of a
 * batch with nothing ready, which means the counts the teacher decided on are stale, so they are fetched again.
 */
export function releaseBatchOptions(queryClient: QueryClient): UseMutationOptions<Batch, Error, string> {
  return {
    mutationFn: (batchId) => releaseBatch(batchId),
    onSuccess: (batch) => {
      queryClient.setQueryData(markingKeys.batch(batch.batchId), batch)
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      void queryClient.invalidateQueries({ queryKey: ["marking", "batch"] })
    },
  }
}

export function useReleaseBatch() {
  const queryClient = useQueryClient()
  return useMutation<Batch, Error, string>(releaseBatchOptions(queryClient))
}

export function useRetryCoverRead() {
  const queryClient = useQueryClient()
  return useMutation<PaperLink, Error, string>({
    mutationFn: (paperId) => retryCoverRead(paperId),
    onSuccess: (_link, paperId) => {
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      void queryClient.invalidateQueries({ queryKey: markingKeys.progress(paperId) })
      void queryClient.invalidateQueries({ queryKey: ["marking", "batch"] })
    },
  })
}

/** "Not shown to the student yet": write the student's copy again. */
export function useShowPaper() {
  const queryClient = useQueryClient()
  return useMutation<BatchPaper, Error, string>({
    mutationFn: (paperId) => showPaperToStudent(paperId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      void queryClient.invalidateQueries({ queryKey: ["marking", "batch"] })
    },
  })
}

const linkOfProgress = (p: MarkingProgress | undefined): PaperLink | null | undefined => (p ? (p.link ?? null) : undefined)

/** The paper's link as each cache held it before the choice (undefined: not cached there), all a failed save has to put back. */
interface CacheSnapshot {
  recent: PaperLink | null | undefined
  batch: PaperLink | null | undefined
  progress: PaperLink | null | undefined
}

/**
 * Choose a paper's student with the answer shown at once everywhere the paper appears (its row, its
 * batch and its board), put back if the server says no. Resolves with the outcome; it never throws.
 */
export function useChooseStudent(): (paperId: string, option: StudentOption | null, batchId?: string | null) => Promise<ChoiceResult> {
  const queryClient = useQueryClient()
  return useCallback(
    async (paperId, option, batchId) => {
      const batchKey = markingKeys.batch(batchId ?? "")
      const progressKey = markingKeys.progress(paperId)
      const result = await chooseStudent<CacheSnapshot>({
        option,
        snapshot: () => ({
          recent: recentLinkOf(queryClient.getQueryData<RecentUploadList>(markingKeys.recent), paperId),
          batch: batchId ? batchLinkOf(queryClient.getQueryData<Batch>(batchKey), paperId) : undefined,
          progress: linkOfProgress(queryClient.getQueryData<MarkingProgress>(progressKey)),
        }),
        apply: (link) => {
          queryClient.setQueryData<RecentUploadList>(markingKeys.recent, (list) => (list ? patchRecentLink(list, paperId, link) : list))
          if (batchId) queryClient.setQueryData<Batch>(batchKey, (b) => (b ? patchBatchLink(b, paperId, link) : b))
          queryClient.setQueryData<MarkingProgress>(progressKey, (p) => (p ? { ...p, link } : p))
        },
        // Put back this paper's link on what each cache holds now. Rows, papers and progress that moved on
        // while the save was out (a poll, the stream) are kept.
        restore: (before) => {
          const { recent, batch, progress } = before
          if (recent !== undefined) queryClient.setQueryData<RecentUploadList>(markingKeys.recent, (list) => (list ? patchRecentLink(list, paperId, recent) : list))
          if (batchId && batch !== undefined) queryClient.setQueryData<Batch>(batchKey, (b) => (b ? patchBatchLink(b, paperId, batch) : b))
          if (progress !== undefined) queryClient.setQueryData<MarkingProgress>(progressKey, (p) => (p ? { ...p, link: progress } : p))
        },
        put: (studentId) => setPaperStudent(paperId, studentId),
      })
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      void queryClient.invalidateQueries({ queryKey: ["marking", "batch"] })
      void queryClient.invalidateQueries({ queryKey: markingKeys.options(paperId) })
      void queryClient.invalidateQueries({ queryKey: progressKey })
      return result
    },
    [queryClient],
  )
}
