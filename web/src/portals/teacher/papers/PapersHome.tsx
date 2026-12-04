/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { Link, Navigate } from "react-router-dom"
import { PageHeading } from "@/components/ui/page-heading"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useTeacherClasses } from "@/lib/hooks/useTeacherApi"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { RefreshNotice } from "./components/RefreshNotice"

/**
 * The Papers entry (decision D2): no classes sends the teacher to set one up, one class goes
 * straight to its exams, several classes get a tile each in the same language as the exam tiles.
 * The visible h1 sits outside QueryState, so the loading and error states add no second heading.
 */
export function PapersHome() {
  const query = useTeacherClasses()
  const refreshFailed = query.status === "error" && query.data !== undefined
  const displayQuery = refreshFailed ? { ...query, status: "success" as const } : query
  return (
    <div className="grid gap-[18px]">
      <PageHeading repeatsTitle className="text-3xl leading-[1.1] font-extrabold tracking-[-0.02em]">
        Papers
      </PageHeading>
      {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
      <QueryState
        query={displayQuery}
        skeleton={
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3" aria-busy="true">
            {[0, 1, 2].map((i) => (
              <SkeletonBlock key={i} className="h-[120px] rounded-tile" />
            ))}
          </div>
        }
        error={{ heading: "Couldn't load your classes", body: teacherLoadFailureMessage }}
      >
        {({ classes }) => {
          if (classes.length === 0) return <Navigate to="/teacher/first-class" replace />
          if (classes.length === 1) return <Navigate to={`/teacher/classes/${classes[0].id}/papers`} replace />
          return (
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
              {classes.map((c) => (
                <Link
                  key={c.id}
                  to={`/teacher/classes/${c.id}/papers`}
                  className="grid min-w-0 gap-2 rounded-tile bg-surface-container-lowest p-[18px] text-on-surface shadow-[inset_0_0_0_1px_var(--color-outline-variant)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-transform motion-safe:duration-150 [@media(hover:hover)]:hover:-translate-y-0.5"
                >
                  <b className="truncate text-xl font-extrabold tracking-[-0.01em]">{c.label}</b>
                  <span className="font-mono text-xs font-semibold text-on-surface-variant">
                    {c.subjectName ?? c.subjectCode ?? "No subject"} · {c.studentCount} {c.studentCount === 1 ? "student" : "students"}
                  </span>
                  <span className="flex flex-wrap items-baseline gap-x-2.5">
                    <span className="font-display text-numeral-lg leading-none font-extrabold tracking-[-0.02em] tabular-nums text-primary">
                      {c.average == null ? "–" : Math.round(c.average)}
                      <span className="text-xl text-on-surface-variant">{c.average == null ? "" : "%"}</span>
                    </span>
                    <span className="font-mono text-dense-sm font-semibold text-on-surface-variant">
                      {c.average == null ? "no marks yet" : "average mark"}
                    </span>
                  </span>
                </Link>
              ))}
            </div>
          )
        }}
      </QueryState>
    </div>
  )
}
