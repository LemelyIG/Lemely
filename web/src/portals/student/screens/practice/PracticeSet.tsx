/* Hallmark · pre-emit critique: P4 H3 E4 S3 R5 V3 */
/* L3 practice run route: start screen, then the run. Replaces the QuizTaker wrapper. */
import { useMemo, useState } from "react"
import { Navigate, useLocation, useNavigate, useParams } from "react-router-dom"
import { QueryState } from "@/components/ui/query-state"
import { usePracticeRun } from "@/lib/hooks/usePracticeRunApi"
import { useSubjectName } from "@/lib/hooks/useReferenceApi"
import { isOfflineFailure } from "@/lib/offlineFailure"
import { answerCacheKey, readCachedAnswers } from "@/components/quiz/quizTakerData"
import type { PracticeRun as PracticeRunData } from "@/lib/practiceRunTypes"
import { keepCachedContent } from "./cachedQuery"
import { PracticeStart } from "./run/PracticeStart"
import { PracticeRun } from "./run/PracticeRun"
import { RunError, RunSkeleton } from "./run/RunStates"
import { EMPTY_SET_COPY, PRACTICE_HOME, runErrorCopy, runRedirect, shouldShowStart } from "./run/practiceRunModel"

export function PracticeSet() {
  const navigate = useNavigate()
  const location = useLocation()
  const { assignmentId = "" } = useParams<{ assignmentId: string }>()
  const query = usePracticeRun(assignmentId)
  const subjectName = useSubjectName(query.data?.subjectCode ?? "")
  const [started, setStarted] = useState(false)
  const cached = useMemo(() => {
    try {
      return readCachedAnswers(window.localStorage, answerCacheKey(assignmentId))
    } catch {
      return null
    }
  }, [assignmentId])
  const back = () => navigate(PRACTICE_HOME)

  if (!assignmentId) {
    return <RunError copy={{ title: "We couldn't find this set", body: "Start a new one from the Practice tab.", retry: false }} onBack={back} />
  }
  // A first load that fails with nothing cached gets the approved ER frame (sad Binny, Close, a
  // full-width retry when one can help). 403 and 404 are final, so they get no retry. A dropped
  // connection stays with QueryState's offline view.
  const failure = query.isError && query.data === undefined ? runErrorCopy(query.error) : null
  if (failure && (!failure.retry || !isOfflineFailure(query.error))) {
    return <RunError copy={failure} onRetry={failure.retry ? () => void query.refetch() : undefined} onBack={back} />
  }

  function renderRun(run: PracticeRunData) {
    if (runRedirect(run) === "result") return <Navigate to={`/student/practice/result/${assignmentId}`} replace />
    if (run.questions.length === 0) return <RunError copy={EMPTY_SET_COPY} onBack={back} />
    if (!started && shouldShowStart(run, cached)) {
      return (
        <PracticeStart
          run={run}
          subjectName={subjectName}
          onStart={() => setStarted(true)}
          onPrint={() => navigate(`/student/practice/print/${assignmentId}`)}
          onClose={() => (location.key === "default" ? navigate(PRACTICE_HOME) : navigate(-1))}
        />
      )
    }
    return <PracticeRun run={run} />
  }

  // `keepCachedContent`: an invalidation that fails mid-run must not blank a set the student is
  // halfway through. Their answers are already in the reducer and the local cache.
  return (
    <QueryState
      query={keepCachedContent(query)}
      srHeading="Practice set"
      skeleton={<RunSkeleton />}
      error={{
        heading: "We couldn't load this set",
        body: (error) => runErrorCopy(error).body,
        secondaryAction: { label: "Back to Practice", onClick: back },
      }}
    >
      {renderRun}
    </QueryState>
  )
}
