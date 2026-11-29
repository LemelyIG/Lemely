import { useEffect, useState } from "react"
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query"
import {
  attachMarkScheme,
  choosePaper,
  detectPaper,
  getMarkingProgress,
  getRecentUploads,
  streamMarkingProgress,
} from "@/lib/markingApi"
import { abortableSleep, followProgress } from "@/lib/marking/progressStream"
import type { DetectResult, MarkingProgress, PaperChoice, RecentUploadList } from "@/lib/markingTypes"

// L6 query keys
export const markingKeys = {
  progress: (paperId: string) => ["marking", "progress", paperId] as const,
  recent: ["teacher", "uploads", "recent"] as const,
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
