import { useQueryClient } from "@tanstack/react-query"
import { PermissionGate } from "@/components/acting/permission-gate"
import { EstimateRange } from "@/components/billing/estimate-range"
import { LinkLineView, type LinkChooser } from "@/components/scan/LinkLine"
import { Button } from "@/components/ui/button"
import { ProgressRing } from "@/components/ui/progress-ring"
import { StageGlyph } from "@/components/ui/processing-state"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { billingPaths } from "@/lib/billingPaths"
import { invalidateUsage } from "@/lib/hooks/useUsageApi"
import { usePaperDetail, useRegradePaper } from "@/lib/hooks/useTeacherApi"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import type { LinkActionKind } from "@/lib/marking/viewModel"
import { useMeteredGate } from "@/lib/meteredGate"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { parseUsageBlock } from "@/lib/usageBlock"
import { LinkNote, StatusChip } from "./LedgerParts"
import { cardTitle, cleanName, confidencePct, marksText, nextStep, primaryAction, stepStates, type CardAction, type LedgerPaper } from "./markPapersViewModel"

/**
 * A paper's detail: who it is for, how marking went, what was read off the scan and what can be done with it.
 * A side sheet on desktop, the whole screen on a phone.
 */
export function LedgerSheet({
  paper,
  chooser,
  onLinkAction,
  onClose,
  onAction,
  onDelete,
  releasePending,
}: {
  paper: LedgerPaper | null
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
        className="w-full gap-5 overflow-y-auto p-5 sm:w-[480px] sm:max-w-[480px]"
      >
        {paper && chooser ? (
          <SheetBody paper={paper} chooser={chooser} onLinkAction={onLinkAction} onAction={onAction} onDelete={onDelete} releasePending={releasePending} />
        ) : null}
      </SheetContent>
    </Sheet>
  )
}

