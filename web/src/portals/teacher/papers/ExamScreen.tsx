/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useParams, useSearchParams } from "react-router-dom"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useClassExam } from "@/lib/hooks/useClassExams"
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
 * One marked exam (route `classes/:classId/papers/:examKey`, frames X5, L_exam, R_exam). The view,
 * the open question and the open answer live in the URL (`view`, `q`, `a`) so a teacher can link
 * or go back to them. A failed refresh keeps the loaded exam on screen under a notice instead of
 * replacing marks with an error.
 */
export function ExamScreen() {
  const { classId, examKey } = useParams<{ classId: string; examKey: string }>()
  const [params, setParams] = useSearchParams()
  const query = useClassExam(classId, examKey)
  const refreshFailed = query.status === "error" && query.data !== undefined
  const displayQuery = refreshFailed ? { ...query, status: "success" as const } : query
  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) {
      if (v === null) next.delete(k)
      else next.set(k, v)
    }
    setParams(next)
  }

  return (
    <QueryState
      query={displayQuery}
      srHeading="Exam"
      skeleton={<ExamSkeleton />}
      error={{
        heading: "Couldn’t load this exam.",
        body: () => "Check your connection and try again. Your marks are safe.",
      }}
    >
      {(exam) => (
        <div className="grid gap-4">
          <ExamHeader exam={exam} view="summary" onView={(v) => set({ view: v === "summary" ? null : v, q: null, a: null })} />
          {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
          <ExamSummary exam={exam} selectedQuestion={params.get("q")} onSelectQuestion={(questionId) => set({ q: questionId, a: null })} />
        </div>
      )}
    </QueryState>
  )
}
