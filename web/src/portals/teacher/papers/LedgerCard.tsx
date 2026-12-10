/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { useState } from "react"
import { ArrowCounterClockwise, CaretRight, PaperPlaneTilt } from "@phosphor-icons/react"
import type { LinkChooser } from "@/components/scan/LinkLine"
import { Button, buttonVariants } from "@/components/ui/button"
import { useInViewOnce } from "@/lib/hooks/useInViewOnce"
import { useScanPreview } from "@/lib/hooks/useTeacherApi"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import type { LinkActionKind, LinkProblem } from "@/lib/marking/viewModel"
import { cn } from "@/lib/utils"
import { BTN_OUTLINED, BTN_SM, BTN_TONAL, LinkNote, StatusChip, Thumb, Tracker } from "./LedgerParts"
import {
  cardTitle,
  confidencePct,
  metaTag,
  primaryAction,
  openPath,
  titleIsFile,
  trackText,
  type CardAction,
  type LedgerPaper,
} from "./markPapersViewModel"

/**
 * One paper: one status, who it is for, then where marking is (still in the works), where it stopped, or the
 * marks and the one thing to do next. Cards in a row share a height and their footers line up. The title and the chevron open the paper's sheet, which holds the steps, the detected
 * fields, the failure reason and delete.
 */
export function LedgerCard({
  paper,
  chooser,
  problem,
  selected,
  onLinkAction,
  onOpen,
  onAction,
  actionPending,
}: {
  paper: LedgerPaper
  chooser: LinkChooser
  problem?: LinkProblem
  selected: boolean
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
  const destination = openPath(paper)
  const conf = confidencePct(paper)
  const hasMarks = paper.awardedMarks != null && paper.maxMarks != null
  const low = conf != null && conf < 75
  const failed = paper.lifecycle === "failed"

  return (
    <article
      ref={setNode}
      data-testid="ledger-card"
      data-paper-id={paper.id}
      data-lifecycle={paper.lifecycle}
      className={cn(
        "flex h-full flex-col gap-3 rounded-inner bg-surface-container-lowest p-3.5 transition-shadow duration-[var(--dur-fast)]",
        selected
          ? "shadow-[inset_0_0_0_1px_var(--color-primary)]"
          : "shadow-[inset_0_0_0_1px_var(--color-outline-variant)] hover:shadow-[inset_0_0_0_1px_var(--color-outline)]",
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <StatusChip paper={paper} />
        <button
          type="button"
          onClick={onOpen}
          aria-label={LEDGER_COPY.details(title)}
          className="-my-2 -me-1.5 grid size-10 flex-none place-items-center rounded-full text-on-surface-variant transition-colors hover:bg-surface-container-high hover:text-on-surface focus-visible:outline-2 focus-visible:outline-primary"
        >
          <CaretRight size={16} weight="bold" aria-hidden className="rtl:-scale-x-100" />
        </button>
      </div>

      <div className="flex items-start gap-3">
        <Thumb paper={paper} src={preview} />
        <div className="grid min-w-0 flex-1 gap-0.5 pt-0.5">
          <div className="flex min-w-0 items-baseline gap-2">
            <button
              type="button"
              onClick={onOpen}
              className={cn(
                "min-w-0 truncate text-start leading-tight text-on-surface hover:underline hover:underline-offset-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                titleIsFile(paper) ? "font-mono text-dense-lg font-semibold" : "text-md font-bold",
              )}
            >
              {title}
            </button>
            {tag ? <span className="flex-none font-mono text-xs text-on-surface-variant">{tag}</span> : null}
          </div>
          {/* A stopped paper's one action is Try again below; its sheet keeps the name actions. */}
          <LinkNote paper={paper} chooser={chooser} problem={problem} onAction={onLinkAction} maxActions={failed ? 0 : 1} />
        </div>
      </div>

      {paper.lifecycle === "processing" ? <Tracker paper={paper} /> : null}

      {hasMarks || action ? (
        <div className="mt-auto flex items-center gap-3.5 border-t border-outline-variant pt-3">
          {failed ? <p className="min-w-0 flex-1 truncate text-dense-sm font-semibold text-error">{trackText(paper)}</p> : null}
          {hasMarks ? (
            <p className="flex-none font-mono text-base leading-none font-bold tabular-nums">
              {paper.awardedMarks}
              <span className="text-xs font-medium text-on-surface-variant">/{paper.maxMarks}</span>
            </p>
          ) : null}
          {hasMarks && conf != null ? (
            <div className="grid min-w-0 flex-1 gap-[5px]">
              <span className={cn("font-mono text-dense leading-none font-semibold tabular-nums", low ? "text-on-tertiary-container" : "text-on-surface")}>
                {conf}%
              </span>
              <span aria-hidden className="h-1 overflow-hidden rounded-bar bg-surface-container-highest">
                <span className={cn("block h-full rounded-bar", low ? "bg-tertiary" : "bg-on-surface-variant")} style={{ width: `${conf}%` }} />
              </span>
            </div>
          ) : hasMarks ? (
            <span className="flex-1" />
          ) : null}
          {action && destination ? (
            <Link to={destination} className={cn(buttonVariants({ variant: action.kind === "review" ? "primary" : "secondary", size: "sm" }), BTN_SM, "ms-auto flex-none", action.kind === "open" && BTN_OUTLINED)}>
              {action.label}
            </Link>
          ) : action ? (
            <Button
              variant={action.kind === "release" ? "ghost" : "secondary"}
              size="sm"
              className={cn(BTN_SM, "ms-auto flex-none", action.kind === "release" && BTN_TONAL, action.kind === "retry" && BTN_OUTLINED)}
              disabled={actionPending}
              onClick={() => onAction(action)}
            >
              {action.kind === "release" ? <PaperPlaneTilt size={14} weight="bold" aria-hidden /> : null}
              {action.kind === "retry" ? <ArrowCounterClockwise size={14} weight="bold" aria-hidden /> : null}
              {action.label}
            </Button>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}
