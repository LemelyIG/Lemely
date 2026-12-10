/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { ArrowCounterClockwise, Eye, PaperPlaneTilt, Trash } from "@phosphor-icons/react"
import { PermissionGate } from "@/components/acting/permission-gate"
import { EstimateRange } from "@/components/billing/estimate-range"
import type { LinkChooser } from "@/components/scan/LinkLine"
import { Button, buttonVariants } from "@/components/ui/button"
import { ProgressRing } from "@/components/ui/progress-ring"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { billingPaths } from "@/lib/billingPaths"
import { invalidateUsage } from "@/lib/hooks/useUsageApi"
import { usePaperDetail, useRegradePaper } from "@/lib/hooks/useTeacherApi"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import type { LinkActionKind, LinkProblem } from "@/lib/marking/viewModel"
import { useMeteredGate } from "@/lib/meteredGate"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { parseUsageBlock } from "@/lib/usageBlock"
import { cn } from "@/lib/utils"
import { BTN_MD, BTN_OUTLINED, BTN_SM, LinkNote, StatusChip, StepDot } from "./LedgerParts"
import {
  cardTitle,
  shortName,
  confidencePct,
  nextStep,
  personLine,
  primaryAction,
  openPath,
  stepStates,
  trackText,
  type CardAction,
  type LedgerPaper,
  type StepState,
} from "./markPapersViewModel"

/**
 * A paper's detail: who it is for, what to do next, the marks, the four steps, what was read off the scan,
 * and its actions. A side sheet on desktop, the whole screen on a phone.
 */
