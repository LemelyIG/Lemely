import { useState } from "react"
import { CaretRight } from "@phosphor-icons/react"
import { LinkLineView, type LinkChooser } from "@/components/scan/LinkLine"
import { Button } from "@/components/ui/button"
import { useInViewOnce } from "@/lib/hooks/useInViewOnce"
import { useScanPreview } from "@/lib/hooks/useTeacherApi"
import { linkLine, type LinkActionKind } from "@/lib/marking/viewModel"
import { cn } from "@/lib/utils"
import {
  cardTitle,
  chipOf,
  confidencePct,
  marksText,
  personLine,
  primaryAction,
  progressText,
  type CardAction,
  type ChipTone,
  type LedgerPaper,
} from "./markPapersViewModel"
import { toPaperLink } from "./ledgerLink"

const CHIP: Record<ChipTone, string> = {
  neutral: "bg-surface-container text-on-surface-variant",
  review: "bg-tertiary-container text-on-tertiary-container",
  waiting: "bg-primary-container text-on-primary-container",
  released: "bg-success-container text-success-text",
  failed: "bg-error-container text-on-error-container",
}

export function StatusChip({ paper }: { paper: LedgerPaper }) {
  const chip = chipOf(paper)
  return (
    <span className={cn("inline-flex min-h-6 items-center rounded-chip px-2.5 text-data-sm font-semibold", CHIP[chip.tone])}>
      {chip.label}
    </span>
  )
}

/**
 * One paper in the ledger: a title, who it is for, one status, the marks and the one thing to do next.
 * Everything else (detected fields, steps, delete) is in the paper's sheet.
 */
export function LedgerCard({
  paper,
  chooser,
  onLinkAction,
  onOpen,
  onAction,
  actionPending,
}: {
  paper: LedgerPaper
  chooser: LinkChooser
  onLinkAction: (kind: LinkActionKind) => void
  onOpen: () => void
  onAction: (action: NonNullable<CardAction>) => void
  actionPending: boolean
}) {
  // A callback ref: the thumbnail is fetched only once the card is near the viewport (P6.3).
  const [node, setNode] = useState<HTMLElement | null>(null)
  const near = useInViewOnce(node)
  const preview = useScanPreview(paper.id, near)
  const who = personLine(paper)
  const action = primaryAction(paper)
  const marks = marksText(paper)
  const conf = confidencePct(paper)
  const live = progressText(paper)
  const link = who.kind === "named" ? null : linkLine(toPaperLink(paper.link) ?? { state: "weak" }, null)

  return (
    <article
      ref={setNode}
      data-testid="ledger-card"
      data-paper-id={paper.id}
      data-lifecycle={paper.lifecycle}
      className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 rounded-board bg-surface-container-lowest p-4 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] tablet:grid-cols-[auto_minmax(0,1fr)_auto] tablet:items-center"
    >
      <div className="row-span-1 h-16 w-12 flex-none overflow-hidden rounded-md bg-surface-container">
        {preview ? <img src={preview} alt="" loading="lazy" className="h-full w-full object-cover" /> : null}
      </div>

      <div className="grid min-w-0 gap-1.5">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <button
            type="button"
            onClick={onOpen}
            className="group/title inline-flex min-h-11 min-w-0 items-center gap-1 text-start font-display text-xl font-bold text-primary tablet:min-h-0"
          >
            <span className="truncate">{cardTitle(paper)}</span>
            <CaretRight size={14} weight="bold" aria-hidden className="flex-none rtl:-scale-x-100" />
          </button>
          <StatusChip paper={paper} />
        </div>
        {who.kind === "named" ? (
          <p className="truncate text-body-md text-on-surface-variant">{paper.name}</p>
        ) : link ? (
          <LinkLineView line={{ ...link, hint: null }} onAction={onLinkAction} chooser={chooser} />
        ) : null}
        {live ? <p className="text-body-md text-on-surface-variant">{live}</p> : null}
        {paper.lifecycle === "failed" && paper.error ? <p className="text-body-md text-error">{paper.error}</p> : null}
      </div>

      <div className="col-span-2 flex items-center gap-4 tablet:col-span-1 tablet:justify-end">
        {marks ? (
          <div className="me-auto tablet:me-0 tablet:text-end">
            <p className="text-display-sm tabular-nums text-on-surface">{marks}</p>
            {conf != null ? (
              <p className={cn("text-data-sm tabular-nums", conf < 75 ? "text-error" : "text-on-surface-variant")}>{conf}% sure</p>
            ) : null}
          </div>
        ) : (
          <span className="me-auto" />
        )}
        {action ? (
          <Button
            variant={action.kind === "review" || action.kind === "release" ? "primary" : "secondary"}
            size="sm"
            disabled={actionPending}
            onClick={() => onAction(action)}
          >
            {action.label}
          </Button>
        ) : null}
      </div>
    </article>
  )
}
