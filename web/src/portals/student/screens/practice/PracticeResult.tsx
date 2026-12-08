/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
// web/src/portals/student/screens/practice/PracticeResult.tsx
/* L3 result screen. Every decision is in practiceResultModel.ts. */
import { useState } from "react"
import { useLocation, useNavigate, useParams } from "react-router-dom"
import { X } from "@phosphor-icons/react"
import { Binny } from "@/components/redesign"
import { CountUp } from "@/components/ui/celebration"
import { PageHeading } from "@/components/ui/page-heading"
import { QueryState } from "@/components/ui/query-state"
import { useToast } from "@/components/ui/toast"
import { useCreatePractice, usePracticeResult } from "@/lib/hooks/usePracticeApi"
import { usePracticeSummary } from "@/lib/hooks/usePracticeRunApi"
import { useSubjectName } from "@/lib/hooks/useReferenceApi"
import { studentLoadFailureMessage } from "@/lib/studentOutcome"
import type { PracticeFilterSet, PracticeResult as PracticeResultData } from "@/lib/practiceTypes"
import { keepCachedContent } from "./cachedQuery"
import { keepTogether } from "./run/keepTogether"
import { useFitViewport } from "./run/useFitViewport"
import { practiceResultScreen } from "./result/practiceResultModel"
import { MasteryBar } from "./result/MasteryBar"
import { ResultGains } from "./result/ResultGains"
import { AnswerRows } from "./result/AnswerRows"
import { AnswerSheet } from "./result/AnswerSheet"
import { ResultMarking, ResultMessage, ResultSkeleton } from "./result/ResultStates"
import "./run/practiceRun.css"

function isJustSubmitted(state: unknown): boolean {
  return typeof state === "object" && state !== null && (state as { justSubmitted?: unknown }).justSubmitted === true
}

export function PracticeResult() {
  const navigate = useNavigate()
  const location = useLocation()
  const { toast } = useToast()
  const justSubmitted = isJustSubmitted(location.state)
  const { assignmentId = "" } = useParams<{ assignmentId: string }>()
  const query = usePracticeResult(assignmentId)
  const summary = usePracticeSummary(assignmentId, query.data?.marked === true)
  const subjectName = useSubjectName(query.data?.subjectCode ?? "")
  const create = useCreatePractice()
  const [openRef, setOpenRef] = useState<string | null>(null)
  const fit = useFitViewport<HTMLDivElement>()

  if (!assignmentId) {
    return <ResultMessage title="No practice set selected" body="This link is missing which practice set to show." back="Back to dashboard" onBack={() => navigate("/student")} />
  }

  function startSet(request: PracticeFilterSet) {
    create.mutate(request, {
      onSuccess: (created) => navigate(`/student/practice/set/${created.assignmentId}`),
      onError: () => {
        toast({ variant: "error", title: "Couldn't make the set" })
        navigate(`/student/practice/${request.subjectCode}`)
      },
    })
  }

  function renderResult(result: PracticeResultData) {
    const view = practiceResultScreen(result, summary.data, subjectName, summary.isError)
    if (view.kind === "not_submitted") {
      return <ResultMessage title="This set isn't finished" body={`Finish your ${subjectName} practice set to see how you did.`} action="Continue the set" onAction={() => navigate(`/student/practice/set/${assignmentId}`)} back="Back to dashboard" onBack={() => navigate("/student")} />
    }
    if (view.kind === "marking") return <ResultMarking onLater={() => navigate("/student")} />

    return (
      <div ref={fit} className="relative isolate mx-auto flex w-full max-w-[640px] flex-col gap-[18px] px-5 pb-[26px] pt-4 before:pointer-events-none before:absolute before:inset-0 before:-z-10 before:bg-[linear-gradient(180deg,transparent,var(--md-success-container)_16%,var(--md-surface)_55%)] before:[mask-image:linear-gradient(90deg,transparent,#000_14%,#000_86%,transparent)] before:content-[''] sidebar:px-0 sidebar:pt-6 sidebar:before:hidden">
        <button type="button" aria-label="Close" onClick={() => navigate("/student")} className="grid size-11 place-items-center rounded-[14px] bg-primary-container text-primary">
          <X size={20} aria-hidden />
        </button>
        <div className="grid justify-items-center gap-1.5">
          <Binny mood={view.hero.mood} size={104} motion="hop" aria-hidden />
          <PageHeading repeatsTitle={false} className="m-0 text-center font-display text-[34px] font-extrabold leading-[1.05] tracking-[-0.03em] text-primary">{view.hero.title}</PageHeading>
          <p className="m-0 text-center font-sans text-[14px] font-medium text-on-surface-variant">
            You scored <span className="font-mono">{justSubmitted ? <CountUp value={view.hero.awarded} from={0} /> : view.hero.awarded}</span> of <span className="font-mono">{view.hero.max}</span>
            {keepTogether(view.hero.sub.slice(view.hero.sub.indexOf(" on ")))}
          </p>
        </div>
        {summary.isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2 text-on-surface-variant">
            <p role="status">Couldn't load your practice summary.</p>
            <button type="button" disabled={summary.isFetching} onClick={() => void summary.refetch()} className="min-h-11 px-3 font-semibold text-primary disabled:opacity-60">
              Retry summary
            </button>
          </div>
        ) : null}
        {view.gains ? <ResultGains gains={view.gains} justSubmitted={justSubmitted} /> : null}
        {view.mastery ? <MasteryBar view={view.mastery} /> : null}
        <AnswerRows rows={view.answers} onOpen={setOpenRef} />
        {/* Leave room to scroll past the raised Scan tab, including when Tab scrolls a button into view. */}
        <div className="mt-auto grid gap-3 max-sidebar:mb-5 max-sidebar:[&>button]:scroll-mb-[calc(var(--native-tabbar-h,var(--bottom-nav-height))+env(safe-area-inset-bottom)+var(--space-5))]">
          <button
            type="button"
            disabled={create.isPending}
            onClick={() => (view.primary.type === "create" ? startSet(view.primary.request) : navigate(view.primary.to))}
            className="min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary shadow-[0_14px_24px_-16px_oklch(0.3_0.07_242/0.7)] disabled:opacity-60"
          >
            {view.primary.label}
          </button>
          {view.again ? (
            <button type="button" disabled={create.isPending} onClick={() => startSet(view.again!.request)} className="min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant disabled:opacity-60">
              {view.again.label}
            </button>
          ) : null}
        </div>
        <AnswerSheet assignmentId={assignmentId} questionRef={openRef} onClose={() => setOpenRef(null)} />
      </div>
    )
  }

  // `keepCachedContent`: the marking poll refetches every 4s, and a poll that drops must not
  // replace marks the student is already reading with a failure panel.
  return (
    <QueryState
      query={keepCachedContent(query)}
      srHeading="Practice result"
      skeleton={<ResultSkeleton />}
      error={{
        heading: "Couldn't load this practice set",
        body: studentLoadFailureMessage,
        secondaryAction: { label: "Back to dashboard", onClick: () => navigate("/student") },
      }}
    >
      {renderResult}
    </QueryState>
  )
}
