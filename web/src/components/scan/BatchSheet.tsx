/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CheckCircle, FileText } from "@phosphor-icons/react"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { useBatch } from "@/lib/hooks/useMarkingApi"
import { cn } from "@/lib/utils"
import { BATCH_COPY, LINK_COPY, PAPER_STATE_COPY, RELEASE_COPY } from "@/lib/marking/linkCopy"
import { linkLine, releaseConfirmCopy, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { Batch, BatchPaper } from "@/lib/markingTypes"
import { InlineAlert } from "./InlineAlert"
import { LinkLineView, type LinkChooser } from "./LinkLine"
import { btnOutline, btnPrimary } from "./styles"

const STATE_TONE: Record<BatchPaper["status"], string> = {
  pending: "text-on-surface-variant",
  processing: "text-primary",
  complete: "text-on-surface-variant",
  failed: "text-on-error-container",
}

function Thumb({ src }: { src: string | undefined }) {
  if (src) return <img src={src} alt="" className="h-14 w-11 flex-none rounded bg-surface-container object-cover" />
  return (
    <span aria-hidden className="grid h-14 w-11 flex-none place-items-center rounded bg-surface-container text-on-surface-variant">
      <FileText className="size-5" />
    </span>
  )
}

/**
 * Every paper in a batch: its thumbnail, whether it is marked yet, and who it is marked as, with the Release
 * button fixed to the foot so it stays in reach however long the batch is. Apart from the sheet so it renders
 * (and tests) without a portal.
 */
export function BatchSheetBody({ batch, thumbs, titles, onRelease, releaseHeld = false, onLinkAction, onTryAgain, chooserFor, problems }: {
  batch: Batch
  /** Browser-made previews by paper id, for the papers uploaded in this tab. */
  thumbs: Readonly<Record<string, string>>
  /** The names to show for the papers (the file names), by paper id. */
  titles: Readonly<Record<string, string>>
  onRelease: () => void
  /** Files are still going up into this batch, so Release waits: a file that arrived after it would be refused. */
  releaseHeld?: boolean
  onLinkAction: (paperId: string, kind: LinkActionKind) => void
  /** Write the student's copy of a paper again. */
  onTryAgain: (paperId: string) => void
  /** How a paper's picker saves a choice; without it a "change" button only reports its press. The picker marks the paper's current student itself. */
  chooserFor?: (paperId: string) => Omit<LinkChooser, "selectedId"> | undefined
  /** Choices that failed to save, by paper id. */
  problems?: Readonly<Record<string, LinkProblem | undefined>>
}) {
  if (batch.papers.length === 0) return <p className="py-4 text-sm text-on-surface-variant">{BATCH_COPY.noPapers}</p>
  return (
    <div className="grid gap-3">
      <ul className="grid gap-2">
        {batch.papers.map((p, i) => {
          const line = linkLine(p.link, problems?.[p.paperId])
          const chooser = chooserFor?.(p.paperId)
          return (
            <li key={p.paperId} data-paper-row className="flex gap-3 rounded-inner bg-surface-container-lowest p-3 ring-1 ring-inset ring-outline-variant">
              <Thumb src={thumbs[p.paperId]} />
              <div className="grid min-w-0 flex-1 content-start gap-1">
                <div className="flex items-baseline justify-between gap-2">
                  <b className="min-w-0 truncate text-sm font-semibold">{titles[p.paperId] ?? `Paper ${i + 1}`}</b>
                  <span className={`flex-none text-dense-sm font-semibold ${STATE_TONE[p.status]}`}>{PAPER_STATE_COPY[p.status]}</span>
                </div>
                {line ? (
                  <LinkLineView
                    line={line}
                    onAction={(kind) => onLinkAction(p.paperId, kind)}
                    chooser={chooser ? { ...chooser, selectedId: p.link?.student?.studentId ?? null } : undefined}
                  />
                ) : null}
                {p.notShown ? (
                  <div className="flex flex-wrap items-center gap-x-2">
                    <span className="text-sm font-semibold text-on-error-container">{LINK_COPY.notShown}</span>
                    <button type="button" className="min-h-11 px-1 text-sm font-bold text-primary underline-offset-2 hover:underline" onClick={() => onTryAgain(p.paperId)}>
                      {LINK_COPY.tryAgain}
                    </button>
                  </div>
                ) : null}
              </div>
            </li>
          )
        })}
      </ul>
      <div className="sticky bottom-0 -mx-4 bg-surface px-4 pb-[calc(16px+env(safe-area-inset-bottom))] pt-3 shadow-[0_-8px_16px_-12px_rgb(0_0_0/.25)]">
        {batch.released ? (
          <p className="flex min-h-11 items-center justify-center gap-2 text-sm font-semibold text-on-surface-variant">
            <CheckCircle aria-hidden weight="fill" className="size-5 text-primary" />
            {BATCH_COPY.releasedNote}
          </p>
        ) : (
          <div className="grid gap-1.5">
            <button type="button" className={`${btnPrimary} w-full`} disabled={batch.readyToRelease === 0 || releaseHeld} onClick={onRelease}>
              {BATCH_COPY.releaseToStudents}
            </button>
            {releaseHeld ? <p role="status" className="text-center text-sm text-on-surface-variant">{BATCH_COPY.releaseHeld}</p> : null}
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * The sheet's own bottom padding. A batch with papers pins its Release footer, which pads itself (and the home-indicator inset),
 * so the sheet adds none and the footer ends flush with it. The loading and error states, and a loaded batch with no papers,
 * have no footer: they keep the padding.
 */
export function batchSheetBottomPadding(batch: Batch | undefined): string {
  return batch && batch.papers.length > 0 ? "pb-0" : "pb-[calc(28px+env(safe-area-inset-bottom))]"
}

/** "Check names": one batch's papers in a bottom sheet. Counts and links stay current while it is open. */
export function BatchSheet({ batchId, open, onOpenChange, ...body }: {
  batchId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
} & Omit<Parameters<typeof BatchSheetBody>[0], "batch">) {
  const batch = useBatch(open ? batchId : null)
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="bottom"
        // The papers load after the sheet opens, so the close button is all there is to focus at first, and it would
        // open with its ring on. Focus the sheet itself instead.
        onOpenAutoFocus={(e) => { e.preventDefault(); if (e.target instanceof HTMLElement) e.target.focus() }}
        className={cn("mx-auto flex max-h-[92dvh] flex-col gap-3 overflow-y-auto rounded-t-sheet px-4 pt-2.5 sm:max-w-[560px]", batchSheetBottomPadding(batch.data))}
      >
        <SheetTitle className="text-xl font-extrabold">{BATCH_COPY.sheetTitle}</SheetTitle>
        <SheetDescription className="-mt-2 text-sm text-on-surface-variant">{BATCH_COPY.sheetHint}</SheetDescription>
        {batch.data ? (
          <BatchSheetBody batch={batch.data} {...body} />
        ) : batch.isError ? (
          <InlineAlert action={{ label: LINK_COPY.tryAgain, onClick: () => void batch.refetch() }}>{BATCH_COPY.loadFailed}</InlineAlert>
        ) : (
          <div aria-busy="true" className="grid gap-2">
            {[0, 1, 2].map((i) => <SkeletonBlock key={i} className="h-20" />)}
          </div>
        )}
      </SheetContent>
    </Sheet>
  )
}

/** The release confirm's words and buttons. Apart from the sheet so it renders (and tests) without a portal. */
export function ReleaseConfirmBody({ ready, missing, onConfirm, onCancel, pending, blocked = false, error = null }: {
  ready: number
  /** Papers still waiting for a name. */
  missing: number
  onConfirm: () => void
  onCancel: () => void
  pending: boolean
  /** The count is not settled yet (the batch is loading) or files are still going up, so Release waits. */
  blocked?: boolean
  /** What went wrong with the last release, if it failed. */
  error?: string | null
}) {
  const copy = releaseConfirmCopy(ready, missing)
  return (
    <>
      <h3 className="text-xl font-extrabold">{copy.title}</h3>
      <p className="text-sm text-on-surface-variant">{copy.body}</p>
      {copy.missing ? <p className="text-sm font-semibold">{copy.missing}</p> : null}
      {error ? <InlineAlert>{error}</InlineAlert> : null}
      <div className="grid grid-cols-2 gap-3">
        <button type="button" className={btnOutline} disabled={pending} onClick={onCancel}>{copy.cancel}</button>
        <button type="button" className={btnPrimary} disabled={pending || blocked || ready === 0} onClick={onConfirm}>{pending ? RELEASE_COPY.pending : copy.confirm}</button>
      </div>
    </>
  )
}

/** "Release 3 papers to students?" in a bottom sheet. The counts are the batch's own, so they match what is released. */
export function ReleaseConfirmSheet({ open, onOpenChange, ready, missing, onConfirm, pending, blocked = false, error }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  ready: number
  missing: number
  onConfirm: () => void
  pending: boolean
  blocked?: boolean
  error: string | null
}) {
  const title = releaseConfirmCopy(ready, missing).title
  return (
    <Sheet open={open} onOpenChange={(next) => (pending ? undefined : onOpenChange(next))}>
      <SheetContent side="bottom" className="mx-auto grid gap-3 rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
        <SheetTitle className="sr-only">{title}</SheetTitle>
        <SheetDescription className="sr-only">Release the marked papers so students and their parents can see them.</SheetDescription>
        <ReleaseConfirmBody ready={ready} missing={missing} onConfirm={onConfirm} onCancel={() => onOpenChange(false)} pending={pending} blocked={blocked} error={error} />
      </SheetContent>
    </Sheet>
  )
}
