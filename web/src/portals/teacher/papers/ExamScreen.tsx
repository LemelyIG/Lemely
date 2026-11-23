/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useRef } from "react"
import { useNavigate, useParams, useSearchParams } from "react-router-dom"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useClassExam } from "@/lib/hooks/useClassExams"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { type Opener, restoreOpenerFocus } from "./components/answersFocus"
import { ExamHeader } from "./components/ExamHeader"
import { RefreshNotice } from "./components/RefreshNotice"
import { refreshGate } from "./components/refreshGate"
import { examActions, examLocation } from "./examLocation"
import { ExamHeatmap } from "./ExamHeatmap"
import { ExamSummary } from "./ExamSummary"
import { QuestionAnswers } from "./QuestionAnswers"

function ExamSkeleton() {
  return (
    <div className="grid max-w-[1000px] gap-[22px]" aria-busy="true">
      <SkeletonBlock className="h-[34px] w-[360px] max-w-full" />
      <SkeletonBlock className="h-[62px] rounded-[18px]" />
      <SkeletonBlock className="h-[120px] rounded-[20px]" />
      <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
        {[0, 1, 2].map((i) => (
          <SkeletonBlock key={i} className="h-[120px] rounded-[20px]" />
        ))}
      </div>
    </div>
  )
}

/**
 * One marked exam (route `classes/:classId/papers/:examKey`, frames X5, X6, F_X7, L_exam, R_exam). The URL
 * decides what shows: `view` is Summary or Heatmap, `q` opens one question's answers, `a` one answer (a
 * heatmap cell sets both and keeps the grid beside it). `examLocation` checks every value against the loaded
 * exam, so a bad one falls back to the summary. The phone has no heatmap switch, so a heatmap link shows the
 * summary there; the heatmap pane is the md-and-up one.
 *
 * A failed refresh keeps the loaded exam on screen under a notice instead of replacing marks with an error. A
 * failed first load says why (a 403, 404 or 422 for a class or exam that is not this teacher's reads
 * differently from a dropped connection) and leaves a way back to the class's papers.
 *
 * Focus: opening answers swaps the pane the opener lived in, so once `q` clears, focus goes back to the control
 * that opened them (remembered in a ref, found again by `data-opener`) instead of falling to the page.
 */
export function ExamScreen() {
  const { classId, examKey } = useParams<{ classId: string; examKey: string }>()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const query = useClassExam(classId, examKey)
  const { refreshFailed, displayQuery } = refreshGate(query)
  const bodyRef = useRef<HTMLDivElement>(null)
  const opener = useRef<Opener | null>(null)
  const questionParam = params.get("q")

  useEffect(() => {
    if (questionParam === null && opener.current) {
      if (document.activeElement === document.body) restoreOpenerFocus(bodyRef.current, opener.current)
      opener.current = null
    }
  }, [questionParam])

  return (
    <QueryState
      query={displayQuery}
      srHeading="Exam"
      skeleton={<ExamSkeleton />}
      error={{
        heading: "Couldn’t load this exam.",
        body: teacherLoadFailureMessage,
        // A class, exam or key that is not this teacher's fails the same way on every retry.
        secondaryAction: { label: "Back to papers", onClick: () => navigate(`/teacher/classes/${classId}/papers`) },
      }}
    >
      {(exam) => {
        const location = examLocation(params, exam)
        const actions = examActions({
          params,
          location,
          setParams,
          remember: (next) => {
            opener.current = next
          },
        })
        const selected = location.questionId !== null && location.attemptId !== null ? { attemptId: location.attemptId, questionId: location.questionId } : null
        const summary = (
          <ExamSummary exam={exam} selectedQuestion={location.questionId} onSelectQuestion={actions.onSelectQuestion} />
        )
        const answers = (
          <QuestionAnswers
            exam={exam}
            questionId={location.questionId ?? ""}
            attemptId={location.attemptId}
            backLabel={location.view === "heatmap" ? "Heatmap" : "Summary"}
            onSelectAnswer={actions.onSelectAnswer}
            onClose={actions.onClose}
          />
        )
        const heatmap = (
          <ExamHeatmap
            exam={exam}
            selected={selected}
            onSelectCell={actions.onSelectCell}
            onSelectQuestion={actions.onSelectQuestion}
            onClose={actions.onClose}
          />
        )
        return (
          <div ref={bodyRef} className="grid gap-4">
            <ExamHeader exam={exam} viewSwitch={{ view: location.view, onView: actions.onView }} />
            {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
            {location.pane === "answers" ? (
              answers
            ) : location.pane === "heatmap-answer" ? (
              <>
                <div data-pane="heatmap" className="max-md:hidden">
                  {heatmap}
                </div>
                <div data-pane="phone" className="md:hidden">
                  {answers}
                </div>
              </>
            ) : location.pane === "heatmap" ? (
              <>
                <div data-pane="heatmap" className="max-md:hidden">
                  {heatmap}
                </div>
                <div data-pane="phone" className="md:hidden">
                  {summary}
                </div>
              </>
            ) : (
              summary
            )}
          </div>
        )
      }}
    </QueryState>
  )
}
