/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
/* Student detail, teacher view (L8 redesign of T-05). The shared tutor view lives in ./student/StudentDetailView. */
import { useState } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"
import { useActingTeacher } from "@/components/acting/acting-state"
import { BackControl } from "@/components/ui/back-control"
import { EmptyState } from "@/components/ui/state-views"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { buttonVariants } from "@/components/ui/button"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { useAcknowledgeAtRisk, useStudentDetail } from "@/lib/hooks/useTeacherApi"
import { teacherLoadFailureMessage, teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { refreshGate } from "../papers/components/refreshGate"
import { RefreshNotice } from "../papers/components/RefreshNotice"
import {
  engagement,
  headerSub,
  paperRows,
  riskModel,
  studentDetailState,
  subjectRows,
  trendFor,
  weakTopics,
} from "../papers/studentDetailViewModel"
import { PaperRows } from "./student/PaperRows"
import { RiskBanner, type RiskFlagModel } from "./student/RiskBanner"
import { StudentFirstRun } from "./student/StudentFirstRun"
import { StudentHeader } from "./student/StudentHeader"
import { teacherDates } from "./student/teacherDates"
import { TrendCard } from "./student/TrendCard"
import { WeakTopics } from "./student/WeakTopics"

export { StudentDetailView, type StudentDetailDates, type StudentDetailViewProps } from "./student/StudentDetailView"

const month = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short" })

function Skeleton() {
  return (
    <div className="grid gap-4" aria-busy="true">
      <SkeletonBlock className="h-14 w-[320px] max-w-full rounded-full" />
      <SkeletonBlock className="h-[200px] rounded-card" />
      <div className="grid gap-[22px] xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        <SkeletonBlock className="h-[220px] rounded-card" />
        <SkeletonBlock className="h-[220px] rounded-card" />
      </div>
    </div>
  )
}

/** The banner with its acknowledge call: the banner draws, this owns the mutation and its failure message. */
function StudentRisk({ studentId, flags }: { studentId: string; flags: RiskFlagModel[] }) {
  const { can } = useActingTeacher()
  const ack = useAcknowledgeAtRisk(studentId)
  const [error, setError] = useState<string | null>(null)
  return (
    <RiskBanner
      flags={flags}
      error={error}
      pendingReason={ack.isPending ? (ack.variables?.reason ?? null) : null}
      onAcknowledge={can("manage_students") ? (reason) => {
        setError(null)
        ack.mutate({ reason }, { onError: (e) => setError(teacherMutationFailureMessage(e)) })
      } : undefined}
    />
  )
}

export function StudentDetail() {
  const { studentId } = useParams<{ studentId: string }>()
  const navigate = useNavigate()
  const query = useStudentDetail(studentId)
  const { data: reference } = useReference()
  const { refreshFailed, displayQuery } = refreshGate(query)
  return (
    <div className="grid min-w-0 gap-4">
      <BackControl fallback="/teacher" className="md:hidden native:hidden -ms-3 min-h-11 justify-self-start" />
      {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
      <QueryState
        query={displayQuery}
        srHeading="Student detail"
        skeleton={<Skeleton />}
        idle={
          <EmptyState
            heading="No student selected"
            body="Choose a student from a class roster or the at-risk list to see their detail."
            action={{ label: "Go back", onClick: () => navigate(-1) }}
          />
        }
        error={{
          heading: "Couldn't load this student",
          body: teacherLoadFailureMessage,
          secondaryAction: { label: "Go back", onClick: () => navigate(-1) },
        }}
      >
        {(s) => {
          const state = studentDetailState(s)
          const risk = riskModel(s)
          const first = s.displayName.split(/\s+/)[0] ?? s.displayName
          const sub = headerSub(s, teacherDates.activeSummary(s.engagement.lastActiveAt))
          if (state === "empty") {
            return (
              <>
                <StudentHeader name={s.displayName} sub={sub} showAssign={false} />
                {risk ? <StudentRisk key={s.studentId} studentId={s.studentId} flags={risk.flags} /> : null}
                <StudentFirstRun name={s.displayName} />
              </>
            )
          }
          const rows = paperRows(s, teacherDates.recorded)
          const eng = engagement(s, teacherDates.lastActive(s.engagement.lastActiveAt))
          return (
            <>
              <StudentHeader name={s.displayName} sub={sub} showAssign />
              {risk ? <StudentRisk key={s.studentId} studentId={s.studentId} flags={risk.flags} /> : null}
              <TrendCard
                subjects={subjectRows(s, reference?.targetGradeVocabularies)}
                trendFor={(code) => trendFor(s, code)}
                monthLabel={month}
                dateLabel={teacherDates.tableDate}
                sparseName={state === "sparse" ? `${first}’s` : undefined}
              />
              <div className="grid min-h-0 gap-[22px] xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
                <WeakTopics
                  items={weakTopics(s, state === "sparse" ? 1 : 3)}
                  hint={state === "sparse" ? "Weak topics firm up after 2 or 3 papers. One paper can be a bad day." : undefined}
                />
                <PaperRows
                  rows={rows}
                  action={(row) => row.attemptId ? <Link to={`/teacher/students/${s.studentId}/papers/${row.attemptId}`} className="inline-flex min-h-11 items-center rounded-button px-3 text-sm font-bold shadow-[inset_0_0_0_1.5px_var(--color-outline)]">Open</Link> : null}
                  footer={
                    state === "sparse" ? (
                      <Link
                        to="/teacher/grading"
                        className={cn(
                          buttonVariants({ size: "sm", variant: "secondary" }),
                          "justify-self-start border-0 bg-primary-container text-on-primary-container",
                        )}
                      >
                        Mark another paper
                      </Link>
                    ) : (
                      <div className="flex flex-wrap gap-x-[22px] gap-y-3 pt-2 shadow-[0_-1px_0_var(--color-outline-variant)]">
                        {eng.map((e) => (
                          <div key={e.label} className="font-mono text-xs font-semibold text-on-surface-variant">
                            <b className="mb-0.5 block font-display text-2xl leading-none font-extrabold tabular-nums text-primary">{e.value}</b>
                            {e.label}
                          </div>
                        ))}
                      </div>
                    )
                  }
                />
              </div>
            </>
          )
        }}
      </QueryState>
    </div>
  )
}
