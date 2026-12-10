/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useState } from "react"
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom"
import { useToast } from "@/components/ui/toast"
import { ApiError } from "@/lib/api"
import { usePaperResult } from "@/lib/hooks/usePaperResultApi"
import { useResult } from "@/lib/hooks/useStudentApi"
import { shareResult } from "@/lib/share"
import type { PaperResult as PaperResultData } from "@/lib/paperResultTypes"
import type { QuestionResult, Result } from "@/lib/studentTypes"
import { PaperResultBody } from "./result/PaperResultBody"
import { ResultError, ResultNotFound, ResultSkeleton } from "./result/ResultStates"
import { headerOnlyResult } from "./result/resultModel"
import { canRememberReveal, hasRevealed, markRevealed, shouldReveal } from "./result/revealChoreography"

/*
 * S1 paper result (lane L7). Two sources, as before:
 *   - live: `location.state` from CorrectPaper right after marking (justMarked);
 *   - history: `GET /student/result/{paperId}` for the attempt id. `paperId` is an attempt id
 *     (a finished marking run opens by it) or a history index (older links).
 * Either way the page itself comes from `GET /api/attempts/{attemptId}/result`.
 * The hold-to-reveal plays only on proof the student has not seen this mark:
 * straight off marking, or the first open of the attempt on this device.
 */

type LiveResult = Result & { questions: QuestionResult[] }

function isLiveResult(state: unknown): state is LiveResult {
  return !!state && typeof state === "object" && "questions" in state
}

const is404 = (err: unknown) => err instanceof ApiError && err.status === 404

/* Keyed by paper: opening another paper never inherits the last one's reveal or docked state. */
export function PaperResult() {
  const { paperId } = useParams<{ paperId: string }>()
  return <PaperResultScreen key={paperId} />
}

function PaperResultScreen() {
  const { paperId } = useParams<{ paperId: string }>()
  const location = useLocation()
  const navigate = useNavigate()
  const { toast } = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const live = isLiveResult(location.state) ? location.state : null
  const history = useResult(live ? "" : (paperId ?? ""))
  const header: Result | undefined = live ?? history.data
  const attemptId = header?.attemptId ?? null
  const query = usePaperResult(attemptId)
  const [revealing, setRevealing] = useState<boolean | null>(null)
  const [docked, setDocked] = useState(false)
  const expanded = searchParams.get("q") === "all"

  useEffect(() => {
    if (revealing !== null || !query.data || !attemptId) return
    setRevealing(shouldReveal({ justMarked: !!live, seen: hasRevealed(attemptId), canRemember: canRememberReveal() }))
  }, [query.data, attemptId, live, revealing])

  const back = () => navigate("/student")
  const shareHandler = (res: PaperResultData) =>
    !live && paperId
      ? () =>
          void shareResult(
            {
              url: `${window.location.origin}/student/result/${paperId}`,
              title: `${res.subjectCode ?? ""} result`.trim(),
              text: `${res.awardedMarks}/${res.maxMarks}${res.grade ? `, ${res.grade}` : ""}`,
            },
            { toast: (msg) => toast({ title: msg }) },
          )
      : undefined

  if (!live && history.isError) {
    return is404(history.error) ? (
      <ResultNotFound onCorrect={() => navigate("/student/correct")} onBack={back} />
    ) : (
      <ResultError error={history.error} onRetry={() => void history.refetch()} onBack={back} />
    )
  }
  if (!header) return <ResultSkeleton />

  // K4/K5: no attempt id (file store), or the result read 404s on a record we know exists.
  if (!attemptId || (query.isError && is404(query.error))) {
    const res = headerOnlyResult(header)
    return (
      <PaperResultBody
        key={res.attemptId}
        result={res}
        shareHandler={shareHandler(res)}
        revealing={false}
        docked={false}
        onDocked={() => undefined}
        expanded={false}
        onExpand={() => undefined}
      />
    )
  }
  if (query.isError) return <ResultError error={query.error} onRetry={() => void query.refetch()} onBack={back} />
  if (!query.data || revealing === null) return <ResultSkeleton />

  return (
    <PaperResultBody
      key={query.data.attemptId}
      result={query.data}
      shareHandler={shareHandler(query.data)}
      deleteAttemptId={attemptId}
      revealing={revealing}
      docked={docked}
      onDocked={() => {
        markRevealed(attemptId)
        setRevealing(false)
        setDocked(true)
      }}
      expanded={expanded}
      onExpand={() =>
        // Keep the live state: a replace that drops it turns a just-marked page into a history page.
        setSearchParams(
          (prev) => {
            const next = new URLSearchParams(prev)
            next.set("q", "all")
            return next
          },
          { replace: true, state: location.state },
        )
      }
    />
  )
}