function SheetBody({
  paper,
  chooser,
  onLinkAction,
  onAction,
  onDelete,
  releasePending,
}: {
  paper: LedgerPaper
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
  const action = primaryAction(paper)
  const marks = marksText(paper)
  const conf = confidencePct(paper)
  const hint = nextStep(paper)
  const total = detail?.questions.length ?? 0
  const needReview = Math.min(paper.openReviewCount, total)
  const confirmed = total - needReview
  const ringValue = total > 0 ? (confirmed / total) * 100 : conf ?? 0
  const fields = detail?.metadata ?? []
  const title = cardTitle(paper)
  const states = stepStates(paper)
  const notes = [
    paper.pageCount ? LEDGER_COPY.stepNote.pages(paper.pageCount) : "",
    "",
    paper.progress && paper.progress.total > 0 ? `${paper.progress.done} of ${paper.progress.total}` : "",
    conf != null ? LEDGER_COPY.confidence(conf) : "",
  ]

  return (
    <>
      <header className="grid gap-2 pe-10">
        <SheetTitle className="font-display text-2xl leading-tight font-extrabold tracking-[-0.02em]">{title}</SheetTitle>
        <SheetDescription className="truncate text-body-md text-on-surface-variant">{cleanName(paper) || LEDGER_COPY.untitled}</SheetDescription>
        <div>
          <StatusChip paper={paper} />
        </div>
      </header>

      <div className="rounded-inner bg-surface-container px-3.5 py-3">
        <LinkNote paper={paper} chooser={chooser} onAction={onLinkAction} />
      </div>
      {hint ? <p className="text-body-md text-on-surface-variant text-pretty">{hint}</p> : null}

      {detail?.error ? (
        <section className="grid gap-2.5 rounded-row bg-error-container p-4" role="alert">
          <p className="text-body-md text-on-error-container">{detail.error}</p>
          <EstimateRange gate={regradeGate} audience="teacher" paths={teacherPaths} managedByName={null} headingLevel={2} />
          <PermissionGate permission="regrade">
            <Button
              variant="ink"
              size="sm"
              className="justify-self-start"
              disabled={regrade.isPending || regradeGate.block !== null}
              onClick={() => regrade.mutate(detail.id, { onSuccess: () => invalidateUsage(queryClient), onError: (err) => void regradeGate.captureError(err) })}
            >
              {regrade.isPending ? "Queueing…" : regradeGate.block !== null ? "Regrade unavailable" : "Try again"}
            </Button>
          </PermissionGate>
          {regrade.isError && !parseUsageBlock(regrade.error) ? (
            <p className="text-body-md text-on-error-container">Couldn't re-queue: {teacherMutationFailureMessage(regrade.error)}</p>
          ) : null}
        </section>
      ) : null}

      {marks || total > 0 ? (
        <section aria-label={LEDGER_COPY.sections.grading} className="flex items-center gap-5">
          <ProgressRing
            value={ringValue}
            tone={needReview > 0 ? "accent" : "ok"}
            label={total > 0 ? `${confirmed} of ${total} answers confirmed` : `${Math.round(ringValue)}% sure`}
            size={88}
            strokeWidth={10}
            className="flex-none"
          />
          <dl className="grid gap-1.5">
            {marks ? (
              <div>
                <dt className="text-data-sm text-on-surface-variant">Marks</dt>
                <dd className="text-display-sm tabular-nums">{marks}</dd>
              </div>
            ) : null}
            {total > 0 ? (
              <div className="flex gap-4 text-data-md tabular-nums">
                <span>{LEDGER_COPY.confirmed(confirmed)}</span>
                <span className={needReview > 0 ? "font-semibold text-error" : "text-on-surface-variant"}>{LEDGER_COPY.needReview(needReview)}</span>
              </div>
            ) : null}
          </dl>
        </section>
      ) : null}

      <section aria-label={LEDGER_COPY.sections.steps} className="grid gap-2.5">
        <h2 className="text-label text-on-surface-variant">{LEDGER_COPY.sections.steps}</h2>
        <ol className="grid gap-2.5">
          {LEDGER_COPY.steps.map((label, i) => {
            const st = states[i]
            return (
              <li key={label} className="flex items-center gap-3">
                <StageGlyph status={st === "done" ? "done" : st === "active" ? "active" : "pending"} />
                <span className={st === "idle" ? "text-body-md text-on-surface-variant" : "text-body-md font-semibold text-on-surface"}>{label}</span>
                <span className="ms-auto font-mono text-data-sm tabular-nums text-on-surface-variant">
                  {st === "failed" ? "Stopped here" : st === "idle" ? LEDGER_COPY.stepNote.waiting : notes[i]}
                </span>
              </li>
            )
          })}
        </ol>
      </section>

      <section aria-label={LEDGER_COPY.sections.detected} className="grid gap-2.5">
        <h2 className="text-label text-on-surface-variant">{LEDGER_COPY.sections.detected}</h2>
        {fields.length > 0 ? (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
            {fields.map((f) => (
              <div key={f.key} className="min-w-0">
                <dt className="font-mono text-[10.5px] leading-none font-semibold tracking-wider text-on-surface-variant uppercase">{f.key}</dt>
                <dd className="mt-1 truncate text-body-md font-semibold text-on-surface">{f.value}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-body-md text-on-surface-variant">
            {paper.lifecycle === "processing" ? "Reading this scan's exam details…" : "No metadata detected for this paper."}
          </p>
        )}
      </section>

      <footer className="flex flex-wrap items-center gap-2.5 border-t border-outline-variant pt-4">
        {action && action.kind !== "retry" ? (
          <Button variant="primary" size="sm" disabled={releasePending} onClick={() => onAction(action)}>
            {action.kind === "release" ? LEDGER_COPY.releaseBatch : action.kind === "open" ? LEDGER_COPY.openPaper : action.label}
          </Button>
        ) : null}
        {onDelete ? (
          <Button variant="text-error" size="sm" className="ms-auto" onClick={onDelete}>
            Delete
          </Button>
        ) : null}
      </footer>
    </>
  )
}
