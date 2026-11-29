/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useNavigate, useParams } from "react-router-dom"
import { EmptyState } from "@/components/ui/state-views"
import { ApiError } from "@/lib/api"
import { usePaperResult } from "@/lib/hooks/usePaperResultApi"
import { PaperResultBody } from "@/portals/student/screens/result/PaperResultBody"
import { ResultError, ResultSkeleton } from "@/portals/student/screens/result/ResultStates"

/* Lane L7: a linked child's marked paper, read-only. The server scopes it to the parent link. */
export function ChildPaperResult() {
  const { childId, attemptId } = useParams<{ childId: string; attemptId: string }>()
  const navigate = useNavigate()
  const query = usePaperResult(attemptId)
  const back = () => navigate(`/parent/children/${childId}`)

  if (query.isError) {
    return query.error instanceof ApiError && query.error.status === 404 ? (
      <EmptyState
        heading="This paper isn't available"
        body="It may have been deleted, or it belongs to a child you're not linked to."
        action={{ label: "Back to progress", onClick: back }}
      />
    ) : (
      <ResultError parent error={query.error} onRetry={() => void query.refetch()} onBack={back} />
    )
  }
  if (!query.data) return <ResultSkeleton parent />
  return (
    <PaperResultBody
      result={query.data}
      revealing={false}
      docked={false}
      onDocked={() => undefined}
      expanded
      onExpand={() => undefined}
    />
  )
}
