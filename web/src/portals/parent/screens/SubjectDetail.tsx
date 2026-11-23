/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V3 */
/*
 * L11 · Parent subject (SB, `.impeccable/mocks/student-r2/parent-final.html`
 * frames FA, FS1, FZ1, FN1, FL1, FE1, FDK). Read-only: no mutation exists for
 * any parent route. Every decision lives in `model/subjectModel.ts`.
 */
import { Link, useParams } from "react-router-dom"
import { QueryState } from "@/components/ui/query-state"
import { parentLoadFailureMessage } from "@/lib/parentOutcome"
import { useChildSubject, useChildren } from "@/lib/hooks/useParentApi"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { subjectIdentifier } from "@/lib/subjectIdentifier"
import { parentOverviewPath } from "./model/parentPaths"
import { nothingWeakCopy, subjectState, subjectTopicRows, summaryLine } from "./model/subjectModel"
import { ParentPageHead } from "./shared/ParentPageHead"
import { MarksPerPaper } from "./subject/MarksPerPaper"
import { PapersDone } from "./subject/PapersDone"
import { SubjectFirstRun, SubjectLoading } from "./subject/SubjectStates"
import { SubjectSummary } from "./subject/SubjectSummary"
import { TopicsCosting } from "./subject/TopicsCosting"

export function SubjectDetail() {
  const { childId = "", code = "" } = useParams<{ childId: string; code: string }>()
  const query = useChildSubject(childId, code)
  const { data: children } = useChildren()
  const { data: reference } = useReference()
  const child = children?.children.find((c) => c.childId === childId)

  const ident = subjectIdentifier(
    reference?.qualificationLevels,
    query.data?.subjectName ?? code,
    code,
    query.data?.qualificationLevel ?? null,
  )
  const state = subjectState(query, {
    childName: child?.displayName ?? "Your child",
    childKnown: child !== undefined,
    subjectName: query.data?.subjectName ? ident.primary : "this subject",
  })

  return (
    <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6 xl:max-w-none">
      <ParentPageHead title={ident.primary} sub={ident.secondary || undefined} repeatsTitle />
      {state.kind === "first-run" ? <SubjectFirstRun childName={state.childName} subjectName={state.subjectName} /> : (
        <>
          {state.kind === "error" ? <h2 className="sr-only">{state.heading}</h2> : null}
          <QueryState query={query} skeleton={<SubjectLoading label={ident.primary} />} error={{ heading: "We couldn’t load this subject", body: parentLoadFailureMessage }}>
            {(detail) => (
        <div className="flex flex-col gap-6 xl:grid xl:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)] xl:items-start xl:gap-12">
          <div className="flex flex-col gap-6">
            <SubjectSummary line={summaryLine(detail)} />
            <MarksPerPaper detail={detail} subjectName={ident.primary} />
          </div>
          <div className="flex flex-col gap-6">
            <TopicsCosting
              rows={subjectTopicRows(detail)}
              childId={childId}
              subjectCode={code}
              emptyCopy={nothingWeakCopy(ident.primary)}
            />
            <PapersDone detail={detail} />
          </div>
        </div>
            )}
          </QueryState>
          {state.kind === "error" ? (
            <Link to={parentOverviewPath(childId)} className="inline-flex min-h-11 items-center self-center px-3.5 text-sm font-semibold text-on-surface-variant">
              All subjects
            </Link>
          ) : null}
        </>
      )}
    </div>
  )
}
