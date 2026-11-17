/* L3 practice run route: start screen, then the run. Replaces the QuizTaker wrapper. */
import { useMemo, useState } from "react"
import { Navigate, useLocation, useNavigate, useParams } from "react-router-dom"
import { usePracticeRun } from "@/lib/hooks/usePracticeRunApi"
import { useSubjectName } from "@/lib/hooks/useReferenceApi"
import { answerCacheKey, readCachedAnswers } from "@/components/quiz/quizTakerData"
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
  if (query.isPending) return <RunSkeleton />
  if (query.isError) return <RunError copy={runErrorCopy(query.error)} onRetry={() => void query.refetch()} onBack={back} />

  const run = query.data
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
