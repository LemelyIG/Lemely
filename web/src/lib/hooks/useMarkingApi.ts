import { useCallback, useEffect, useState } from "react"
import { useMutation, useQuery, useQueryClient, type QueryClient, type UseMutationOptions, type UseQueryResult } from "@tanstack/react-query"
import {
  attachMarkScheme,
  choosePaper,
  detectPaper,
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
import { chooseStudent, patchBatchLink, patchRecentLink, type ChoiceResult } from "@/lib/marking/linkChoice"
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
    queryFn: () => getMarkingProgress(paperId as string),
    enabled: Boolean(paperId),
    staleTime: Number.POSITIVE_INFINITY,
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

const RECENT_POLL_MS = 4000

export function useRecentUploads(): UseQueryResult<RecentUploadList, Error> {
  return useQuery({
    queryKey: markingKeys.recent,
    queryFn: () => getRecentUploads(),
    refetchInterval: (q) =>
      q.state.data?.uploads.some((u) => u.kind === "marking" || u.kind === "queued") ? RECENT_POLL_MS : false,
  })
}

/** One batch with its papers, followed while any paper is still being marked. */
export function useBatch(batchId: string | null): UseQueryResult<Batch, Error> {
  return useQuery({
    queryKey: markingKeys.batch(batchId ?? ""),
    queryFn: () => getBatch(batchId as string),
    enabled: Boolean(batchId),
    refetchInterval: (q) =>
      q.state.data?.papers.some((p) => p.status === "pending" || p.status === "processing") ? RECENT_POLL_MS : false,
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

interface CacheSnapshot {
  recent: RecentUploadList | undefined
  batch: Batch | undefined
  progress: MarkingProgress | undefined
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
          recent: queryClient.getQueryData<RecentUploadList>(markingKeys.recent),
          batch: batchId ? queryClient.getQueryData<Batch>(batchKey) : undefined,
          progress: queryClient.getQueryData<MarkingProgress>(progressKey),
        }),
        apply: (link) => {
          queryClient.setQueryData<RecentUploadList>(markingKeys.recent, (list) => (list ? patchRecentLink(list, paperId, link) : list))
          if (batchId) queryClient.setQueryData<Batch>(batchKey, (b) => (b ? patchBatchLink(b, paperId, link) : b))
          queryClient.setQueryData<MarkingProgress>(progressKey, (p) => (p ? { ...p, link } : p))
        },
        restore: (before) => {
          queryClient.setQueryData(markingKeys.recent, before.recent)
          if (batchId) queryClient.setQueryData(batchKey, before.batch)
          queryClient.setQueryData(progressKey, before.progress)
        },
        put: (studentId) => setPaperStudent(paperId, studentId),
      })
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      void queryClient.invalidateQueries({ queryKey: ["marking", "batch"] })
      void queryClient.invalidateQueries({ queryKey: markingKeys.options(paperId) })
      if (result.ok) void queryClient.invalidateQueries({ queryKey: progressKey })
      return result
    },
    [queryClient],
  )
}
