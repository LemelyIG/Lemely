import { StudentPicker } from "@/components/scan/StudentPicker"
import type { LinkChooser } from "@/components/scan/LinkLine"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import { linkLine, type LinkActionKind } from "@/lib/marking/viewModel"
import { cn } from "@/lib/utils"
import { toPaperLink } from "./ledgerLink"
import {
  chipOf,
  paperCode,
  personLine,
  stepStates,
  trackText,
  type ChipTone,
  type LedgerPaper,
  type StepState,
} from "./markPapersViewModel"

/** The colour a step of the lifecycle wears everywhere: funnel underline, thumbnail edge, chip dot. */
export const TONE_BAR: Record<ChipTone, string> = {
  neutral: "bg-on-surface-variant",
  review: "bg-tertiary",
  waiting: "bg-primary",
  released: "bg-success",
  failed: "bg-error",
}

const CHIP: Record<ChipTone, string> = {
  neutral: "bg-surface-container-high text-on-surface",
  review: "bg-tertiary-container text-on-tertiary-container",
  waiting: "bg-primary-container text-on-primary-container",
  released: "bg-success-container text-on-success-container",
  failed: "bg-transparent text-error shadow-[inset_0_0_0_1px_var(--color-error)]",
}

export function StatusChip({ paper }: { paper: LedgerPaper }) {
  const chip = chipOf(paper)
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-pill px-2.5 py-0.5 text-data-sm font-bold", CHIP[chip.tone])}>
      <span aria-hidden className="size-[7px] rounded-full bg-current" />
      {chip.label}
    </span>
  )
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cn("inline-block size-3.5 flex-none rounded-full border-2 border-outline border-t-primary motion-safe:animate-spin", className)}
    />
  )
}

/** Four segments, Read to Graded, with the live line under them. */
export function Tracker({ paper }: { paper: LedgerPaper }) {
  const states = stepStates(paper)
  const settled = paper.lifecycle !== "processing" && paper.lifecycle !== "failed"
  const seg: Record<StepState, string> = {
    done: "bg-primary",
    active: "bg-primary/35 motion-safe:animate-pulse",
    failed: "bg-error",
    idle: "bg-surface-container-highest",
  }
  return (
    <div className="grid min-w-0 gap-1.5">
      <div className="grid grid-cols-4 gap-[3px]" role="img" aria-label={settled ? "All steps done" : `Step ${states.findIndex((s) => s !== "done") + 1} of 4`}>
        {states.map((s, i) => (
          <span key={i} className={cn("h-1.5 rounded-bar", seg[s])} />
        ))}
      </div>
      <div aria-hidden className="grid grid-cols-4 gap-[3px] font-mono text-[10.5px] leading-none font-semibold tracking-wide text-on-surface-variant uppercase">
        {LEDGER_COPY.steps.map((label, i) => (
          <span key={label} className={states[i] === "done" ? "text-on-surface" : undefined}>
            {label}
          </span>
        ))}
      </div>
      <p className={cn("truncate text-label font-semibold", settled || paper.lifecycle === "failed" ? "text-on-surface-variant" : "text-on-surface")}>
        {trackText(paper)}
      </p>
    </div>
  )
}

const LINK = "min-h-6 text-label font-bold text-primary underline-offset-3 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

/**
 * The student line, quiet: reading shows a spinner, a linked paper says how, anything else is text and a
 * text link. The picker and the link rules are the upload screen's (`linkLine`, `StudentPicker`).
 */
export function LinkNote({
  paper,
  chooser,
  onAction,
  className,
}: {
  paper: LedgerPaper
  chooser: LinkChooser
  onAction: (kind: LinkActionKind) => void
  className?: string
}) {
  const who = personLine(paper)
  if (who.kind === "reading") {
    return (
      <p className={cn("flex items-center gap-2 text-label font-medium text-on-surface-variant", className)}>
        <Spinner />
        {LEDGER_COPY.findingName}
      </p>
    )
  }
  const line = linkLine(toPaperLink(paper.link) ?? { state: "weak" }, null)
  if (!line) return null
  const text = who.kind === "named" ? (paper.link?.state === "confirmed" ? LEDGER_COPY.nameFrom.confirmed : LEDGER_COPY.nameFrom.auto) : line.text
  const tone = line.tone === "problem" ? "text-error font-semibold" : line.tone === "attention" ? "text-on-tertiary-container font-bold" : "text-on-surface-variant font-medium"
  return (
    <div className={cn("flex flex-wrap items-center gap-x-2 gap-y-0.5 text-label", className)}>
      <span className={tone}>{text}</span>
      {line.actions.map((action, i) => {
        const opens = action.kind === "change" || action.kind === "choose"
        const label = action.kind === "choose" && paper.link?.state !== "weak" ? LEDGER_COPY.linkStudent : action.label
        return (
          <span key={action.kind} className="inline-flex items-center gap-2">
            {i > 0 || who.kind === "named" ? <span aria-hidden className="text-on-surface-variant/60">·</span> : null}
            {opens ? (
              <StudentPicker
                paperId={chooser.paperId}
                selectedId={chooser.selectedId}
                onChoose={chooser.onChoose}
                trigger={(props) => <button type="button" className={LINK} {...props}>{label}</button>}
              />
            ) : (
              <button type="button" className={LINK} onClick={() => onAction(action.kind)}>{label}</button>
            )}
          </span>
        )
      })}
    </div>
  )
}

/** A small page tile: the paper code on a paper-white ground and a status-coloured top edge; the scan replaces it when it loads. */
export function Thumb({ paper, src }: { paper: LedgerPaper; src: string | null | undefined }) {
  const tone = chipOf(paper).tone
  const code = paperCode(paper)
  return (
    <div aria-hidden className="relative grid h-14 w-11 flex-none place-items-center overflow-hidden rounded-md bg-surface-container-lowest shadow-[inset_0_0_0_1px_var(--color-outline)]">
      <span className={cn("absolute inset-x-0 top-0 h-[3px]", tone === "neutral" ? "bg-outline" : TONE_BAR[tone])} />
      {src ? (
        <img src={src} alt="" loading="lazy" className="size-full object-cover" />
      ) : code ? (
        <span className="px-0.5 text-center font-mono text-[9px] leading-tight font-semibold text-on-surface-variant">{code}</span>
      ) : null}
    </div>
  )
}
