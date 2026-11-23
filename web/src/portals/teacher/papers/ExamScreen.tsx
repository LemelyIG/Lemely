/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useNavigate, useParams } from "react-router-dom"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useClassExam } from "@/lib/hooks/useClassExams"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { ExamHeader } from "./components/ExamHeader"
import { RefreshNotice } from "./components/RefreshNotice"
import { ExamSummary } from "./ExamSummary"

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
 * One marked exam (route `classes/:classId/papers/:examKey`, frames X5, L_exam, R_exam). A failed
 * refresh keeps the loaded exam on screen under a notice instead of replacing marks with an error. A
 * failed first load says why (a 403, 404 or 422 for a class or exam that is not this teacher's reads
 * differently from a dropped connection) and leaves a way back to the class's papers.
 *
 * Task 11 wires the rest: the Summary and Heatmap switch (`view`), the open question and its answers
 * (`q`, `a`). Until then the screen draws neither the switch nor any control that opens answers, rather
 * than controls that do nothing. To restore them, read the three params with `useSearchParams`, pass
 * `viewSwitch` to ExamHeader and `selectedQuestion` with `onSelectQuestion` to ExamSummary.
 */
export function ExamScreen() {
  const { classId, examKey } = useParams<{ classId: string; examKey: string }>()
  const navigate = useNavigate()
  const query = useClassExam(classId, examKey)
  const refreshFailed = query.status === "error" && query.data !== undefined
  const displayQuery = refreshFailed ? { ...query, status: "success" as const } : query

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
      {(exam) => (
        <div className="grid gap-4">
          <ExamHeader exam={exam} />
          {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
          <ExamSummary exam={exam} />
        </div>
      )}
    </QueryState>
  )
}
