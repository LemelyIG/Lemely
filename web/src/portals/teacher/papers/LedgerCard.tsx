import { useState } from "react"
import { CaretRight } from "@phosphor-icons/react"
import type { LinkChooser } from "@/components/scan/LinkLine"
import { Button } from "@/components/ui/button"
import { useInViewOnce } from "@/lib/hooks/useInViewOnce"
import { useScanPreview } from "@/lib/hooks/useTeacherApi"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import type { LinkActionKind } from "@/lib/marking/viewModel"
import { cn } from "@/lib/utils"
import { LinkNote, StatusChip, Thumb, Tracker } from "./LedgerParts"
import {
  cardTitle,
  confidencePct,
  marksText,
  metaTag,
  primaryAction,
  titleIsFile,
  type CardAction,
  type LedgerPaper,
} from "./markPapersViewModel"

/**
 * One paper: who it is for, one status, where marking is, then the marks and the one thing to do next.
 * Detected fields, steps and delete live in the paper's sheet.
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
  const title = cardTitle(paper)
  const tag = metaTag(paper, title)
  const action = primaryAction(paper)
  const marks = marksText(paper)
  const conf = confidencePct(paper)
  const [got, max] = marks ? marks.split("/") : [null, null]

  return (
    <article
      ref={setNode}
      data-testid="ledger-card"
      data-paper-id={paper.id}
      data-lifecycle={paper.lifecycle}
      className="flex flex-col gap-3 rounded-inner bg-surface-container-lowest p-3.5 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] transition-shadow duration-[var(--dur-fast)] hover:shadow-[inset_0_0_0_1px_var(--color-outline)]"
    >
      <div className="flex items-start gap-3">
        <Thumb paper={paper} src={preview} />
        <div className="grid min-w-0 flex-1 gap-1">
          <div className="flex items-center justify-between gap-2">
            <StatusChip paper={paper} />
            <button
              type="button"
              onClick={onOpen}
              aria-label={`Details: ${title}`}
              className="-me-2 -my-1 grid size-9 place-items-center rounded-full text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface"
            >
              <CaretRight size={16} weight="bold" aria-hidden className="rtl:-scale-x-100" />
            </button>
          </div>
          <div className="flex min-w-0 items-baseline gap-2">
            <button
              type="button"
              onClick={onOpen}
              className={cn(
                "min-w-0 truncate text-start text-on-surface hover:underline hover:underline-offset-3",
                titleIsFile(paper) ? "font-mono text-data-md font-semibold" : "text-body-lg font-bold",
              )}
            >
              {title}
            </button>
            {tag ? <span className="flex-none font-mono text-data-sm text-on-surface-variant">{tag}</span> : null}
          </div>
          <LinkNote paper={paper} chooser={chooser} onAction={onLinkAction} />
          {paper.lifecycle === "failed" && paper.error ? <p className="text-label font-semibold text-error">{paper.error}</p> : null}
        </div>
      </div>

      <Tracker paper={paper} />

      {marks || action ? (
        <div className="mt-auto flex items-center gap-3 border-t border-outline-variant pt-3">
          {got ? (
            <div className="grid gap-0.5">
              <p className="font-mono text-base leading-none font-bold tracking-tight tabular-nums">
                {got}
                <span className="text-data-md font-medium text-on-surface-variant">/{max}</span>
              </p>
              {conf != null ? (
                <p className={cn("font-mono text-data-sm font-semibold tabular-nums", conf < 75 ? "text-on-tertiary-container" : "text-on-surface-variant")}>
                  {LEDGER_COPY.confidence(conf)}
                </p>
              ) : null}
            </div>
          ) : null}
          {action ? (
            <Button
              className="ms-auto"
              variant={action.kind === "review" ? "primary" : action.kind === "release" ? "primary" : "secondary"}
              size="sm"
              disabled={actionPending}
              onClick={() => onAction(action)}
            >
              {action.label}
            </Button>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}
