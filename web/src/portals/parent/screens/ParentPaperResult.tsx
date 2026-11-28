/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
/*
 * L11 · a parent reads one of their child's marked papers, read-only (user
 * decision: parents open their child's paper read-only). The body is the
 * student's own result body (`ResultBody`) in its read-only mode, so the two
 * can never drift; none of the student's actions is mounted here. No mascot on
 * parent screens.
 */
import type { ReactNode } from "react"
import { useNavigate, useParams } from "react-router-dom"
import { ListSkeleton, PanelSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { ErrorState, OfflineState } from "@/components/ui/state-views"
import { isOfflineFailure } from "@/lib/offlineFailure"
import { ApiError } from "@/lib/api"
import { useParentAttemptQuestions, useParentPaperResult } from "@/lib/hooks/useParentPaperApi"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { parentLoadFailureMessage } from "@/lib/parentOutcome"
import { subjectNameFor } from "@/lib/reference"
import type { QuestionResult, Result } from "@/lib/studentTypes"
import { ResultBody, useQuestionFilterParam } from "@/portals/student/screens/PaperResult"
import { parentOverviewPath } from "./model/parentPaths"
import { ParentPageHead } from "./shared/ParentPageHead"

/** Until the paper loads (or when it does not), the head names the page, as the shell bar does. */
export const PARENT_PAPER_FALLBACK_TITLE = "Paper result"

export function ParentPaperResult() {
  const { childId = "", paperId = "" } = useParams<{ childId: string; paperId: string }>()
  const navigate = useNavigate()
  const query = useParentPaperResult(childId, paperId)
  const { data: reference } = useReference()
  const code = query.data?.code.split("/")[0]
  const title = code ? subjectNameFor(reference, code) : PARENT_PAPER_FALLBACK_TITLE

  return (
    <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6 xl:max-w-none">
      <ParentPageHead title={title} repeatsTitle />
      {query.isPending && query.fetchStatus === "paused" ? (
        <OfflineState heading="Reconnect to view this paper" body="The paper will load when you’re back online." />
      ) : (
        <QueryState
          query={query}
          skeleton={
            <>
              <PanelSkeleton bodyClassName="h-40" />
              <ListSkeleton rows={5} />
            </>
          }
          error={{
            heading: "We couldn’t load this paper",
            body: parentLoadFailureMessage,
            secondaryAction: { label: "Back to overview", onClick: () => navigate(parentOverviewPath(childId)) },
          }}
        >
          {(result) => <PaperBody childId={childId} result={result} />}
        </QueryState>
      )}
    </div>
  )
}

/** Its own component so the questions hook runs unconditionally inside the render prop. */
function PaperBody({ childId, result }: { childId: string; result: Result }) {
  const [filter, setFilter] = useQuestionFilterParam()
  const questions = useParentAttemptQuestions(childId, result.attemptId ?? null)
  let rows: QuestionResult[] | undefined
  let fallback: ReactNode = null
  if (!result.attemptId) {
    // Nothing kept question by question for this record: the honest empty list.
    rows = []
  } else if ((questions.isPending && questions.fetchStatus === "paused") || isOfflineFailure(questions.error)) {
    fallback = (
      <OfflineState
        compact
        heading="Reconnect to view the questions"
        body="The recorded mark is still available above."
        action={{ label: "Try again", onClick: () => void questions.refetch() }}
      />
    )
  } else if (questions.isPending) {
    fallback = <ListSkeleton rows={5} />
  } else if (questions.isError && !(questions.error instanceof ApiError && questions.error.status === 404)) {
    fallback = (
      <ErrorState
        compact
        heading="We couldn’t load the questions"
        body={parentLoadFailureMessage(questions.error)}
        action={{ label: "Try again", onClick: () => void questions.refetch() }}
      />
    )
  } else {
    // A 404 is the server withholding detail it cannot stand behind: the same empty list.
    rows = questions.data ?? []
  }
  return (
    <ResultBody
      result={result}
      questions={rows}
      questionsFallback={fallback}
      readOnly
      voice="parent"
      filter={filter}
      onFilterChange={setFilter}
    />
  )
}
