import { useEffect, useRef, useState } from "react"
import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query"
import { fetchBlobUrl } from "@/lib/api"
import {
  answerCropPath,
  answerPagePath,
  getPaperResult,
  sendChallenge,
} from "@/lib/paperResultApi"
import type { ChallengeInput, PaperResult } from "@/lib/paperResultTypes"

/* L7 query keys: `["attempts", attemptId, "result"]`. */
export const paperResultKey = (attemptId: string) => ["attempts", attemptId, "result"] as const

export function paperResultQuery(attemptId: string | null | undefined) {
  return {
    queryKey: paperResultKey(attemptId ?? ""),
    queryFn: () => getPaperResult(attemptId ?? ""),
    enabled: !!attemptId,
  }
}

export function usePaperResult(
  attemptId: string | null | undefined,
): UseQueryResult<PaperResult, Error> {
  return useQuery(paperResultQuery(attemptId))
}

/** The result already in cache, or `undefined`; never a request. The parent shell reads its subject for the title and trail. */
export function useCachedPaperResult(attemptId: string): PaperResult | undefined {
  return useQuery({ ...paperResultQuery(attemptId), enabled: false }).data
}

/**
 * The server's own answer for this attempt, however fresh the cache thinks it is, written to the cache.
 * It rejects when the refetch fails, so a caller can tell "not there" from "could not look".
 */
export function fetchFreshResult(queryClient: QueryClient, attemptId: string): Promise<PaperResult> {
  return queryClient.fetchQuery({ ...paperResultQuery(attemptId), staleTime: 0 })
}

/** Sends one challenge. The response is the fresh result, written straight into the cache. */
export function useSendChallenge(): UseMutationResult<PaperResult, Error, ChallengeInput> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: sendChallenge,
    onSuccess: (data) => {
      queryClient.setQueryData(paperResultKey(data.attemptId), data)
    },
  })
}

export interface FetchedAnswerCrop {
  key: string
  url: string
}

/** A fetched URL is valid only for the answer it was fetched for (the C1 rule of `cropUrlFor`). */
export function answerCropUrlFor(key: string, fetched: FetchedAnswerCrop | null): string | null {
  return fetched !== null && fetched.key === key ? fetched.url : null
}

export interface AnswerCrop {
  url: string | null
  onDecodeError: () => void
}

/**
 * The answer's crop as an object URL (`<img src>` cannot send the bearer token).
 * Any failure (404 absent, 422 unrenderable, network, decode) resolves to `null`,
 * which the row renders as absence, never as a broken image.
 * A decode error releases only the object URL owned by that image.
 */
export function useAnswerCrop(
  attemptId: string,
  questionResultId: string,
  enabled: boolean,
): AnswerCrop {
  const key = `${attemptId}:${questionResultId}`
  const [fetched, setFetched] = useState<FetchedAnswerCrop | null>(null)
  const ownedCrop = useRef<FetchedAnswerCrop | null>(null)

  useEffect(() => {
    setFetched(null)
    if (!enabled || !attemptId || !questionResultId) return
    let cancelled = false
    let crop: FetchedAnswerCrop | null = null
    fetchBlobUrl(answerCropPath(attemptId, questionResultId))
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url)
          return
        }
        crop = { key, url }
        ownedCrop.current = crop
        setFetched(crop)
      })
      .catch(() => {
        if (!cancelled) setFetched(null)
      })
    return () => {
      cancelled = true
      if (crop && ownedCrop.current === crop) {
        URL.revokeObjectURL(crop.url)
        ownedCrop.current = null
      }
    }
  }, [attemptId, questionResultId, enabled, key])

  const currentCrop = fetched?.key === key ? fetched : null
  return {
    url: answerCropUrlFor(key, fetched),
    onDecodeError: () => {
      if (currentCrop && ownedCrop.current === currentCrop) {
        URL.revokeObjectURL(currentCrop.url)
        ownedCrop.current = null
        setFetched((current) => current === currentCrop ? null : current)
      }
    },
  }
}

export interface AnswerPage {
  /** The page as an object URL, or `null` while it loads and after any failure. */
  url: string | null
  /** The fetch or the decode failed. With no `url`, `false` means it is still loading. */
  failed: boolean
  /** Ask again after a failure. */
  retry: () => void
  /** Wire to the `<img>`'s `onError`: a body that fetched but will not decode is a failure too. */
  onDecodeError: () => void
}

/**
 * The whole scanned page of an answer, its box outlined, as an object URL (`<img src>` cannot
 * send the bearer token). Unlike the crop it is fetched only while `enabled`, which the viewer
 * sets when it opens: a page is a big image nobody asked for until they tap the crop, and its
 * route is `no-store`, so each open is a fresh request and closing releases the object URL.
 *
 * Unlike `useAnswerCrop`, a failure is reported, not hidden: the viewer is something the
 * reader opened, so it says "couldn't load" and offers `retry` rather than closing on them.
 */
export function useAnswerPage(
  attemptId: string,
  questionResultId: string,
  enabled: boolean,
): AnswerPage {
  const key = `${attemptId}:${questionResultId}`
  const [fetched, setFetched] = useState<FetchedAnswerCrop | null>(null)
  const [failedKey, setFailedKey] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const ownedPage = useRef<FetchedAnswerCrop | null>(null)

  useEffect(() => {
    setFetched(null)
    setFailedKey(null)
    if (!enabled || !attemptId || !questionResultId) return
    let cancelled = false
    let page: FetchedAnswerCrop | null = null
    fetchBlobUrl(answerPagePath(attemptId, questionResultId))
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url)
          return
        }
        page = { key, url }
        ownedPage.current = page
        setFetched(page)
      })
      .catch(() => {
        if (!cancelled) setFailedKey(key)
      })
    return () => {
      cancelled = true
      if (page && ownedPage.current === page) {
        URL.revokeObjectURL(page.url)
        ownedPage.current = null
      }
    }
  }, [attemptId, questionResultId, enabled, key, attempt])

  const currentPage = enabled && fetched?.key === key ? fetched : null
  const url = currentPage?.url ?? null
  return {
    url,
    failed: enabled && url === null && failedKey === key,
    retry: () => { setFailedKey(null); setAttempt((count) => count + 1) },
    onDecodeError: () => {
      if (currentPage && ownedPage.current === currentPage) {
        URL.revokeObjectURL(currentPage.url)
        ownedPage.current = null
        setFetched((current) => current === currentPage ? null : current)
        setFailedKey(key)
      }
    },
  }
}