export function LedgerSheet({
  paper,
  chooser,
  problem,
  onLinkAction,
  onClose,
  onAction,
  onDelete,
  releasePending,
}: {
  paper: LedgerPaper | null
  problem?: LinkProblem
  chooser: LinkChooser | null
  onLinkAction: (kind: LinkActionKind) => void
  onClose: () => void
  onAction: (action: NonNullable<CardAction>) => void
  onDelete: (() => void) | null
  releasePending: boolean
}) {
  return (
    <Sheet open={paper !== null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <SheetContent
        side="right"
        data-testid="ledger-sheet"
        className="w-full gap-[18px] overflow-y-auto border-outline-variant bg-surface-container-lowest p-[18px] sm:w-[440px] sm:max-w-[440px]"
      >
        {paper && chooser ? (
          <SheetBody paper={paper} chooser={chooser} problem={problem} onLinkAction={onLinkAction} onAction={onAction} onDelete={onDelete} releasePending={releasePending} />
        ) : null}
      </SheetContent>
    </Sheet>
  )
}

function SheetBody({
  paper,
  chooser,
  problem,
  onLinkAction,
  onAction,
  onDelete,
  releasePending,
}: {
  paper: LedgerPaper
  problem?: LinkProblem
  chooser: LinkChooser
  onLinkAction: (kind: LinkActionKind) => void
  onAction: (action: NonNullable<CardAction>) => void
  onDelete: (() => void) | null
  releasePending: boolean
}) {
  const queryClient = useQueryClient()
  const detailQuery = usePaperDetail(paper.id)
  const detail = detailQuery.data
  const regrade = useRegradePaper()
  const regradeGate = useMeteredGate(detail?.error ? { action: "regrade", paperId: detail.id } : null)
  const teacherPaths = billingPaths({ role: "teacher" })
  if (detailQuery.isPending || detailQuery.isError || !detail) {
    return (
      <>
        <SheetTitle>{cardTitle(paper)}</SheetTitle>
        <SheetDescription>{detailQuery.isPending ? LEDGER_COPY.detailLoading : LEDGER_COPY.detailError}</SheetDescription>
        {detailQuery.isError ? (
          <Button className="justify-self-start" onClick={() => void detailQuery.refetch()} disabled={detailQuery.isFetching}>
            Try again
          </Button>
        ) : null}
      </>
    )
  }
  const action = primaryAction(paper)
  const destination = openPath(paper)
  const conf = confidencePct(paper)
  const hint = nextStep(paper)
  const total = detail.questions.length
  const needReview = Math.min(paper.openReviewQuestionCount, total)
  const fields = detail.metadata
  const title = cardTitle(paper)
  const named = personLine(paper).kind === "named"
  const name = shortName(paper)
  const sub = name && name !== title ? name : null
  const states = stepStates(paper)
  const hasMarks = paper.awardedMarks != null && paper.maxMarks != null
  const pct = hasMarks && paper.maxMarks ? Math.round(((paper.awardedMarks ?? 0) / paper.maxMarks) * 100) : 0
  const low = conf != null && conf < 75

  function stepNote(i: number, st: StepState): string | null {
    if (st === "failed") return LEDGER_COPY.stepNote.failed
    if (st === "idle") return LEDGER_COPY.stepNote.waiting
    if (st === "active") return trackText(paper)
    if (i === 0) return paper.pageCount ? LEDGER_COPY.stepNote.pages(paper.pageCount) : null
    if (i === 1) return LEDGER_COPY.stepNote.aligned
    if (i === 2) return total > 0 ? LEDGER_COPY.stepNote.marked(total) : null
    return conf != null ? LEDGER_COPY.stepNote.graded(conf, needReview) : null
  }

  return (
    <>
      <header className="grid gap-1.5 pe-10">
        <SheetTitle className="text-xl leading-[1.15] font-extrabold tracking-[-0.01em] text-on-surface">{title}</SheetTitle>
        <SheetDescription className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-dense font-medium text-on-surface-variant">
          {sub ? (
            <>
              <span className="min-w-0 truncate">{sub}</span>
              <span aria-hidden className="opacity-50">·</span>
            </>
          ) : null}
          <StatusChip paper={paper} />
        </SheetDescription>
      </header>

      <div className="grid gap-1 rounded-inner bg-surface-container px-3 py-2.5">
        {named ? <p className="text-md font-bold text-on-surface">{title}</p> : null}
        <LinkNote paper={paper} chooser={chooser} problem={problem} onAction={onLinkAction} />
      </div>

      {hint ? (
        <p
          className={cn(
            "flex items-start gap-2.5 text-dense text-pretty",
            paper.lifecycle === "review" && "rounded-inner bg-tertiary-container px-3 py-2.5 font-semibold text-on-tertiary-container",
            paper.lifecycle === "waiting" && "rounded-inner bg-primary-container px-3 py-2.5 font-semibold text-on-primary-container",
            paper.lifecycle === "released" && "font-medium text-on-surface-variant",
          )}
        >
          {paper.lifecycle === "review" ? <Eye size={16} weight="bold" aria-hidden className="mt-px flex-none" /> : null}
          {paper.lifecycle === "waiting" ? <PaperPlaneTilt size={16} weight="bold" aria-hidden className="mt-px flex-none" /> : null}
          {hint}
        </p>
      ) : null}

      {detail?.error ? (
        <section className="grid gap-2.5 rounded-inner bg-error-container px-3.5 py-3 text-on-error-container" role="alert">
          <p className="text-sm font-semibold">{detail.error}</p>
          <EstimateRange gate={regradeGate} audience="teacher" paths={teacherPaths} managedByName={null} headingLevel={2} />
          <PermissionGate permission="regrade">
            <Button
              variant="secondary"
              size="sm"
              className={cn(BTN_SM, "transition-colors justify-self-start border-current bg-transparent text-on-error-container hover:border-current hover:bg-transparent")}
              disabled={regrade.isPending || regradeGate.block !== null}
              onClick={() => regrade.mutate(detail.id, { onSuccess: () => invalidateUsage(queryClient), onError: (err) => void regradeGate.captureError(err) })}
            >
              <ArrowCounterClockwise size={14} weight="bold" aria-hidden />
              {regrade.isPending ? "Queueing…" : regradeGate.block !== null ? "Regrade unavailable" : "Try again"}
            </Button>
          </PermissionGate>
          {regrade.isError && !parseUsageBlock(regrade.error) ? (
            <p className="text-sm">Couldn't re-queue: {teacherMutationFailureMessage(regrade.error)}</p>
          ) : null}
        </section>
      ) : null}

      {hasMarks ? (
        <section aria-label={LEDGER_COPY.score.marks} className="flex items-center gap-5">
          <div className="relative size-24 flex-none">
            <ProgressRing value={pct} tone={low ? "warn" : "accent"} label={`${paper.awardedMarks} of ${paper.maxMarks} marks`} size={96} strokeWidth={9} />
            <div aria-hidden className="absolute inset-0 grid place-content-center justify-items-center gap-1">
              <span className="font-mono text-xl leading-none font-extrabold tabular-nums">{pct}%</span>
              <span className="font-mono text-2xs leading-none text-on-surface-variant tabular-nums">
                {paper.awardedMarks}/{paper.maxMarks}
              </span>
            </div>
          </div>
          <dl className="grid max-w-[260px] flex-1 gap-2 text-dense-lg">
            <div className="flex items-baseline justify-between gap-3">
              <dt className="text-on-surface-variant">{LEDGER_COPY.score.marks}</dt>
              <dd className="font-mono font-semibold tabular-nums">{paper.awardedMarks} / {paper.maxMarks}</dd>
            </div>
            {conf != null ? (
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-on-surface-variant">{LEDGER_COPY.score.confidence}</dt>
                <dd className={cn("font-mono font-semibold tabular-nums", low && "text-on-tertiary-container")}>{conf}%</dd>
              </div>
            ) : null}
            {total > 0 ? (
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-on-surface-variant">{LEDGER_COPY.score.answers}</dt>
                <dd className="font-mono font-semibold tabular-nums">{LEDGER_COPY.answersConfirmed(total - needReview, total)}</dd>
              </div>
            ) : null}
          </dl>
        </section>
      ) : null}

      <section aria-labelledby="ledger-steps" className="grid gap-2.5">
        <h2 id="ledger-steps" className="text-dense font-bold text-on-surface-variant">{LEDGER_COPY.sections.steps}</h2>
        <ol className="grid">
          {LEDGER_COPY.steps.map((label, i) => {
            const st = states[i]
            const note = stepNote(i, st)
            return (
              <li key={label} className="relative flex gap-2.5 pb-3 last:pb-0">
                {i < 3 ? <span aria-hidden className="absolute start-[10px] top-[22px] bottom-0 w-0.5 bg-outline-variant" /> : null}
                <StepDot state={st} />
                <div className="grid min-w-0 gap-0.5">
                  <span className={cn("text-sm leading-[22px] font-bold", st === "idle" ? "text-on-surface-variant" : "text-on-surface")}>{label}</span>
                  {note ? <span className="text-dense-sm text-on-surface-variant">{note}</span> : null}
                </div>
              </li>
            )
          })}
        </ol>
      </section>

      <section aria-labelledby="ledger-detected" className="grid gap-2.5">
        <h2 id="ledger-detected" className="text-dense font-bold text-on-surface-variant">{LEDGER_COPY.sections.detected}</h2>
        {fields.length > 0 ? (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5">
            {fields.map((f) => (
              <div key={f.key} className="min-w-0">
                <dt className="font-mono text-2xs leading-none font-semibold tracking-[0.05em] text-on-surface-variant uppercase">{f.key}</dt>
                <dd className="mt-1 truncate text-sm font-bold text-on-surface">{f.value}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-dense text-on-surface-variant">
            {paper.lifecycle === "processing" ? LEDGER_COPY.noDetected.processing : LEDGER_COPY.noDetected.none}
          </p>
        )}
      </section>

      {(action && action.kind !== "retry") || onDelete ? (
        <footer className="flex flex-wrap items-center gap-2.5 pt-1">
          {action && destination ? (
            <Link to={destination} className={cn(buttonVariants({ variant: action.kind === "open" ? "secondary" : "primary" }), BTN_MD, action.kind === "open" && BTN_OUTLINED)}>
              {action.kind === "review" ? LEDGER_COPY.sheetAction.review(paper.openReviewQuestionCount) : LEDGER_COPY.sheetAction.open}
            </Link>
          ) : action?.kind === "release" ? (
            <Button variant="primary" className={BTN_MD} disabled={releasePending} onClick={() => onAction(action)}>
              <PaperPlaneTilt size={16} weight="bold" aria-hidden />
              {paper.lifecycle === "released" ? action.label : LEDGER_COPY.sheetAction.release}
            </Button>
          ) : null}
          {onDelete ? (
            <Button
              variant="secondary"
              size="sm"
              className={cn(BTN_SM, "transition-colors ms-auto border-error bg-transparent text-error hover:border-error hover:bg-error-container hover:text-on-error-container")}
              onClick={onDelete}
            >
              <Trash size={14} weight="bold" aria-hidden />
              Delete
            </Button>
          ) : null}
        </footer>
      ) : null}
    </>
  )
}
